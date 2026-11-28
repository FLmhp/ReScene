"""Score A100 study runs against the official ETH3D reference assets.

Each run is aligned to the scene's `rig_calibration_undistorted` COLMAP model and,
unless `--pose-only` is given, compared against `rig_scan_eval/scan_alignment.mlp`
with the official multi-view evaluation binary. Evidence lands in
`<run>/evaluation/official.json` and is persisted into `metrics.json`.

Usage:
  scripts/evaluate_large_study.py --run <run dir> --reference /home/loch/rescene-data/eth3d/reference \
      --frozen-root /home/loch/rescene-data/eth3d/ready \
      --evaluator third_party/multi-view-evaluation/build/ETH3DMultiViewEvaluation
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

MODEL_FILES = ("cameras.txt", "images.txt", "points3D.txt")


def root() -> Path:
    return Path(os.environ.get("RESCENE_ROOT", Path.cwd())).resolve()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def reference_model(reference: Path, scene: str) -> Path:
    directory = reference / scene / "rig_calibration_undistorted"
    if not any((directory / f"cameras.{extension}").is_file() for extension in ("bin", "txt")):
        raise FileNotFoundError(f"No COLMAP reference model for {scene}: {directory}")
    return directory


def model_digest(directory: Path) -> dict[str, object]:
    files = {name: sha256_file(directory / name) for name in MODEL_FILES if (directory / name).is_file()}
    if not files:
        for path in sorted(directory.glob("*.bin")):
            files[path.name] = sha256_file(path)
    combined = hashlib.sha256(
        "".join(f"{name}\0{digest}\n" for name, digest in sorted(files.items())).encode()
    ).hexdigest()
    return {"files": files, "combined_sha256": combined}


def source_map(frozen_root: Path, scene: str) -> dict[str, str]:
    """Map frozen source IDs to the reference image names in `images.txt`."""
    path = frozen_root / scene / "frozen.json"
    if not path.is_file():
        raise FileNotFoundError(f"No frozen subset metadata for {scene}: {path}")
    origins = read_json(path).get("selected_source_origins")
    if not isinstance(origins, dict) or not origins:
        raise ValueError(f"frozen.json has no selected_source_origins for {scene}")
    mapping = {}
    for source, origin in origins.items():
        relative = origin.get("path") if isinstance(origin, dict) else None
        if not isinstance(relative, str) or not relative:
            raise ValueError(f"Invalid source origin for {scene}/{source}")
        mapping[str(source)] = relative
    return mapping


def evaluate(
    run: Path,
    reference: Path,
    frozen_root: Path,
    evaluator: Path,
    *,
    threshold: float,
    pose_only: bool,
    scene: str | None,
) -> dict[str, object]:
    benchmark = run / "benchmark.json"
    scene_id = scene or (read_json(benchmark).get("scene_id") if benchmark.is_file() else None)
    if not isinstance(scene_id, str) or not scene_id:
        raise ValueError(f"Cannot determine the scene for {run}; pass --scene")
    record: dict[str, object] = {
        "schema_version": 1,
        "run": run.name,
        "run_dir": str(run),
        "scene_id": scene_id,
        "available": False,
        "threshold": threshold,
        "pose_only": pose_only,
    }
    if not (run / "sparse").is_dir():
        record["reason"] = "no sparse model"
        return record
    try:
        model = reference_model(reference, scene_id)
        ground_truth = reference / scene_id / "rig_scan_eval" / "scan_alignment.mlp"
        if not ground_truth.is_file():
            raise FileNotFoundError(f"No ground truth scan alignment for {scene_id}: {ground_truth}")
        mapping = source_map(frozen_root, scene_id)
    except (OSError, ValueError) as error:
        record["reason"] = f"reference assets unavailable: {error}"
        return record
    record["reference_model"] = str(model)
    record["reference_model_digest"] = model_digest(model)
    record["ground_truth_mlp"] = str(ground_truth)
    record["ground_truth_mlp_sha256"] = sha256_file(ground_truth)
    cloud = None
    if pose_only:
        pass
    elif not evaluator.is_file():
        record["reason"] = f"official evaluator missing: {evaluator}"
        record["point_metric_method"] = "unavailable"
    else:
        cloud = ground_truth
        record["official_evaluator"] = str(evaluator)
        record["official_evaluator_sha256"] = sha256_file(evaluator)
    sys.path.insert(0, str(root() / "src"))
    from rescene.evaluation import evaluate_run

    try:
        metrics = evaluate_run(
            run,
            model,
            cloud,
            threshold,
            evaluator if cloud is not None else None,
            source_to_reference=mapping,
            persist=True,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        record["reason"] = f"evaluation failed: {type(error).__name__}: {error}"
        return record
    record.update(
        {
            "available": True,
            "point_accuracy": metrics.get("point_accuracy"),
            "point_completeness": metrics.get("point_completeness"),
            "point_fscore": metrics.get("point_fscore"),
            "point_metric_method": metrics.get("point_metric_method"),
            "evaluation_point_cloud": metrics.get("evaluation_point_cloud"),
            "posed": {
                "evaluation_registered_images": metrics.get("evaluation_registered_images"),
                "pose_ate": metrics.get("pose_ate"),
                "pose_rotation_error": metrics.get("pose_rotation_error"),
            },
        }
    )
    if record.get("point_metric_method") is None:
        record["point_metric_method"] = "pose_only"
    if metrics.get("official_evaluator_sha256"):
        record["official_evaluator_sha256"] = metrics["official_evaluator_sha256"]
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--frozen-root", type=Path, required=True)
    parser.add_argument("--evaluator", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--threshold", type=float, default=0.02)
    parser.add_argument("--pose-only", action="store_true")
    parser.add_argument("--scene")
    args = parser.parse_args()
    if args.output and len(args.run) > 1:
        raise SystemExit("--output accepts a single run; use --runs-root summaries otherwise")
    code = 0
    for run in args.run:
        output = args.output or run / "evaluation" / "official.json"
        try:
            record = evaluate(
                run,
                args.reference,
                args.frozen_root,
                args.evaluator,
                threshold=args.threshold,
                pose_only=args.pose_only,
                scene=args.scene,
            )
        except (OSError, ValueError) as error:
            record = {"schema_version": 1, "run": run.name, "available": False, "reason": str(error)}
        write_json(output, record)
        print(json.dumps(record, sort_keys=True))
        if not record.get("available"):
            code = code or 1
    return code


if __name__ == "__main__":
    sys.exit(main())
