"""Score A100 study runs against the official ETH3D reference assets.

Each run is aligned to the scene's `rig_calibration_undistorted` COLMAP model and,
unless `--pose-only` is given, compared against `rig_scan_eval/scan_alignment.mlp`
with the official multi-view evaluation binary. The frozen source-to-reference
mapping must be complete and injective before scoring; an incomplete or
ambiguous mapping marks the run unavailable instead of scoring a subset.
Evidence lands in `<run>/evaluation/official.json` and is persisted into
`metrics.json`.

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
from pathlib import Path, PurePosixPath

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


def _origin_path(origin: object, scene: str, source: str) -> str:
    """Return the scene-relative reference image path for one frozen source."""
    if not isinstance(origin, dict):
        raise ValueError(f"Invalid source origin for {scene}/{source}")
    relative = origin.get("path")
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError(f"Invalid source origin for {scene}/{source}")
    path = PurePosixPath(relative.strip())
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError(f"Source origin escapes the frozen scene for {scene}/{source}: {relative}")
    return path.as_posix()


def _read_reference_image_names(model: Path) -> set[str]:
    """Return the image names recorded by a COLMAP reference model."""
    text = model / "images.txt"
    if text.is_file():
        names: set[str] = set()
        lines = text.read_text(encoding="utf-8").splitlines()
        index = 0
        while index < len(lines):
            line = lines[index].strip()
            index += 1
            if not line or line.startswith("#"):
                continue
            fields = line.split(maxsplit=9)
            if len(fields) != 10 or not fields[9].strip():
                raise ValueError(f"Invalid COLMAP images.txt record: {line}")
            name = fields[9].strip()
            if name in names:
                raise ValueError(f"Duplicate reference image name: {name}")
            names.add(name)
            # Every image record is followed by its 2D observation line.
            index += 1
        if not names:
            raise ValueError(f"Reference COLMAP model has no images: {model}")
        return names
    binary = model / "images.bin"
    if binary.is_file():
        try:
            import pycolmap
        except ImportError as error:
            raise ValueError(f"Reading a binary reference model requires pycolmap: {model}") from error
        names = {image.name for image in pycolmap.Reconstruction(model).images.values()}
        if not names:
            raise ValueError(f"Reference COLMAP model has no images: {model}")
        return names
    raise FileNotFoundError(f"No reference image list in COLMAP model: {model}")


def _run_source_ids(run_dir: Path) -> set[str]:
    """Return the frozen source IDs selected by one study run."""
    for name in ("photometric_selection.json", "photometric_split.json"):
        path = run_dir / name
        if not path.is_file():
            continue
        data = read_json(path)
        mapping = data.get("image_to_source_id") if isinstance(data, dict) else None
        if (
            not isinstance(mapping, dict)
            or not mapping
            or any(
                not isinstance(image, str)
                or not image
                or not isinstance(source, str)
                or not source
                for image, source in mapping.items()
            )
            or len(set(mapping.values())) != len(mapping)
        ):
            raise ValueError(f"Invalid source identity mapping in {path}")
        return set(mapping.values())
    raise FileNotFoundError(f"Run has no photometric selection for source mapping: {run_dir}")


def _require_registered_sources_mapped(run_dir: Path, mapped: set[str]) -> None:
    """Reject a run whose registered images use sources outside the frozen map."""
    path = run_dir / "photometric_split.json"
    if not path.is_file():
        return
    data = read_json(path)
    mapping = data.get("image_to_source_id") if isinstance(data, dict) else None
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError(f"Invalid source identity mapping in {path}")
    missing = sorted(set(mapping.values()) - mapped)
    if missing:
        raise ValueError(f"Run source mapping is incomplete for {path}: {missing}")


def _frozen_subset(frozen: dict, source_ids: set[str], scene: str) -> dict:
    """Return the frozen subset whose selected sources exactly match a run."""
    subsets = frozen.get("subsets")
    if not isinstance(subsets, dict) or not subsets:
        raise ValueError(f"frozen.json has no subsets for {scene}")
    matches: list[dict] = []
    for size, entry in subsets.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid frozen subset {scene}/{size}")
        selected = entry.get("selected_sources")
        if (
            not isinstance(selected, list)
            or not selected
            or any(not isinstance(source, str) or not source for source in selected)
            or len(set(selected)) != len(selected)
        ):
            raise ValueError(f"Invalid selected_sources for frozen subset {scene}/{size}")
        frame_limit = entry.get("frame_limit")
        if type(frame_limit) is not int or str(frame_limit) != str(size) or frame_limit != len(selected):
            raise ValueError(f"Frozen subset {scene}/{size} has an inconsistent frame limit")
        validation = entry.get("validation")
        if validation is not None:
            indexes = validation.get("sources") if isinstance(validation, dict) else None
            if (
                not isinstance(indexes, list)
                or any(type(index) is not int for index in indexes)
                or len(set(indexes)) != len(indexes)
                or any(not 0 <= index < len(selected) for index in indexes)
            ):
                raise ValueError(f"Frozen subset {scene}/{size} has invalid validation source indexes")
        if set(selected) == source_ids:
            matches.append(entry)
    if not matches:
        raise ValueError(f"Run sources do not match any frozen {scene} subset")
    if len(matches) > 1:
        raise ValueError(f"Run sources match multiple frozen {scene} subsets")
    return matches[0]


def source_map(
    frozen_root: Path,
    scene: str,
    *,
    run_dir: Path | None = None,
    reference_model_dir: Path | None = None,
) -> dict[str, str]:
    """Map frozen source IDs to distinct reference image names.

    With ``run_dir``, only the frozen subset whose selected sources match the run
    is mapped. ``reference_model_dir`` additionally requires every mapped name to
    exist in the reference COLMAP model.
    """
    path = frozen_root / scene / "frozen.json"
    if not path.is_file():
        raise FileNotFoundError(f"No frozen subset metadata for {scene}: {path}")
    frozen = read_json(path)
    if not isinstance(frozen, dict):
        raise ValueError(f"Invalid frozen metadata for {scene}: {path}")
    origins = frozen.get("selected_source_origins")
    if not isinstance(origins, dict) or not origins:
        raise ValueError(f"frozen.json has no selected_source_origins for {scene}")
    if run_dir is not None:
        selected = set(_frozen_subset(frozen, _run_source_ids(run_dir), scene)["selected_sources"])
    else:
        selected = set(origins)
    mapping: dict[str, str] = {}
    targets: dict[str, str] = {}
    for source in sorted(selected):
        origin = origins.get(source)
        if origin is None:
            raise ValueError(f"frozen selected_source_origins is missing source {scene}/{source}")
        target = _origin_path(origin, scene, source)
        if target in targets:
            raise ValueError(
                f"Frozen sources map to duplicate reference image for {scene}: "
                f"{target} ({targets[target]}, {source})"
            )
        targets[target] = source
        mapping[source] = target
    if run_dir is not None:
        _require_registered_sources_mapped(run_dir, set(mapping))
    if reference_model_dir is not None:
        reference_images = _read_reference_image_names(Path(reference_model_dir))
        missing = sorted(set(mapping.values()) - reference_images)
        if missing:
            raise ValueError(f"Frozen source origins miss reference model images for {scene}: {missing}")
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
        mapping = source_map(frozen_root, scene_id, run_dir=run, reference_model_dir=model)
    except (OSError, ValueError, RuntimeError) as error:
        record["reason"] = f"reference assets unavailable: {error}"
        return record
    record["frozen_source_count"] = len(mapping)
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
