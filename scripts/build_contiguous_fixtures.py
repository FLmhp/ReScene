"""Build contiguous-window fixtures for the dual-GPU FAST geometry study.

The study normally consumes the diversity subsets written by ``freeze_manyview``.
This builder writes a *contiguous* window instead: the first N sorted frames of a
4090 scene, or the first N timestamps of the ETH3D rig for A100.  It copies the
frozen ETH3D manifest beside the new inputs so the original ``ready`` tree stays
untouched, and it refuses to overwrite an existing batch.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rescene.config import profile_config  # noqa: E402
from rescene.preprocess import discover_images, sha256_file, source_id  # noqa: E402
from scripts import dual_gpu_route_study as study  # noqa: E402

RIG_CAMERAS = (4, 5, 6, 7)
A100_WINDOWS = (20, 40)
DEVICE_VIEWS = {"a100": (80, 160), "4090": (12, 24)}
TRAINING_SCENES = {"4090": ("golden-kitchen",), "a100": ("delivery_area",)}
TRAINING_SEEDS = (42, 43, 44)
TRAINING_STEPS = 7_000
TRAINING_OVERRIDES = {"gsplat_packed": True, "gsplat_train_workers": 4}
COLMAP_OVERRIDES = {"colmap_mapper": "global"}


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def write_new_json(path: Path, value: object) -> None:
    """Write JSON atomically and never replace an existing file."""
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite an existing file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _scene_config(device: str, scene: str, entry: object) -> tuple[int, list[int], int | None]:
    """Validate one scene entry against the study's frozen device cell."""
    if not isinstance(entry, dict):
        raise ValueError(f"{scene}: scene configuration must be a mapping")
    expected = study.DEVICE_SCENES[device][scene]
    views = entry.get("views")
    validation = entry.get("validation")
    if not isinstance(validation, list) or len(validation) != expected["validation"]:
        raise ValueError(f"{scene}: validation must list {expected['validation']} zero-based indexes")
    timestamps = None
    if device == "a100":
        timestamps = entry.get("timestamps")
        if type(timestamps) is not int or timestamps not in A100_WINDOWS:
            raise ValueError(f"{scene}: timestamps must be one of {A100_WINDOWS}")
        if views != len(RIG_CAMERAS) * timestamps:
            raise ValueError(f"{scene}: A100 views must equal {len(RIG_CAMERAS)} cameras times {timestamps} timestamps")
    elif views not in DEVICE_VIEWS[device]:
        raise ValueError(f"{scene}: views must be one of {DEVICE_VIEWS[device]} for {device}")
    if any(type(index) is not int or not 0 <= index < int(views) for index in validation) or len(
        set(validation)
    ) != len(validation):
        raise ValueError(f"{scene}: validation indexes must be unique and inside the window")
    return int(views), list(validation), timestamps


def select_4090_window(source: Path, views: int) -> list[str]:
    """Return the contiguous window of sorted frame names for a 4090 scene."""
    if not source.is_dir():
        raise FileNotFoundError(f"Missing 4090 scene source: {source}")
    names = [source_id(source, image) for image in discover_images(source)]
    if len(names) < views:
        raise ValueError(f"{source}: only {len(names)} frames available, need {views}")
    return names[:views]


def build_4090_scene(source: Path, window: list[str], destination: Path) -> dict[str, str]:
    """Copy the contiguous window and return the copied files' SHA-256."""
    destination.mkdir(parents=True)
    hashes: dict[str, str] = {}
    for name in window:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, target)
        hashes[name] = sha256_file(target)
    return hashes


def _rig_frames(source_root: Path) -> dict[int, dict[int, Path]]:
    """Group the raw ETH3D rig images by timestamp and camera."""
    grouped: dict[int, dict[int, Path]] = {}
    for camera in RIG_CAMERAS:
        directory = source_root / f"images_rig_cam{camera}_undistorted"
        if not directory.is_dir():
            raise FileNotFoundError(f"Missing ETH3D rig camera directory: {directory}")
        for path in sorted(directory.glob("*.png")):
            if not path.stem.isdecimal():
                raise ValueError(f"Unexpected ETH3D rig image path: {path}")
            grouped.setdefault(int(path.stem), {})[camera] = path
    return grouped


def select_a100_window(scene: str, frozen: dict, timestamps: int) -> tuple[Path, dict[int, dict[int, Path]], list[int]]:
    """Return the rig frame index and the first contiguous complete timestamps."""
    source_root = Path(str(frozen.get("source_root") or ""))
    if not source_root.is_dir():
        raise FileNotFoundError(f"{scene}: frozen source_root is missing: {source_root}")
    grouped = _rig_frames(source_root)
    complete = [timestamp for timestamp, cameras in sorted(grouped.items()) if len(cameras) == len(RIG_CAMERAS)]
    if len(complete) < timestamps:
        raise ValueError(f"{scene}: only {len(complete)} complete timestamps, need {timestamps}")
    return source_root, grouped, complete[:timestamps]


def build_a100_scene(
    source_root: Path,
    grouped: dict[int, dict[int, Path]],
    window: list[int],
    destination: Path,
) -> tuple[dict[str, str], dict[str, dict]]:
    """Copy one contiguous window with canonical names and return hashes and origins."""
    destination.mkdir(parents=True)
    hashes: dict[str, str] = {}
    origins: dict[str, dict] = {}
    for timestamp in window:
        for camera in RIG_CAMERAS:
            path = grouped[timestamp][camera]
            name = f"{timestamp:020d}_cam{camera:02d}.png"
            shutil.copy2(path, destination / name)
            hashes[name] = sha256_file(destination / name)
            origins[name] = {
                "camera": camera,
                "timestamp_ns": timestamp,
                "path": path.relative_to(source_root).as_posix(),
            }
    return hashes, origins


def merge_frozen(
    scene: str,
    frozen: dict,
    destination: Path,
    selected: list[str],
    hashes: dict[str, str],
    origins: dict[str, dict],
    indexes: list[int],
) -> dict:
    """Return a batch manifest whose 80 subset is the contiguous window."""
    merged_origins = dict(frozen.get("selected_source_origins") or {})
    for name, origin in origins.items():
        existing = merged_origins.get(name)
        if existing is not None and existing != origin:
            raise ValueError(f"{scene}: frozen origin for {name} conflicts with the batch window")
        merged_origins[name] = origin
    subsets = dict(frozen.get("subsets") or {})
    subsets[str(len(selected))] = {
        "scene": str(destination),
        "scene_id": scene,
        "selected_sources": list(selected),
        "source_sha256": dict(hashes),
        "validation": {"sources": list(indexes)},
        "frame_limit": len(selected),
    }
    payload = dict(frozen)
    payload["subsets"] = subsets
    payload["selected_source_origins"] = merged_origins
    payload["validation_source_ids"] = [selected[index] for index in indexes]
    return payload


def _training_specs(
    work_root: Path, fixtures: dict, lock: dict, device: str, training_overrides: dict
) -> tuple[list[Path], list[dict]]:
    """Write every per-seed training-opt baseline/optimized pair and its two waves."""
    specs: list[Path] = []
    entries: list[dict] = []
    opt_entries: list[dict] = []
    for scene in TRAINING_SCENES[device]:
        if scene not in fixtures["scenes"]:
            continue
        context = study.scene_context(fixtures, scene)
        profile_limit = profile_config(study.ROUTE_PROFILE[study.ROUTE_VGGT]).max_frames
        window_overrides = {"max_frames": context["views"]} if context["views"] > profile_limit else {}
        pair_overrides = {**window_overrides, **training_overrides}
        for seed in TRAINING_SEEDS:
            base = study.build_spec(
                fixtures,
                work_root,
                "training-opt",
                scene,
                seed,
                study.ROUTE_VGGT,
                TRAINING_STEPS,
                context,
                lock,
            )
            base["candidate_id"] = f"{scene}-{context['views']}-{study.ROUTE_VGGT}-base-s{seed}-{TRAINING_STEPS}"
            base["purpose"] = f"{device} {scene} fast-vggt-v1 training-opt baseline seed {seed} {TRAINING_STEPS} steps"
            base["overrides"] = dict(pair_overrides)
            optimized = json.loads(json.dumps(base))
            optimized["candidate_id"] = f"{scene}-{context['views']}-{study.ROUTE_VGGT}-opt-s{seed}-{TRAINING_STEPS}"
            optimized["purpose"] = (
                f"{device} {scene} fast-vggt-v1 training-opt packed seed {seed} {TRAINING_STEPS} steps"
            )
            optimized["overrides"] = {**pair_overrides, **TRAINING_OVERRIDES}
            for spec, is_optimized in ((base, False), (optimized, True)):
                path = study.spec_path(work_root, "training-opt", spec["candidate_id"])
                write_new_json(path, spec)
                specs.append(path)
                entry = study._trial_entry(path, spec)
                entries.append(entry)
                if is_optimized:
                    opt_entries.append(entry)
    write_new_json(work_root / "plans" / "training-opt" / "wave-01.json", entries)
    write_new_json(work_root / "plans" / "training-opt" / "wave-opt-only.json", opt_entries)
    return specs, [
        work_root / "plans" / "training-opt" / "wave-01.json",
        work_root / "plans" / "training-opt" / "wave-opt-only.json",
    ]


def build(config_path: Path, work_root: Path) -> dict:
    """Write one contiguous-window batch and return its audit summary."""
    config = read_json(config_path)
    device = config.get("device")
    if device not in study.DEVICE_SCENES:
        raise ValueError("Config device must be a100 or 4090")
    commit = config.get("source_commit")
    if not isinstance(commit, str) or not study.COMMIT_PATTERN.fullmatch(commit):
        raise ValueError("Config must record a full lowercase 40-character source_commit")
    scenes = config.get("scenes")
    if not isinstance(scenes, dict) or not scenes:
        raise ValueError("Config must provide a nonempty scenes mapping")
    eth3d_value = config.get("eth3d_root")
    if device == "a100":
        if not isinstance(eth3d_value, str) or not Path(eth3d_value).is_dir():
            raise ValueError("A100 configs require an existing eth3d_root")
        eth3d = Path(eth3d_value)
    else:
        if eth3d_value is not None:
            raise ValueError("4090 configs must set eth3d_root to null")
        eth3d = None
    windows = {}
    for scene, entry in scenes.items():
        if scene not in study.DEVICE_SCENES[device]:
            raise ValueError(f"Unsupported {device} scene: {scene}")
        windows[scene] = _scene_config(device, scene, entry)
    targets = [work_root / "inputs" / scene for scene in scenes]
    if device == "a100":
        targets.extend(work_root / "fixtures" / "eth3d-ready" / scene / "frozen.json" for scene in scenes)
    targets.append(work_root / "fixtures.json")
    for target in targets:
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite an existing batch path: {target}")
    training = device in TRAINING_SCENES and any(scene in scenes for scene in TRAINING_SCENES[device])
    prepared = {}
    for scene in scenes:
        entry = scenes[scene]
        views, indexes, timestamps = windows[scene]
        if device == "4090":
            source = Path(str(entry.get("source") or ""))
            prepared[scene] = (source, select_4090_window(source, views), indexes)
        else:
            ready = eth3d / "ready" / scene / "frozen.json"
            if not ready.is_file():
                raise FileNotFoundError(f"Missing A100 frozen metadata: {ready}")
            frozen = read_json(ready)
            source_root, grouped, window = select_a100_window(scene, frozen, int(timestamps))
            prepared[scene] = (frozen, source_root, grouped, window, indexes)
    training_overrides = config.get("training_overrides") or {}
    if not isinstance(training_overrides, dict) or any(
        not isinstance(key, str) or not key for key in training_overrides
    ):
        raise ValueError("training_overrides must be a mapping of profile override names")
    lock = study.environment_lock(work_root) if training else None
    work_root.mkdir(parents=True, exist_ok=True)
    fixture_scenes = {}
    for scene, item in prepared.items():
        destination = work_root / "inputs" / scene
        if device == "4090":
            source, window, indexes = item
            hashes = build_4090_scene(source, window, destination)
            selected = list(window)
        else:
            frozen, source_root, grouped, window, indexes = item
            hashes, origins = build_a100_scene(source_root, grouped, window, destination)
            selected = sorted(hashes)
            payload = merge_frozen(scene, frozen, destination, selected, hashes, origins, indexes)
            write_new_json(work_root / "fixtures" / "eth3d-ready" / scene / "frozen.json", payload)
        fixture_scenes[scene] = {
            "path": str(destination),
            "selected_sources": selected,
            "source_sha256": hashes,
            "validation": {"sources": indexes},
        }
    fixtures_payload = {
        "device": device,
        "source_commit": commit,
        "eth3d_root": str(eth3d) if eth3d is not None else None,
        "route_overrides": {study.ROUTE_COLMAP: dict(COLMAP_OVERRIDES)},
        "scenes": fixture_scenes,
    }
    if device == "a100":
        fixtures_payload["frozen_root"] = str(work_root / "fixtures" / "eth3d-ready")
    official = config.get("official")
    if official is not None:
        if not isinstance(official, dict):
            raise ValueError("Config official must be a mapping when present")
        fixtures_payload["official"] = dict(official)
    fixtures_path = work_root / "fixtures.json"
    write_new_json(fixtures_path, fixtures_payload)
    fixtures = study.load_fixtures(fixtures_path, work_root)
    contexts = {scene: study.scene_context(fixtures, scene) for scene in scenes}
    specs: list[Path] = []
    plans: list[Path] = []
    if training:
        specs, plans = _training_specs(work_root, fixtures, lock, device, dict(training_overrides))
    return {
        "work_root": str(work_root),
        "fixtures": str(fixtures_path),
        "device": device,
        "scenes": {
            scene: {
                "path": str(contexts[scene]["path"]),
                "views": contexts[scene]["views"],
                "validation": list(contexts[scene]["validation"]["sources"]),
            }
            for scene in scenes
        },
        "specs": [str(path) for path in specs],
        "plans": [str(path) for path in plans],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    args = parser.parse_args()
    result = build(args.config.resolve(), args.work_root.resolve())
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
