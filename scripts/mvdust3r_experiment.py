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
import os
import shutil
import sys
import time
from pathlib import Path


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


def train(profile: str, run: Path, steps: int, seed: int, log_path: Path) -> float:
    sys.path.insert(0, str(root() / "src"))
    from rescene.backends import gsplat_command, run_command
    from rescene.config import profile_config
    from rescene.metrics import collect_metrics, write_report

    config = profile_config(profile).with_overrides({"gsplat_steps": steps})
    command = gsplat_command(root(), run, run / "gsplat", config, seed=seed)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log_path.open("ab") as log:
        run_command(command, log, cwd=root())
    elapsed = time.monotonic() - started
    metrics = collect_metrics(run)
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
        metadata={"dataset_id": "mvdust3r-comparison", "scene_id": args.scene.name, "candidate_id": args.output.name},
    )
    print(json.dumps({"vggt_run": str(run), "metrics": str(run / "metrics.json")}))
    return 0


def mv(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(root() / "src"))
    sys.path.insert(0, str(root() / "scripts"))
    from export_experimental_geometry import export_geometry

    from rescene.preprocess import relocate_selected_images

    source = args.vggt_run
    destination = args.output
    if destination.exists():
        raise FileExistsError(destination)
    destination.mkdir(parents=True)
    shutil.copytree(source / "images", destination / "images")
    for name in ("input_manifest.json", "photometric_selection.json"):
        shutil.copy2(source / name, destination / name)
    relocate_selected_images(destination)
    geometry = export_geometry(args.npz, destination)
    write_json(destination / "mv_geometry.json", geometry)
    write_json(
        destination / "benchmark.json",
        {
            "dataset_id": "mvdust3r-comparison",
            "scene_id": read_json(source / "benchmark.json").get("scene_id")
            if (source / "benchmark.json").is_file()
            else source.name,
            "candidate_id": destination.name,
            "config_hash": sha256_file(args.npz),
            "repeat": 1,
            "purpose": f"MV-DUSt3R+ geometry with {args.views} views",
        },
    )
    elapsed = train("fast", destination, args.steps, args.seed, destination / "logs" / "training.log")
    print(json.dumps({"mv_run": str(destination), "geometry": geometry, "training_seconds": round(elapsed, 1)}))
    return 0


def report(args: argparse.Namespace) -> int:
    rows = []
    for label, run in (("vggt", args.vggt_run), ("mv", args.output)):
        metrics = read_json(run / "metrics.json")
        rows.append(
            {
                "leg": label,
                "run": str(run),
                "psnr": metrics.get("psnr"),
                "ssim": metrics.get("ssim"),
                "lpips": metrics.get("lpips"),
                "registered_images": metrics.get("registered_images"),
                "gaussian_count": metrics.get("gaussian_count"),
                "training_seconds": metrics.get("harness_training_seconds") or metrics.get("training_seconds"),
                "peak_vram_mb": metrics.get("peak_vram_mb"),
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
    parser.add_argument("--vggt-run", type=Path)
    parser.add_argument("--npz", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--views", type=int, default=12)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--image-list", type=Path)
    args = parser.parse_args()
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
