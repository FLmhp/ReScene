"""Compare MV-DUSt3R+ geometry against VGGT on the same views and training steps.

Three modes, each a thin wrapper over the production path so no second trainer exists:

  --vggt    run the FAST profile on a scene directory with a frozen frame budget
  --mv      rebuild that run's geometry from an MV-DUSt3R+ NPZ and train identically
  --report  print the two legs side by side

`--mv` reuses the VGGT leg's preprocessed images and train/validation split, so the
only difference between the legs is the geometry backend.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np


def root() -> Path:
    return Path(os.environ.get("RESCENE_ROOT", Path.cwd())).resolve()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def finite_number(value: object) -> float | None:
    """Return a finite float from JSON metadata without coercing bools or strings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def image_list(run: Path, views: int, output: Path) -> Path:
    """Write the run's frozen image names in manifest order for MV inference."""
    selection = read_json(run / "photometric_selection.json")
    order = list(selection["image_to_source_id"])
    manifest = read_json(run / "input_manifest.json")
    wanted = {Path(frame["file"]).name for frame in manifest["frames"] if frame.get("selected")}
    names = [name for name in order if Path(name).name in wanted][:views]
    if len(names) < views:
        raise ValueError(f"{run} only has {len(names)} selected images, {views} requested")
    write_json(output, {"images": names})
    return output


def train(
    profile: str,
    run: Path,
    steps: int,
    seed: int,
    log_path: Path,
    extra_metrics: dict[str, object] | None = None,
) -> float:
    sys.path.insert(0, str(root() / "src"))
    from rescene.backends import gsplat_command, run_command
    from rescene.config import profile_config
    from rescene.metrics import collect_metrics, write_report
    from rescene.stages import StageStore

    config = profile_config(profile).with_overrides({"gsplat_steps": steps})
    command = gsplat_command(root(), run, run / "gsplat", config, seed=seed)
    write_json(run / "config.json", config.to_dict())
    stages = StageStore(run / "stages")
    started = time.monotonic()
    with stages.running("training", stage="training", steps=steps):
        run_command(command, log_path, cwd=root())
    elapsed = time.monotonic() - started
    metrics = collect_metrics(run)
    if extra_metrics:
        metrics.update(extra_metrics)
    metrics["harness_training_seconds"] = round(elapsed, 3)
    write_report(run, metrics)
    write_json(run / "metrics.json", metrics)
    return elapsed


def vggt(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(root() / "src"))
    from rescene.config import profile_config
    from rescene.pipeline import run_pipeline

    config = profile_config("fast").with_overrides({"gsplat_steps": args.steps})
    run = run_pipeline(
        "fast",
        args.scene,
        args.output.name,
        output_dir=args.output,
        config_override=config,
        frame_limit=args.views,
        random_seed=args.seed,
        record_hashes=True,
        metadata={
            "dataset_id": "mvdust3r-comparison",
            "scene_id": args.scene_id or args.scene.name,
            "candidate_id": args.output.name,
        },
    )
    print(json.dumps({"vggt_run": str(run), "metrics": str(run / "metrics.json")}))
    return 0


def mv(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(root() / "src"))
    sys.path.insert(0, str(root() / "scripts"))
    from export_experimental_geometry import export_geometry

    from rescene.preprocess import relocate_selected_images
    from rescene.stages import StageStore

    source = args.vggt_run.resolve()
    destination = args.output.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    destination.mkdir(parents=True)
    shutil.copytree(source / "images", destination / "images")
    for name in ("input_manifest.json", "photometric_selection.json"):
        shutil.copy2(source / name, destination / name)
    relocate_selected_images(destination)
    with np.load(args.npz, allow_pickle=False) as bundle:
        npz_names = bundle["image_names"].tolist()
    expected = list(read_json(destination / "photometric_selection.json")["image_to_source_id"])[: args.views]
    if len(expected) != args.views:
        raise ValueError(f"{source} has {len(expected)} selected images, {args.views} requested")
    if npz_names != expected:
        raise ValueError(f"NPZ views do not match the VGGT selection: {npz_names} != {expected}")
    inference_path = args.npz.with_suffix(".json")
    inference = read_json(inference_path) if inference_path.is_file() else {}
    if inference.get("views") is not None and inference["views"] != args.views:
        raise ValueError(f"NPZ metadata reports {inference['views']} views, {args.views} requested")
    if inference.get("input_sources") is not None and inference["input_sources"] != expected:
        raise ValueError("NPZ metadata sources do not match the VGGT selection")

    stages = StageStore(destination / "stages")
    inference_seconds = finite_number(inference.get("elapsed_seconds"))
    if inference_seconds is not None and inference_seconds <= 0:
        inference_seconds = None
    if inference_seconds is not None:
        stages.write(
            "inference",
            status="success",
            stage="inference",
            method="mvdust3r+_bridge",
            duration_seconds=round(inference_seconds, 3),
            views=args.views,
            device=inference.get("device"),
        )
    started = time.monotonic()
    geometry = export_geometry(args.npz, destination)
    geometry_seconds = round(time.monotonic() - started, 3)
    stages.write(
        "geometry",
        status="success",
        stage="geometry",
        method="mvdust3r+_npz_to_colmap",
        duration_seconds=geometry_seconds,
        views=args.views,
    )
    inference_peak = finite_number(inference.get("peak_memory_mib"))
    model_inference_seconds = finite_number(inference.get("inference_seconds"))
    model_load_seconds = finite_number(inference.get("model_load_seconds"))
    bridge_postprocess_seconds = finite_number(inference.get("postprocess_seconds"))
    extra_metrics: dict[str, object] = {
        "mv_bridge_seconds": round(inference_seconds, 3) if inference_seconds is not None else None,
        "model_inference_seconds": model_inference_seconds,
        "model_load_seconds": model_load_seconds,
        "bridge_postprocess_seconds": bridge_postprocess_seconds,
        "geometry_seconds": geometry_seconds,
        "inference_peak_vram_mb": int(round(inference_peak)) if inference_peak is not None else None,
        "inference_device": inference.get("device"),
        "inference_weights_sha256": inference.get("weights_sha256"),
        "inference_repo_commit": inference.get("repo_commit"),
        "inference_scope": (
            "mv_bridge total: image load, model load, forward, PnP, NPZ export, weight hashing; "
            "model_inference_seconds is the inference_mv call (forward + output collation)"
        ),
        "peak_vram_scope": "training",
        "inference_peak_vram_scope": "mv_bridge_process",
        "timing_scope": "mv_bridge+geometry+training" if inference_seconds is not None else "geometry+training",
    }
    write_json(destination / "mv_geometry.json", geometry)
    write_json(
        destination / "benchmark.json",
        {
            "dataset_id": "mvdust3r-comparison",
            "scene_id": args.scene_id
            or (
                read_json(source / "benchmark.json").get("scene_id")
                if (source / "benchmark.json").is_file()
                else source.name
            ),
            "candidate_id": destination.name,
            "config_hash": sha256_file(args.npz),
            "repeat": 1,
            "purpose": f"MV-DUSt3R+ geometry with {args.views} views",
        },
    )
    elapsed = train(
        "fast",
        destination,
        args.steps,
        args.seed,
        destination / "logs" / "training.log",
        extra_metrics=extra_metrics,
    )
    print(
        json.dumps(
            {
                "mv_run": str(destination),
                "geometry": geometry,
                "mv_bridge_seconds": extra_metrics["mv_bridge_seconds"],
                "model_inference_seconds": extra_metrics["model_inference_seconds"],
                "geometry_seconds": extra_metrics["geometry_seconds"],
                "training_seconds": round(elapsed, 1),
            }
        )
    )
    return 0


def report(args: argparse.Namespace) -> int:
    rows = []
    for label, run in (("vggt", args.vggt_run), ("mv", args.output)):
        metrics = read_json(run / "metrics.json")
        if metrics.get("photometric_step") != args.steps - 1:
            raise ValueError(
                f"{label} run used step {metrics.get('photometric_step')}, expected {args.steps - 1}"
            )
        rows.append(
            {
                "leg": label,
                "run": str(run),
                "scene_id": metrics.get("scene_id"),
                "psnr": metrics.get("psnr"),
                "ssim": metrics.get("ssim"),
                "lpips": metrics.get("lpips"),
                "registered_images": metrics.get("registered_images"),
                "gaussian_count": metrics.get("gaussian_count"),
                "training_seconds": metrics.get("harness_training_seconds") or metrics.get("training_seconds"),
                "geometry_seconds": metrics.get("geometry_seconds"),
                "model_load_seconds": metrics.get("model_load_seconds"),
                "model_inference_seconds": metrics.get("model_inference_seconds"),
                "bridge_postprocess_seconds": metrics.get("bridge_postprocess_seconds"),
                "mv_bridge_seconds": metrics.get("mv_bridge_seconds"),
                "total_seconds": metrics.get("total_seconds"),
                "timing_scope": metrics.get("timing_scope") or ("vggt_pipeline" if label == "vggt" else None),
                "peak_vram_mb": metrics.get("peak_vram_mb"),
                "inference_peak_vram_mb": metrics.get("inference_peak_vram_mb"),
                "inference_device": metrics.get("inference_device"),
                "inference_weights_sha256": metrics.get("inference_weights_sha256"),
                "inference_scope": metrics.get("inference_scope"),
                "peak_vram_scope": metrics.get("peak_vram_scope") or ("training" if label == "vggt" else None),
                "point_fscore": metrics.get("point_fscore"),
                "point_metric_method": metrics.get("point_metric_method"),
            }
        )
    payload = {"views": args.views, "steps": args.steps, "rows": rows}
    write_json(args.output / "comparison.json", payload)
    print(json.dumps(payload, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vggt", action="store_true")
    parser.add_argument("--mv", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--scene", type=Path)
    parser.add_argument(
        "--scene-id",
        help="真实场景 ID；--vggt 默认用 --scene 目录名，--mv 默认继承源 run 的 benchmark.scene_id",
    )
    parser.add_argument("--vggt-run", type=Path)
    parser.add_argument("--npz", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--views", type=int, default=12)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--image-list", type=Path)
    args = parser.parse_args()
    if args.views < 2:
        parser.error("--views must be at least two")
    if args.image_list is not None and args.vggt_run is None:
        parser.error("--image-list needs --vggt-run")
    if args.output is None and not (args.image_list and args.vggt_run):
        parser.error("--output is required unless --image-list and --vggt-run are given")
    if args.image_list and args.vggt_run:
        print(image_list(args.vggt_run, args.views, args.image_list))
        return 0
    if args.vggt:
        if args.scene is None:
            parser.error("--vggt needs --scene")
        return vggt(args)
    if args.mv:
        if args.vggt_run is None or args.npz is None:
            parser.error("--mv needs --vggt-run and --npz")
        return mv(args)
    if args.report:
        if args.vggt_run is None:
            parser.error("--report needs --vggt-run")
        return report(args)
    parser.error("Choose --vggt, --mv, --report, or pass --image-list with --vggt-run")


if __name__ == "__main__":
    sys.exit(main())
