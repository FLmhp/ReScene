"""Plan and gate the dual-GPU FAST geometry route study.

The adapter emits one supervisor-compatible wave at a time and gates the
resulting evidence without retrying failed trials.  It only understands the
FAST VGGT control, the FAST sparse-COLMAP candidate and the BALANCED VGGT
replacement reference.  Everything else stays owned by ``route_experiments_v3``
and ``supervise_route_experiments``.

Confirmation on either host requires the other device's passing screen gate at
``$WORK/route-gate-screen-<peer-device>.json`` (for example
``route-gate-screen-a100.json`` while confirming on the 4090).  Each host writes
its own ``$WORK/route-gate-screen.json``; the peer file is copied under that
exact name.  At least one cell in the two gates must evidence a real FAST
algorithm failure recovered by a healthy same-device reference.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import sys
from dataclasses import replace
from pathlib import Path

from rescene.preprocess import discover_images, sha256_file, source_id

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ROUTE_VGGT = "fast-vggt-v1"
ROUTE_COLMAP = "fast-colmap-sparse-v1"
ROUTE_BALANCED = "balanced-vggt-reference-v1"
ROUTES = (ROUTE_VGGT, ROUTE_COLMAP, ROUTE_BALANCED)
STEPS = (100, 7_000)
ROUTE_PROFILE = {
    ROUTE_VGGT: "fast",
    ROUTE_COLMAP: "fast",
    ROUTE_BALANCED: "balanced",
}
ROUTE_BACKEND = {ROUTE_VGGT: "vggt", ROUTE_COLMAP: "colmap"}
GPU_LIMIT_MIB = {"a100": 37 * 1024, "4090": 22 * 1024}
A100_WINDOW_VIEWS = (80, 160)
DEVICE_DATASET = {"a100": "eth3d-lowres-manyview", "4090": "rescene-public-manyview"}
DEVICE_SCENES = {
    "a100": {
        "delivery_area": {"views": 80, "validation": 8},
        "playground": {"views": 80, "validation": 8},
        "terrains": {"views": 80, "validation": 8},
        "forest": {"views": 80, "validation": 8},
    },
    "4090": {
        "golden-kitchen": {"views": 12, "validation": 3},
        "playground": {"views": 12, "validation": 2},
    },
}
DEVICE_CELLS = {
    "a100": {
        "screen": (("delivery_area", 42), ("playground", 42)),
        "confirm": (
            ("delivery_area", 43),
            ("delivery_area", 44),
            ("playground", 43),
            ("playground", 44),
            ("terrains", 42),
            ("forest", 42),
        ),
    },
    "4090": {
        "screen": (("golden-kitchen", 42), ("playground", 42)),
        "confirm": (
            ("golden-kitchen", 43),
            ("golden-kitchen", 44),
            ("playground", 43),
            ("playground", 44),
        ),
    },
}
WALL_SECONDS = {100: 600, 7_000: 2_400}
EXPECTED_WRITE_BYTES = 5 * 1024**3
ENVIRONMENT_KEYS = (
    "python",
    "platform",
    "source_tree_sha256",
    "vendor_source_tree_sha256",
    "vggt_checkpoint_sha256",
    "vggsfm_tracker_sha256",
    "dinov2_checkpoint_sha256",
)
BATCH_PATTERN = re.compile(r"^dual-route-(.+)-([0-9a-f]{12})$")
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_FAILURE_REASONS = (
    "empty_sparse",
    "ba_failed",
    "no reconstruction can be built with ba",
    "frozen_views_missing",
    "training_nonfinite",
    "no gradient",
    "zero gradient",
    "registration_failed",
    "registration failed",
    "registration failure",
    "failed to register",
    "could not register",
    "not enough registered",
    "no good initial image pair",
    "insufficient registered",
    "insufficient registration",
)
FROZEN_VIEWS_MISSING_MARKERS = (
    # Raised by gsplat_runner when registered cameras omit a frozen validation source.
    "validation sources are missing from registered images",
    "frozen_views_missing",
)
OOM_MARKERS = ("out of memory", "cuda oom", "cuda_oom", "cublas_status_alloc_failed")
TIMEOUT_MARKERS = ("deadline", "timed out", "timeout", "stage runtime bound")
EXTERNAL_MARKERS = ("external gpu", "foreign gpu", "external pid")
RESOURCE_MARKERS = (
    "no space left",
    "insufficient disk",
    "corrupt",
    "modulenotfounderror",
    "importerror",
    "filenotfounderror",
    "command not found",
    "unexpected command",
    "supervisor-error",
)
NONFINITE_MARKERS = (
    "non-finite",
    "nonfinite",
    "non finite",
    "not finite",
    "nan loss",
    "loss is nan",
    "no gradient",
    "zero gradient",
)


def read_json(path: Path) -> dict:
    """Read a JSON object from disk."""
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def atomic_json(path: Path, value: object) -> None:
    """Write JSON atomically, rejecting non-finite numbers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def finite_number(value: object) -> bool:
    """True for a finite int or float that is not a bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def positive_number(value: object) -> bool:
    """True for a positive finite int or float."""
    return finite_number(value) and float(value) > 0


def nonempty_string(value: object) -> bool:
    """True for a nonempty string."""
    return isinstance(value, str) and bool(value.strip())


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _trial_config(spec: dict):
    from scripts.route_experiments_v3 import trial_config

    return trial_config(spec)


def trial_name(scene: str, views: int, route: str, seed: int, steps: int) -> str:
    """Return the study's canonical trial name."""
    return f"{scene}-{views}-{route}-s{seed}-{steps}"


def spec_path(work_root: Path, stage: str, name: str) -> Path:
    return work_root / "specs" / stage / f"{name}.json"


def batch_name(work_root: Path, fixtures: dict) -> str:
    """Validate the batch directory name against the source commit."""
    match = BATCH_PATTERN.fullmatch(work_root.name)
    if not match:
        raise ValueError(f"Work root must be named dual-route-<UTC>-<commit12>, got {work_root.name!r}")
    commit = fixtures.get("source_commit")
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
        raise ValueError("Fixtures must record a full lowercase 40-character source_commit")
    if match.group(2) != commit[:12]:
        raise ValueError("Work-root commit suffix does not match fixtures source_commit")
    return work_root.name


def load_fixtures(path: Path, work_root: Path) -> dict:
    """Load and validate the fixture envelope shared by plan and gate."""
    fixtures = read_json(path)
    device = fixtures.get("device")
    if device not in DEVICE_SCENES:
        raise ValueError("Fixtures device must be a100 or 4090")
    batch_name(work_root, fixtures)
    scenes = fixtures.get("scenes")
    if not isinstance(scenes, dict) or not scenes:
        raise ValueError("Fixtures must provide a nonempty scenes mapping")
    eth3d = fixtures.get("eth3d_root")
    if device == "a100":
        if not nonempty_string(eth3d) or not Path(str(eth3d)).is_dir():
            raise ValueError("A100 fixtures require an existing eth3d_root")
        frozen_root = fixtures.get("frozen_root")
        if frozen_root is not None and (not nonempty_string(frozen_root) or not Path(str(frozen_root)).is_dir()):
            raise ValueError("A100 fixtures frozen_root must be an existing directory")
    elif eth3d is not None:
        raise ValueError("4090 fixtures must set eth3d_root to null")
    if device != "a100" and "frozen_root" in fixtures:
        raise ValueError("Only A100 fixtures may set frozen_root")
    overrides = fixtures.get("route_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("Fixtures route_overrides must be a mapping of route to overrides")
    for route, value in overrides.items():
        if route not in ROUTES:
            raise ValueError(f"Unsupported route in route_overrides: {route}")
        if not isinstance(value, dict):
            raise ValueError(f"Fixtures route_overrides for {route} must be a mapping")
    for scene in scenes:
        if scene not in DEVICE_SCENES[device]:
            raise ValueError(f"Unsupported {device} scene: {scene}")
    return fixtures


def _scene_fields(fixtures: dict, scene: str) -> dict:
    entry = fixtures["scenes"].get(scene)
    if not isinstance(entry, dict):
        raise ValueError(f"Fixtures are missing scene {scene}")
    expected = DEVICE_SCENES[fixtures["device"]][scene]
    path = entry.get("path")
    if not nonempty_string(path) or not Path(str(path)).is_dir():
        raise ValueError(f"{scene}: path must be an existing image directory")
    selected = entry.get("selected_sources")
    hashes = entry.get("source_sha256")
    validation = entry.get("validation")
    if not isinstance(selected, list) or not selected or any(not nonempty_string(item) for item in selected):
        raise ValueError(f"{scene}: selected_sources must be a nonempty string list")
    if len(selected) != len(set(selected)):
        raise ValueError(f"{scene}: selected_sources contains duplicates")
    allowed_views = A100_WINDOW_VIEWS if fixtures["device"] == "a100" else (expected["views"],)
    if len(selected) not in allowed_views:
        raise ValueError(f"{scene}: expected frozen views in {allowed_views}, got {len(selected)}")
    if not isinstance(hashes, dict) or set(hashes) != set(selected):
        raise ValueError(f"{scene}: source_sha256 must cover exactly the selected sources")
    if any(not isinstance(value, str) or not SHA256_PATTERN.fullmatch(value) for value in hashes.values()):
        raise ValueError(f"{scene}: source_sha256 values must be lowercase SHA-256")
    if not isinstance(validation, dict) or not isinstance(validation.get("sources"), list):
        raise ValueError(f"{scene}: validation.sources must be a list of zero-based indexes")
    indexes = validation["sources"]
    if (
        not indexes
        or any(type(index) is not int or index < 0 or index >= len(selected) for index in indexes)
        or len(indexes) != len(set(indexes))
    ):
        raise ValueError(f"{scene}: validation indexes must be unique and within the source list")
    if len(indexes) != expected["validation"]:
        raise ValueError(f"{scene}: expected {expected['validation']} frozen validation views, got {len(indexes)}")
    return entry


def _a100_scene_assets(fixtures: dict, scene: str, selected: list[str], hashes: dict, indexes: list[int]) -> dict:
    eth3d = Path(str(fixtures["eth3d_root"]))
    frozen_root = Path(str(fixtures.get("frozen_root") or (eth3d / "ready")))
    frozen_path = frozen_root / scene / "frozen.json"
    if not frozen_path.is_file():
        raise FileNotFoundError(f"Missing A100 frozen metadata: {frozen_path}")
    frozen = read_json(frozen_path)
    subset_key = str(len(selected))
    subset = (frozen.get("subsets") or {}).get(subset_key)
    if not isinstance(subset, dict):
        raise ValueError(f"{scene}: frozen.json has no subsets['{subset_key}']")
    if subset.get("selected_sources") != selected:
        raise ValueError(f"{scene}: fixture selected_sources differ from frozen subsets['{subset_key}']")
    if subset.get("source_sha256") != hashes:
        raise ValueError(f"{scene}: fixture source_sha256 differs from frozen subsets['{subset_key}']")
    if (subset.get("validation") or {}).get("sources") != indexes:
        raise ValueError(f"{scene}: fixture validation indexes differ from frozen subsets['{subset_key}']")
    origins = frozen.get("selected_source_origins")
    if not isinstance(origins, dict) or not set(selected) <= set(origins):
        raise ValueError(f"{scene}: frozen.json must map every selected source to an origin")
    selected_origins = {source: origins[source] for source in selected}
    for source, origin in selected_origins.items():
        if not isinstance(origin, dict) or not nonempty_string(origin.get("path")):
            raise ValueError(f"{scene}: invalid origin for {source}")
    origin_paths = [str(origin["path"]) for origin in selected_origins.values()]
    duplicates = sorted({path for path in origin_paths if origin_paths.count(path) > 1})
    if duplicates:
        raise ValueError(f"{scene}: duplicate frozen origin reference paths: {duplicates[:5]}")
    model = eth3d / "reference" / scene / "rig_calibration_undistorted"
    if not any((model / f"images.{extension}").is_file() for extension in ("txt", "bin")):
        raise FileNotFoundError(f"{scene}: missing reference camera model: {model}")
    ground_truth = eth3d / "reference" / scene / "rig_scan_eval" / "scan_alignment.mlp"
    if not ground_truth.is_file():
        raise FileNotFoundError(f"{scene}: missing reference scan for official evaluation: {ground_truth}")
    official = fixtures.get("official") if isinstance(fixtures.get("official"), dict) else {}
    evaluator = Path(
        str(
            official.get("evaluator")
            or fixtures.get("official_evaluator")
            or ROOT / "third_party" / "multi-view-evaluation" / "build" / "ETH3DMultiViewEvaluation"
        )
    )
    if not evaluator.is_file():
        raise FileNotFoundError(f"{scene}: official evaluator is missing: {evaluator}")
    evaluator_sha256 = sha256_file(evaluator)
    frozen_evaluator_sha256 = official.get("evaluator_sha256") or fixtures.get("official_evaluator_sha256")
    if frozen_evaluator_sha256 is not None and frozen_evaluator_sha256 != evaluator_sha256:
        raise ValueError(f"{scene}: official evaluator SHA-256 differs from the frozen fixture")
    poses = reference_poses(model)
    centers = {name: pose[0] for name, pose in poses.items()}
    missing = sorted(path for path in origin_paths if path not in centers)
    if missing:
        raise ValueError(f"{scene}: reference model is missing frozen origins: {missing[:5]}")
    frozen_poses = {path: poses[path] for path in origin_paths}
    return {
        "eth3d_root": eth3d,
        "origins": selected_origins,
        "poses": frozen_poses,
        "centers": centers,
        "diagonal": diagonal(centers[path] for path in origin_paths),
        "reference_model": model,
        "reference_model_digest": model_digest(model),
        "ground_truth_mlp": ground_truth,
        "ground_truth_mlp_sha256": sha256_file(ground_truth),
        "evaluator": evaluator,
        "evaluator_sha256": evaluator_sha256,
        "controls": sim3_controls(frozen_poses),
    }


def scene_context(fixtures: dict, scene: str, cache: dict | None = None) -> dict:
    """Validate one frozen scene and return its immutable identity."""
    cache = cache if cache is not None else {}
    key = (fixtures["device"], scene)
    if key in cache:
        return cache[key]
    entry = _scene_fields(fixtures, scene)
    path = Path(str(entry["path"])).resolve()
    images = discover_images(path)
    names = [source_id(path, image.resolve()) for image in images]
    actual_hashes = {name: sha256_file(image) for name, image in zip(names, images, strict=True)}
    if entry["selected_sources"] != names:
        raise ValueError(f"{scene}: selected_sources must match the sorted source filenames exactly")
    if entry["source_sha256"] != actual_hashes:
        raise ValueError(f"{scene}: actual source SHA-256 differs from the fixture")
    indexes = entry["validation"]["sources"]
    validation = [names[index] for index in indexes]
    context = {
        "scene": scene,
        "path": path,
        "views": len(names),
        "selected_sources": list(names),
        "source_sha256": actual_hashes,
        "validation": {"sources": list(indexes)},
        "validation_sources": validation,
        "assets": None,
    }
    if fixtures["device"] == "a100":
        context["assets"] = _a100_scene_assets(fixtures, scene, names, actual_hashes, indexes)
    cache[key] = context
    return context


def _quaternion_rotation(values: list[str]) -> list[list[float]]:
    qw, qx, qy, qz = (float(item) for item in values[:4])
    norm = math.sqrt(qw * qw + qx * qx + qy * qy + qz * qz)
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError("Invalid reference quaternion")
    qw, qx, qy, qz = qw / norm, qx / norm, qy / norm, qz / norm
    return [
        [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
        [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
        [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)],
    ]


def read_reference_poses(path: Path) -> dict[str, tuple[tuple[float, float, float], list[list[float]]]]:
    """Read camera centers and world-to-camera rotations from a COLMAP images.txt."""
    lines = path.read_text(encoding="utf-8").splitlines()
    poses: dict[str, tuple[tuple[float, float, float], list[list[float]]]] = {}
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 10:
            raise ValueError(f"Invalid COLMAP image record in {path}: {line[:120]}")
        try:
            rotation = _quaternion_rotation(fields[1:5])
            translation = [float(item) for item in fields[5:8]]
        except ValueError as error:
            raise ValueError(f"Invalid COLMAP pose in {path}: {line[:120]}") from error
        name = " ".join(fields[9:])
        if name in poses:
            raise ValueError(f"Duplicate reference image name: {name}")
        center = [-sum(rotation[row][column] * translation[row] for row in range(3)) for column in range(3)]
        if not all(math.isfinite(value) for value in center):
            raise ValueError(f"Non-finite reference camera center for {name}")
        poses[name] = ((center[0], center[1], center[2]), rotation)
        index += 1  # POINTS2D line
    if not poses:
        raise ValueError(f"Reference model has no cameras: {path}")
    return poses


def reference_poses(model: Path) -> dict[str, tuple[tuple[float, float, float], list[list[float]]]]:
    """Read centers and rotations from a text or binary COLMAP reference model."""
    images_txt = model / "images.txt"
    if images_txt.is_file():
        return read_reference_poses(images_txt)
    try:
        import pycolmap
    except ImportError as error:
        raise RuntimeError("Binary reference models require pycolmap") from error
    reconstruction = pycolmap.Reconstruction(model)
    poses = {}
    for image in reconstruction.images.values():
        center = image.projection_center()
        rotation = image.cam_from_world().rotation.matrix()
        point = (float(center[0]), float(center[1]), float(center[2]))
        if not all(math.isfinite(value) for value in point):
            raise ValueError(f"Non-finite reference camera center for {image.name}")
        matrix = [[float(rotation[row][column]) for column in range(3)] for row in range(3)]
        poses[image.name] = (point, matrix)
    if not poses:
        raise ValueError(f"Reference model has no cameras: {model}")
    return poses


def model_digest(directory: Path) -> dict[str, object]:
    """Hash the same model files the evaluator freezes."""
    names = ("cameras.txt", "images.txt", "points3D.txt")
    files = {name: sha256_file(directory / name) for name in names if (directory / name).is_file()}
    if not files:
        files = {path.name: sha256_file(path) for path in sorted(directory.glob("*.bin"))}
    if not files:
        raise ValueError(f"Reference model has no hashable files: {directory}")
    combined = hashlib.sha256(
        "".join(f"{name}\0{digest}\n" for name, digest in sorted(files.items())).encode()
    ).hexdigest()
    return {"files": files, "combined_sha256": combined}


def sim3_controls(poses: dict[str, tuple[tuple[float, float, float], list[list[float]]]]) -> dict:
    """Run reference-to-reference and known non-trivial Sim(3) controls."""
    import numpy as np

    from rescene.evaluation import pose_errors

    names = sorted(poses)
    if len(names) < 3:
        raise ValueError("Sim(3) controls require at least three reference cameras")
    centers = np.asarray([poses[name][0] for name in names], dtype=np.float64)
    rotations = np.asarray([poses[name][1] for name in names], dtype=np.float64)
    reference_ate, reference_rotation, _ = pose_errors(centers, centers, rotations, rotations)
    if reference_ate > 1e-6 or reference_rotation > 1e-4:
        raise ValueError(
            f"Reference-to-reference Sim(3) control failed: ATE={reference_ate} rotation={reference_rotation}"
        )
    scale = 1.7
    angle = math.radians(37.0)
    rotation_z = np.asarray(
        [
            [math.cos(angle), -math.sin(angle), 0.0],
            [math.sin(angle), math.cos(angle), 0.0],
            [0.0, 0.0, 1.0],
        ]
    )
    translation = np.asarray([3.0, -2.0, 1.0])
    transformed_centers = scale * (centers @ rotation_z.T) + translation
    transformed_rotations = rotations @ rotation_z.T
    control_ate, control_rotation, (recovered_scale, _, _) = pose_errors(
        transformed_centers,
        centers,
        transformed_rotations,
        rotations,
    )
    expected_recovered_scale = 1.0 / scale
    if abs(recovered_scale - expected_recovered_scale) > 1e-6 or control_ate > 1e-5 or control_rotation > 1e-4:
        raise ValueError(
            "Known Sim(3) positive control failed: "
            f"scale={recovered_scale} expected={expected_recovered_scale} "
            f"ATE={control_ate} rotation={control_rotation}"
        )
    return {
        "passed": True,
        "reference_ate": reference_ate,
        "reference_rotation_error": reference_rotation,
        "control_ate": control_ate,
        "control_rotation_error": control_rotation,
        "control_scale": scale,
        "expected_recovered_scale": expected_recovered_scale,
        "recovered_scale": recovered_scale,
    }


def diagonal(points) -> float:
    """Return the diagonal of the axis-aligned bounding box."""
    values = list(points)
    if not values:
        raise ValueError("Cannot measure a bounding box without points")
    lows = [min(point[axis] for point in values) for axis in range(3)]
    highs = [max(point[axis] for point in values) for axis in range(3)]
    result = math.sqrt(sum((highs[axis] - lows[axis]) ** 2 for axis in range(3)))
    if not math.isfinite(result) or result <= 0:
        raise ValueError("Reference camera bounding-box diagonal must be positive and finite")
    return result


def _archive_root(work_root: Path) -> Path:
    value = os.environ.get("RESCENE_EXPERIMENT_ARCHIVE")
    return Path(value) if value else work_root / "archive"


def environment_lock(work_root: Path) -> dict:
    """Load the one environment lock written for this batch."""
    path = _archive_root(work_root) / "environment-lock.json"
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing environment lock; run a100_large_study.py --write-environment-lock first: {path}"
        )
    payload = read_json(path)
    for key in ENVIRONMENT_KEYS:
        if key not in payload:
            raise ValueError(f"Environment lock is missing {key}: {path}")
    if not nonempty_string(payload.get("source_tree_sha256")):
        raise ValueError("Environment lock has no source_tree_sha256")
    if not nonempty_string(payload.get("vggt_checkpoint_sha256")):
        raise ValueError("Environment lock has no VGGT checkpoint identity")
    identity = {key: payload.get(key) for key in ENVIRONMENT_KEYS}
    return {"path": path, "sha256": sha256_file(path), "payload": payload, "identity": identity}


def build_spec(
    fixtures: dict,
    work_root: Path,
    stage: str,
    scene: str,
    seed: int,
    route: str,
    steps: int,
    context: dict,
    lock: dict,
) -> dict:
    """Build the frozen v3 specification for one study trial."""
    if route not in ROUTES:
        raise ValueError(f"Unsupported route: {route}")
    if steps not in STEPS:
        raise ValueError(f"Unsupported step budget: {steps}")
    profile = ROUTE_PROFILE[route]
    name = trial_name(scene, context["views"], route, seed, steps)
    group = {
        "batch": batch_name(work_root, fixtures),
        "device": fixtures["device"],
        "stage": stage,
        "scene_id": scene,
        "seed": seed,
        "views": context["views"],
        "route": route,
        "steps": steps,
    }
    spec = {
        "dataset": DEVICE_DATASET[fixtures["device"]],
        "batch": group["batch"],
        "source_commit": fixtures["source_commit"],
        "scene": str(context["path"]),
        "scene_id": scene,
        "size": context["views"],
        "profile": profile,
        "frame_limit": context["views"],
        "candidate_id": name,
        "selected_sources": list(context["selected_sources"]),
        "source_sha256": dict(context["source_sha256"]),
        "validation": {"sources": list(context["validation"]["sources"])},
        "seed": seed,
        "steps": steps,
        "group": group,
        "purpose": f"{fixtures['device']} {route} {stage} {scene} seed {seed} {steps} steps",
        "overrides": dict(fixtures.get("route_overrides", {}).get(route, {})),
        "environment_lock": str(lock["path"]),
        "environment_lock_sha256": lock["sha256"],
        "keep_artifacts": True,
        "allow_missing_validation": False,
        "retain_frozen_sources": True,
        "pose_and_gt_geometry": (
            "official ETH3D 2 cm point F1 and reference camera poses"
            if fixtures["device"] == "a100"
            else "not measured; photometric holdout only"
        ),
    }
    if route in ROUTE_BACKEND:
        spec["fast_geometry_backend"] = ROUTE_BACKEND[route]
    if context["assets"] is not None:
        assets = context["assets"]
        spec["official_assets"] = {
            "evaluator": str(assets["evaluator"]),
            "evaluator_sha256": assets["evaluator_sha256"],
            "reference_model": str(assets["reference_model"]),
            "reference_model_digest": assets["reference_model_digest"],
            "ground_truth_mlp": str(assets["ground_truth_mlp"]),
            "ground_truth_mlp_sha256": assets["ground_truth_mlp_sha256"],
        }
    return spec


def _identity_payload(spec: dict, context: dict) -> str:
    config = _trial_config(spec)
    return json.dumps(
        {
            "configuration": config.to_dict(),
            "specification": spec,
            "sources": context["source_sha256"],
            "repeat": 1,
        },
        sort_keys=True,
    )


def _parse_plan(path: Path) -> list[dict]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        value = value.get("trials")
    if not isinstance(value, list) or not value:
        raise ValueError(f"Trial plan must be a nonempty list: {path}")
    trials = []
    for entry in value:
        if not isinstance(entry, dict) or not nonempty_string(entry.get("name")):
            raise ValueError(f"Invalid trial entry in {path}")
        trials.append(entry)
    return trials


def wave_files(work_root: Path, stage: str) -> list[Path]:
    directory = work_root / "plans" / stage
    if not directory.is_dir():
        return []
    return sorted(directory.glob("wave-*.json"), key=lambda path: int(path.stem.split("-")[1]))


def _plan_statuses(work_root: Path) -> list[dict]:
    directory = work_root / "plan-status"
    results = []
    if not directory.is_dir():
        return results
    for path in sorted(directory.glob("*.json")):
        try:
            payload = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(payload.get("trials"), dict):
            results.append(payload)
    return results


def _wave_finished(work_root: Path, trials: list[dict]) -> bool:
    names = {str(trial["name"]) for trial in trials}
    for status in _plan_statuses(work_root):
        if set(status["trials"]) == names:
            return True
    return all((work_root / "resources" / f"{name}.json").is_file() for name in names)


def planned_names(work_root: Path, stage: str) -> set[str]:
    names: set[str] = set()
    for path in wave_files(work_root, stage):
        for trial in _parse_plan(path):
            names.add(str(trial["name"]))
    return names


def _check_waves_environment(work_root: Path, stage: str, lock: dict) -> None:
    for path in wave_files(work_root, stage):
        for entry in _parse_plan(path):
            spec_path = Path(str(entry.get("spec")))
            if not spec_path.is_file():
                raise FileNotFoundError(f"Planned specification is missing: {spec_path}")
            spec = read_json(spec_path)
            if spec.get("environment_lock_sha256") != lock["sha256"]:
                raise ValueError(f"Environment lock changed after {path.name}; refusing to plan another wave")


def _existing_wave(work_root: Path, stage: str) -> Path | None:
    waves = wave_files(work_root, stage)
    if not waves:
        return None
    latest = waves[-1]
    trials = _parse_plan(latest)
    return None if _wave_finished(work_root, trials) else latest


def _screen_gate(work_root: Path) -> dict | None:
    path = work_root / "route-gate-screen.json"
    return read_json(path) if path.is_file() else None


def peer_device(device: str) -> str:
    """Return the other study device."""
    if device == "a100":
        return "4090"
    if device == "4090":
        return "a100"
    raise ValueError(f"Unknown device: {device}")


def peer_screen_gate_path(work_root: Path, device: str) -> Path:
    """Return the exact cross-device screen-gate location.

    Each host writes ``$WORK/route-gate-screen.json`` locally.  Before confirm,
    copy the peer host's gate to ``$WORK/route-gate-screen-<peer-device>.json``.
    """
    return work_root / f"route-gate-screen-{peer_device(device)}.json"


def _screen_gate_failures(
    gate: dict | None,
    *,
    batch: str,
    stage: str,
    device: str,
    source_commit: str,
    lock_sha256: str | None,
    label: str,
) -> list[str]:
    """Validate a screen gate envelope and its complete passing cell matrix."""
    if not isinstance(gate, dict):
        return [f"{label}_missing"]
    failures = []
    if gate.get("batch") != batch:
        failures.append(f"{label}_batch")
    if gate.get("stage") != stage:
        failures.append(f"{label}_stage")
    if gate.get("device") != device:
        failures.append(f"{label}_device")
    if gate.get("source_commit") != source_commit:
        failures.append(f"{label}_source")
    environment = gate.get("environment_lock")
    if lock_sha256 is None:
        environment_matches = isinstance(environment, dict) and nonempty_string(environment.get("sha256"))
    else:
        environment_matches = isinstance(environment, dict) and environment.get("sha256") == lock_sha256
    if not environment_matches:
        failures.append(f"{label}_environment")
    if gate.get("passed") is not True:
        failures.append(f"{label}_failed")
    cells = gate.get("cells")
    expected = set(DEVICE_CELLS[device]["screen"]) if device in DEVICE_CELLS else set()
    seen = set()
    if not isinstance(cells, list) or not cells:
        failures.append(f"{label}_cells")
    else:
        for cell in cells:
            if not isinstance(cell, dict):
                failures.append(f"{label}_cells")
                continue
            scene = cell.get("scene")
            seed = cell.get("seed")
            if not nonempty_string(scene) or type(seed) is not int:
                failures.append(f"{label}_cells")
                continue
            if (scene, seed) in seen:
                failures.append(f"{label}_cells")
            seen.add((scene, seed))
            if cell.get("passed") is not True or cell.get("failures"):
                failures.append(f"{label}_cells")
        if expected and seen != expected:
            failures.append(f"{label}_cells")
    return failures


def _recovery_evidence(gate: dict | None) -> list[dict]:
    """Return passing cells that evidence a real FAST algorithm failure."""
    evidence = []
    cells = gate.get("cells") if isinstance(gate, dict) else None
    if not isinstance(cells, list):
        return evidence
    for cell in cells:
        if not isinstance(cell, dict) or cell.get("passed") is not True or cell.get("failures"):
            continue
        failure = cell.get("fast_failure")
        if not isinstance(failure, dict) or failure.get("route") != ROUTE_VGGT:
            continue
        level = failure.get("level")
        scene = cell.get("scene")
        seed = cell.get("seed")
        if level not in (100, 7_000) or not nonempty_string(scene) or type(seed) is not int:
            continue
        evidence.append(
            {
                "device": gate.get("device"),
                "scene": scene,
                "seed": seed,
                "level": level,
                "reason": failure.get("reason"),
            }
        )
    return evidence


def _combined_recovery_evidence(local: dict | None, peer: dict | None) -> list[dict]:
    """Combine local and peer recovery evidence without merging trial results."""
    return _recovery_evidence(local) + _recovery_evidence(peer)


def _write_new(path: Path, value: object) -> None:
    if path.exists():
        if path.read_text(encoding="utf-8") != json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n":
            raise ValueError(f"Refusing to overwrite an existing wave or specification: {path}")
        return
    atomic_json(path, value)


def _trial_entry(path: Path, spec: dict) -> dict:
    return {
        "name": spec["candidate_id"],
        "profile": spec["profile"],
        "repeat": 1,
        "spec": str(path),
        "expected_write_bytes": EXPECTED_WRITE_BYTES,
        "wall_estimate_seconds": WALL_SECONDS[spec["steps"]],
    }


def _plan_trial_specs(
    fixtures: dict,
    work_root: Path,
    stage: str,
    selections: list[tuple[str, int, str, int]],
    contexts: dict,
    lock: dict,
) -> tuple[list[tuple[Path, dict]], list[dict]]:
    specs = []
    entries = []
    for scene, seed, route, steps in selections:
        context = scene_context(fixtures, scene, contexts)
        spec = build_spec(fixtures, work_root, stage, scene, seed, route, steps, context, lock)
        path = spec_path(work_root, stage, spec["candidate_id"])
        specs.append((path, spec))
        entries.append(_trial_entry(path, spec))
    for path, spec in specs:
        _write_new(path, spec)
    return specs, entries


def _candidate_7k_qualified(record: dict, device: str) -> bool:
    if record["status"] != "pass":
        return False
    if device != "a100":
        return True
    score = record.get("official", {}).get("point_fscore")
    return finite_number(score) and float(score) >= 0.005


def plan(fixtures: dict, work_root: Path, stage: str) -> dict:
    """Emit the next eligible wave, or return the open wave unchanged."""
    batch = batch_name(work_root, fixtures)
    lock = environment_lock(work_root)
    _check_waves_environment(work_root, stage, lock)
    if stage == "confirm":
        try:
            screen = _screen_gate(work_root)
        except (OSError, ValueError) as error:
            raise ValueError("Confirm planning requires a readable route-gate-screen.json") from error
        if screen is None:
            raise FileNotFoundError("Confirm planning requires route-gate-screen.json")
        local_failures = _screen_gate_failures(
            screen,
            batch=batch,
            stage="screen",
            device=fixtures["device"],
            source_commit=fixtures["source_commit"],
            lock_sha256=lock["sha256"],
            label="screen_gate",
        )
        if local_failures:
            raise ValueError("Confirm planning requires the local passing screen gate: " + ", ".join(local_failures))
        peer_path = peer_screen_gate_path(work_root, fixtures["device"])
        if not peer_path.is_file():
            raise FileNotFoundError(f"Confirm planning requires the peer screen gate at {peer_path}")
        try:
            peer_screen = read_json(peer_path)
        except (OSError, ValueError) as error:
            raise ValueError(f"Confirm planning requires a readable peer screen gate: {peer_path}") from error
        peer_failures = _screen_gate_failures(
            peer_screen,
            batch=batch,
            stage="screen",
            device=peer_device(fixtures["device"]),
            source_commit=fixtures["source_commit"],
            lock_sha256=None,
            label="screen_gate_peer",
        )
        if peer_failures:
            raise ValueError(
                "Confirm planning requires the peer device's passing screen gate: " + ", ".join(peer_failures)
            )
        if not _combined_recovery_evidence(screen, peer_screen):
            raise ValueError(
                "Confirm planning requires at least one combined recovery case across the two screen gates"
            )
    existing = _existing_wave(work_root, stage)
    if existing is not None:
        trials = _parse_plan(existing)
        return {
            "batch": batch,
            "stage": stage,
            "device": fixtures["device"],
            "wave": int(existing.stem.split("-")[1]),
            "plan": str(existing),
            "trials": [trial["name"] for trial in trials],
            "reused": True,
        }
    contexts: dict = {}
    planned = planned_names(work_root, stage)
    snapshots: dict[tuple[str, int, str, int], dict] = {}
    for scene, seed in DEVICE_CELLS[fixtures["device"]][stage]:
        context = scene_context(fixtures, scene, contexts)
        for route in ROUTES:
            for steps in STEPS:
                name = trial_name(scene, context["views"], route, seed, steps)
                spec = build_spec(fixtures, work_root, stage, scene, seed, route, steps, context, lock)
                snapshots[(scene, seed, route, steps)] = inspect_trial(
                    work_root,
                    spec,
                    context,
                    fixtures["device"],
                    stage,
                    lock,
                    name in planned,
                    level=7000 if steps == 7000 else 100,
                    reload_splats=False,
                )
    fresh_100: list[tuple[str, int, str, int]] = []
    reference_100: list[tuple[str, int, str, int]] = []
    main_7k: list[tuple[str, int, str, int]] = []
    late_reference_100: list[tuple[str, int, str, int]] = []
    late_reference_7k: list[tuple[str, int, str, int]] = []
    for scene, seed in DEVICE_CELLS[fixtures["device"]][stage]:
        fast_100 = snapshots[(scene, seed, ROUTE_VGGT, 100)]
        candidate_100 = snapshots[(scene, seed, ROUTE_COLMAP, 100)]
        fast_7k = snapshots[(scene, seed, ROUTE_VGGT, 7_000)]
        candidate_7k = snapshots[(scene, seed, ROUTE_COLMAP, 7_000)]
        balanced_100 = snapshots[(scene, seed, ROUTE_BALANCED, 100)]
        balanced_7k = snapshots[(scene, seed, ROUTE_BALANCED, 7_000)]
        if fast_100["status"] == "not_planned" and candidate_100["status"] == "not_planned":
            fresh_100.extend(
                (
                    (scene, seed, ROUTE_VGGT, 100),
                    (scene, seed, ROUTE_COLMAP, 100),
                )
            )
            continue
        candidate_ready = candidate_100["status"] == "pass"
        if not candidate_ready:
            continue
        if fast_100["status"] == "pass":
            if fast_7k["status"] == "not_planned" and candidate_7k["status"] == "not_planned":
                main_7k.extend(
                    (
                        (scene, seed, ROUTE_VGGT, 7_000),
                        (scene, seed, ROUTE_COLMAP, 7_000),
                    )
                )
            elif fast_7k["status"] == "pass" and candidate_7k["status"] == "not_planned":
                main_7k.append((scene, seed, ROUTE_COLMAP, 7_000))
            elif (
                fast_7k["status"] == "algorithm_failure"
                and _candidate_7k_qualified(candidate_7k, fixtures["device"])
                and balanced_100["status"] == "not_planned"
            ):
                late_reference_100.append((scene, seed, ROUTE_BALANCED, 100))
            elif (
                fast_7k["status"] == "algorithm_failure"
                and _candidate_7k_qualified(candidate_7k, fixtures["device"])
                and balanced_100["status"] == "pass"
                and balanced_7k["status"] == "not_planned"
            ):
                late_reference_7k.append((scene, seed, ROUTE_BALANCED, 7_000))
        elif fast_100["status"] == "algorithm_failure":
            if balanced_100["status"] == "not_planned":
                reference_100.append((scene, seed, ROUTE_BALANCED, 100))
            else:
                if balanced_100["status"] == "pass" and candidate_7k["status"] == "not_planned":
                    main_7k.append((scene, seed, ROUTE_COLMAP, 7_000))
                if balanced_100["status"] == "pass" and balanced_7k["status"] == "not_planned":
                    main_7k.append((scene, seed, ROUTE_BALANCED, 7_000))
    wave_trials = fresh_100 or reference_100 or main_7k or late_reference_100 or late_reference_7k
    if not wave_trials:
        return {
            "batch": batch,
            "stage": stage,
            "device": fixtures["device"],
            "plan": None,
            "trials": [],
            "reason": "no eligible trials",
            "reused": False,
        }
    _specs, entries = _plan_trial_specs(fixtures, work_root, stage, wave_trials, contexts, lock)
    waves = wave_files(work_root, stage)
    number = max((int(path.stem.split("-")[1]) for path in waves), default=0) + 1
    path = work_root / "plans" / stage / f"wave-{number:02d}.json"
    if path.exists():
        raise ValueError(f"Wave path already exists: {path}")
    _write_new(path, entries)
    return {
        "batch": batch,
        "stage": stage,
        "device": fixtures["device"],
        "wave": number,
        "plan": str(path),
        "trials": [entry["name"] for entry in entries],
        "reused": False,
    }


def _tail(path: Path, limit: int = 65_536) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - limit))
            return stream.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _record_text(run: Path, resources: dict, failure: dict, validation: dict) -> list[str]:
    """Collect explicit failure records shared by every evidence view."""
    parts = [str(resources.get("abort_reason") or ""), str(resources.get("trial_failure") or "")]
    parts.extend(str(failure.get(key) or "") for key in ("reason", "detail"))
    parts.append(str(validation.get("reason") or ""))
    degradation = run / "degradation.json"
    if degradation.is_file():
        try:
            parts.append(json.dumps(read_json(degradation)))
        except (OSError, ValueError):
            parts.append(_tail(degradation))
    failure_path = run / "trial_failure.json"
    if failure_path.is_file():
        try:
            parts.append(json.dumps(read_json(failure_path)))
        except (OSError, ValueError):
            parts.append(_tail(failure_path))
    return parts


def _stage_evidence(run: Path) -> list[tuple[str, str, str]]:
    """Return each stage's name, status, and serialized record."""
    evidence = []
    for path in sorted((run / "stages").glob("*.json")):
        try:
            document = read_json(path)
        except (OSError, ValueError):
            evidence.append((path.stem, "", _tail(path)))
            continue
        evidence.append(
            (path.stem, str(document.get("status") or "") if isinstance(document, dict) else "", json.dumps(document))
        )
    return evidence


def _evidence_text(
    run: Path,
    resources: dict,
    failure: dict,
    validation: dict,
    *,
    exclude_successful_stages: bool = False,
) -> str:
    """Return lowercased evidence text, optionally excluding successful stages.

    Successful stage logs can carry initialization warnings that did not fail
    the stage. Excluding them keeps those warnings from being attributed to a
    later terminal failure, while safety markers still scan the full text.
    """
    parts = _record_text(run, resources, failure, validation)
    stages = _stage_evidence(run)
    successful = {name for name, status, _ in stages if status == "success"} if exclude_successful_stages else set()
    for name, _status, serialized in stages:
        if name not in successful:
            parts.append(serialized)
    for path in (run / "logs").glob("*.log"):
        if path.stem.removesuffix("-retry") not in successful:
            parts.append(_tail(path))
    return "\n".join(part for part in parts if part).lower()


def classify_failure(run: Path, resources: dict, failure: dict, validation: dict) -> dict | None:
    """Return a deterministic algorithm failure, or an execution failure marker.

    Safety markers inspect all evidence, while algorithm attribution only uses
    terminal failure records and stages that did not succeed.
    """
    text = _evidence_text(run, resources, failure, validation)
    terminal = _evidence_text(run, resources, failure, validation, exclude_successful_stages=True)
    abort = str(resources.get("abort_reason") or "").lower()
    reason = str(failure.get("reason") or "").lower()
    if any(marker in abort for marker in EXTERNAL_MARKERS):
        return {"kind": "execution", "reason": "external_compute"}
    if any(marker in abort for marker in OOM_MARKERS):
        return {"kind": "execution", "reason": "oom"}
    if any(marker in abort for marker in TIMEOUT_MARKERS):
        return {"kind": "execution", "reason": "timeout"}
    if any(marker in text for marker in OOM_MARKERS):
        return {"kind": "execution", "reason": "oom"}
    if any(marker in text for marker in EXTERNAL_MARKERS):
        return {"kind": "execution", "reason": "external_compute"}
    if any(marker in text for marker in TIMEOUT_MARKERS):
        return {"kind": "execution", "reason": "timeout"}
    if any(marker in text for marker in RESOURCE_MARKERS):
        return {"kind": "execution", "reason": "execution_error"}
    if reason == "frozen_views_missing" or any(marker in terminal for marker in FROZEN_VIEWS_MISSING_MARKERS):
        return {"kind": "algorithm", "reason": "frozen_views_missing"}
    if resources.get("valid") is True and not failure and validation.get("valid") is not False:
        return None
    if "empty_sparse" in terminal or "without sparse 3d points" in terminal:
        return {"kind": "algorithm", "reason": "empty_sparse"}
    if "no reconstruction can be built with ba" in terminal:
        return {"kind": "algorithm", "reason": "ba_failure"}
    if any(marker in terminal for marker in NONFINITE_MARKERS):
        return {"kind": "algorithm", "reason": "training_nonfinite"}
    for marker in ALLOWED_FAILURE_REASONS:
        if marker in terminal:
            return {"kind": "algorithm", "reason": marker.replace(" ", "_")}
    if resources.get("valid") is False:
        return {"kind": "execution", "reason": "unclassified"}
    return None


def _metrics_failures(metrics: dict) -> list[str]:
    failures = []
    for key in ("psnr", "ssim", "lpips", "registration_rate"):
        if not finite_number(metrics.get(key)):
            failures.append(f"metric:{key}")
    if finite_number(metrics.get("registration_rate")) and not 0 <= float(metrics["registration_rate"]) <= 1:
        failures.append("metric:registration_rate_range")
    return failures


def _gpu_failures(resources: dict, metrics: dict, device: str) -> list[str]:
    failures = []
    samples = resources.get("gpu_samples")
    if type(samples) is not int or samples <= 0:
        failures.append("gpu_samples_missing")
    sampled = resources.get("peak_owned_gpu_mib_sampled")
    trainer = metrics.get("peak_vram_mb")
    if not positive_number(sampled):
        failures.append("gpu_peak_sampled_missing")
    if not positive_number(trainer):
        failures.append("gpu_peak_trainer_missing")
    if (
        positive_number(sampled)
        and positive_number(trainer)
        and max(float(sampled), float(trainer)) > GPU_LIMIT_MIB[device]
    ):
        failures.append("gpu_peak_limit")
    return failures


def _timing_failures(metrics: dict, resources: dict) -> list[str]:
    failures = []
    if not positive_number(metrics.get("total_seconds")):
        failures.append("total_seconds_invalid")
    if not positive_number(resources.get("wall_seconds")):
        failures.append("wall_seconds_invalid")
    return failures


def _validation_failures(run: Path, validation: dict, metrics: dict, context: dict, steps: int) -> list[str]:
    failures = []
    expected = context["validation_sources"]
    expected_set = set(expected)
    for field in ("validation_sources", "rendered_validation_sources", "supported_validation_sources"):
        value = validation.get(field)
        if (
            not isinstance(value, list)
            or any(not isinstance(item, str) for item in value)
            or set(value) != expected_set
            or len(value) != len(expected_set)
        ):
            failures.append(f"validation_{field}")
    if set(metrics.get("validation_registered_frames") or []) != expected_set:
        failures.append("validation_registered_frames")
    rate = metrics.get("validation_registration_rate")
    if not finite_number(rate) or abs(float(rate) - 1.0) > 1e-9:
        failures.append("validation_registration_rate")
    if validation.get("final_step") != steps - 1:
        failures.append("validation_final_step")
    if metrics.get("photometric_step") != steps - 1:
        failures.append("photometric_step")
    if metrics.get("photometric_split") != "val":
        failures.append("photometric_split")
    plies = validation.get("ply_points")
    spzes = validation.get("spz_points")
    if type(plies) is not int or plies <= 0:
        failures.append("ply_points")
    if type(spzes) is not int or spzes != plies:
        failures.append("spz_points")
    return failures


def _selection_failures(run: Path, context: dict) -> list[str]:
    failures = []
    manifest_path = run / "input_manifest.json"
    selection_path = run / "photometric_selection.json"
    try:
        manifest = read_json(manifest_path)
        selection = read_json(selection_path)
    except (OSError, ValueError):
        return ["selection_missing"]
    if (manifest.get("counts") or {}).get("selected") != context["views"]:
        failures.append("input_manifest_selected")
    frames = manifest.get("frames")
    if (
        not isinstance(frames, list)
        or sum(bool(frame.get("selected")) for frame in frames if isinstance(frame, dict)) != context["views"]
    ):
        failures.append("input_manifest_frames")
    expected = set(context["validation_sources"])
    if set(selection.get("validation_source_ids") or []) != expected:
        failures.append("selection_validation")
    train = set(selection.get("train_source_ids") or [])
    if not train or train & expected:
        failures.append("selection_train")
    mapping = selection.get("image_to_source_id")
    if not isinstance(mapping, dict) or set(mapping.values()) != set(context["selected_sources"]):
        failures.append("selection_sources")
    try:
        split = read_json(run / "photometric_split.json")
    except (OSError, ValueError):
        failures.append("photometric_split_missing")
    else:
        split_validation = set(split.get("validation_source_ids") or [])
        split_train = set(split.get("train_source_ids") or [])
        if split_validation != expected or not split_train or split_train & expected:
            failures.append("photometric_split")
        if split.get("missing_validation_source_ids"):
            failures.append("photometric_split_missing_views")
        split_mapping = split.get("image_to_source_id")
        split_sources = set(split_mapping.values()) if isinstance(split_mapping, dict) else set()
        if (
            not split_sources
            or not split_sources <= set(context["selected_sources"])
            or split_sources != split_train | split_validation
        ):
            failures.append("photometric_split_sources")
    return failures


def _splat_failures(run: Path, validation: dict, reload: bool) -> list[str]:
    failures = []
    try:
        from rescene.metrics import final_ply_path

        ply = final_ply_path(run)
    except (OSError, ValueError, KeyError):
        return ["ply_missing"]
    spz_path = run / "scene.spz"
    if not ply.is_file() or not spz_path.is_file():
        return ["splat_missing"]
    if not reload:
        return failures
    try:
        import spz

        original = spz.load_splat_from_ply(str(ply))
        exported = spz.load_spz(str(spz_path))
        if original.num_points != validation.get("ply_points") or exported.num_points != original.num_points:
            failures.append("splat_points_mismatch")
    except (OSError, ValueError, ImportError):
        failures.append("splat_reload_failed")
    return failures


def _matrix3_determinant(matrix: object) -> float | None:
    if not isinstance(matrix, list) or len(matrix) != 3:
        return None
    rows = []
    for row in matrix:
        if not isinstance(row, list) or len(row) != 3 or any(not finite_number(value) for value in row):
            return None
        rows.append([float(value) for value in row])
    return (
        rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
        - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
        + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0])
    )


def _invertible_transform(matrix: object) -> bool:
    if (
        not isinstance(matrix, list)
        or len(matrix) != 4
        or any(not isinstance(row, list) or len(row) != 4 for row in matrix)
        or any(not finite_number(value) for row in matrix for value in row)
    ):
        return False
    determinant = _matrix3_determinant([row[:3] for row in matrix])
    return determinant is not None and abs(determinant) > 1e-12


def _evaluation_evidence_failures(run: Path, metrics: dict, official: dict, spec: dict) -> list[str]:
    failures = []
    assets = spec.get("official_assets")
    if not isinstance(assets, dict):
        failures.append("official_assets_missing")
    else:
        if official.get("official_evaluator_sha256") != assets.get("evaluator_sha256"):
            failures.append("official_evaluator_identity")
        digest = official.get("reference_model_digest") or {}
        frozen_digest = assets.get("reference_model_digest") or {}
        if digest.get("combined_sha256") != frozen_digest.get("combined_sha256") or digest.get(
            "files"
        ) != frozen_digest.get("files"):
            failures.append("official_reference_identity")
        if official.get("ground_truth_mlp_sha256") != assets.get("ground_truth_mlp_sha256"):
            failures.append("official_ground_truth_identity")
    evidence = metrics.get("evaluation_evidence")
    artifacts = evidence.get("artifacts") if isinstance(evidence, dict) else None
    try:
        from rescene.metrics import final_ply_path

        ply = final_ply_path(run)
    except (OSError, ValueError, KeyError):
        ply = None
    if ply is None:
        failures.append("evaluation_ply_missing")
    if not isinstance(artifacts, dict):
        failures.append("evaluation_artifact_evidence")
    elif ply is not None:
        if artifacts.get("final_ply_sha256") != sha256_file(ply):
            failures.append("evaluation_ply_digest")
        spz = run / "scene.spz"
        if not spz.is_file() or artifacts.get("scene_spz_sha256") != sha256_file(spz):
            failures.append("evaluation_spz_digest")
    if evidence is not None and not isinstance(evidence, dict):
        failures.append("evaluation_artifact_evidence")
    if ply is not None:
        try:
            from rescene.coordinate_frames import artifact_to_colmap

            artifact_transform, artifact_frame = artifact_to_colmap(run, ply)
            artifact_matrix = artifact_transform.tolist()
        except (OSError, ValueError, KeyError, TypeError) as error:
            failures.append(f"artifact_to_colmap:{type(error).__name__}")
            artifact_frame = None
        else:
            if not _invertible_transform(artifact_matrix):
                failures.append("artifact_to_colmap_transform")
            if metrics.get("evaluation_point_cloud_frame") != artifact_frame:
                failures.append("artifact_frame_mismatch")
    if not _invertible_transform(metrics.get("evaluation_artifact_to_reference")):
        failures.append("evaluation_transform")
    if metrics.get("evaluation_point_cloud_frame") not in {"trainer", "colmap"}:
        failures.append("evaluation_point_cloud_frame")
    cloud = metrics.get("evaluation_point_cloud")
    if not nonempty_string(cloud) or not Path(cloud).is_file():
        failures.append("evaluation_point_cloud")
    for key in ("point_fscore", "point_accuracy", "point_completeness"):
        if (
            not finite_number(metrics.get(key))
            or not finite_number(official.get(key))
            or not math.isclose(
                float(metrics[key]),
                float(official[key]),
                rel_tol=1e-9,
                abs_tol=1e-9,
            )
        ):
            failures.append(f"official_metrics_{key}")
    if metrics.get("point_metric_method") != "eth3d_official":
        failures.append("official_metrics_method")
    if not finite_number(metrics.get("point_threshold")) or float(metrics["point_threshold"]) != 0.02:
        failures.append("official_metrics_threshold")
    if metrics.get("official_evaluator_sha256") != official.get("official_evaluator_sha256"):
        failures.append("official_metrics_evaluator")
    return failures


def _official_failures(run: Path, metrics: dict, spec: dict) -> list[str]:
    failures = []
    if (run / "dense" / "fused.ply").is_file():
        failures.append("dense_artifact")
    path = run / "evaluation" / "official.json"
    try:
        official = read_json(path)
    except (OSError, ValueError):
        return ["official_missing"]
    if official.get("available") is not True:
        failures.append("official_unavailable")
    if official.get("point_metric_method") != "eth3d_official":
        failures.append("official_method")
    if not finite_number(official.get("threshold")) or float(official["threshold"]) != 0.02:
        failures.append("official_threshold")
    for key in ("official_evaluator_sha256", "ground_truth_mlp_sha256"):
        if not nonempty_string(official.get(key)):
            failures.append(f"official_{key}")
    digest = official.get("reference_model_digest")
    if not isinstance(digest, dict) or not nonempty_string(digest.get("combined_sha256")):
        failures.append("official_reference_model")
    posed = official.get("posed")
    if not isinstance(posed, dict):
        failures.append("official_posed")
    else:
        registered = posed.get("evaluation_registered_images")
        if (
            not finite_number(registered)
            or not finite_number(metrics.get("registered_images"))
            or int(registered) != int(metrics["registered_images"])
        ):
            failures.append("official_registered_images")
        for key in ("pose_ate", "pose_rotation_error"):
            if not finite_number(posed.get(key)):
                failures.append(f"official_{key}")
    if not finite_number(official.get("point_fscore")):
        failures.append("official_f1")
    failures.extend(_evaluation_evidence_failures(run, metrics, official, spec))
    return failures


def _environment_failures(run: Path, lock: dict) -> list[str]:
    try:
        environment = read_json(run / "environment.json")
    except (OSError, ValueError):
        return ["environment_missing"]
    identity = {key: environment.get(key) for key in ENVIRONMENT_KEYS}
    return [] if identity == lock["identity"] else ["environment_mismatch"]


def inspect_trial(
    work_root: Path,
    spec: dict,
    context: dict,
    device: str,
    stage: str,
    lock: dict,
    planned: bool,
    *,
    level: int,
    reload_splats: bool,
) -> dict:
    """Read one trial and return its identity, evidence and failure list."""
    name = spec["candidate_id"]
    path = spec_path(work_root, stage, name)
    record = {
        "name": name,
        "spec": str(path),
        "planned": planned,
        "level": level,
        "status": "not_planned",
        "failures": [],
        "failure_kind": None,
        "failure_reason": None,
        "resources": {},
        "validation": {},
        "metrics": {},
        "benchmark": {},
        "environment": {},
        "official": {},
        "config": {},
    }
    run = work_root / "runs" / name
    record["run"] = str(run)
    if not path.is_file():
        record["failures"] = ["spec_missing"] if planned else []
        record["status"] = "missing_spec" if planned else "not_planned"
        return record
    try:
        actual = read_json(path)
    except (OSError, ValueError):
        record["status"] = "invalid"
        record["failures"] = ["spec_corrupt"]
        return record
    if actual != spec:
        record["status"] = "invalid"
        record["failures"] = ["spec_content_mismatch"]
        return record
    spec_hash = sha256_file(path)
    record["spec_sha256"] = spec_hash
    resource_path = work_root / "resources" / f"{name}.json"
    if not resource_path.is_file():
        record["status"] = "unexecuted" if planned else "not_planned"
        record["failures"] = ["resources_missing"] if planned else []
        return record
    try:
        resources = read_json(resource_path)
    except (OSError, ValueError):
        record["status"] = "invalid"
        record["failures"] = ["resources_corrupt"]
        return record
    record["resources"] = resources
    if resources.get("spec_sha256") != spec_hash:
        record["status"] = "invalid"
        record["failures"] = ["spec_hash_mismatch"]
        return record
    try:
        benchmark = read_json(run / "benchmark.json")
    except (OSError, ValueError):
        benchmark = {}
    record["benchmark"] = benchmark
    try:
        config = read_json(run / "config.json")
    except (OSError, ValueError):
        config = {}
    record["config"] = config
    try:
        validation = read_json(run / "trial_validation.json")
    except (OSError, ValueError):
        validation = {}
    record["validation"] = validation
    try:
        metrics = read_json(run / "metrics.json")
    except (OSError, ValueError):
        metrics = {}
    record["metrics"] = metrics
    try:
        official = read_json(run / "evaluation" / "official.json")
    except (OSError, ValueError):
        official = {}
    record["official"] = official
    failures = []
    if resources.get("valid") is not True:
        failures.append("resources_invalid")
    if resources.get("abort_reason"):
        failures.append(f"abort:{resources['abort_reason']}")
    if resources.get("trial_failure"):
        failures.append(f"trial_failure:{resources['trial_failure']}")
    if resources.get("foreign_compute"):
        failures.append("external_compute")
    if validation.get("valid") is not True:
        failures.append("trial_validation_invalid")
    if metrics.get("degraded") is not None:
        failures.append("degraded")
    degradation_path = run / "degradation.json"
    if degradation_path.is_file():
        try:
            if read_json(degradation_path) is not None:
                failures.append("degradation")
        except (OSError, ValueError):
            failures.append("degradation_corrupt")
    failures.extend(_metrics_failures(metrics))
    failures.extend(_gpu_failures(resources, metrics, device))
    failures.extend(_timing_failures(metrics, resources))
    failures.extend(_validation_failures(run, validation, metrics, context, level))
    failures.extend(_selection_failures(run, context))
    failures.extend(_splat_failures(run, validation, reload_splats))
    if level == 7_000:
        if not finite_number(metrics.get("registration_rate")) or float(metrics["registration_rate"]) < 0.95:
            failures.append("registration_rate")
        if device == "a100":
            failures.extend(_official_failures(run, metrics, spec))
    expected_config = _trial_config(spec)
    if spec.get("frame_limit") is not None:
        expected_config = replace(
            expected_config,
            max_frames=min(expected_config.max_frames, int(spec["frame_limit"])),
        )
    if config != expected_config.to_dict():
        failures.append("run_config_mismatch")
    expected_identity = _hash_text(_identity_payload(spec, context))
    if benchmark.get("config_hash") != expected_identity:
        failures.append("config_hash_mismatch")
    if metrics.get("config_hash") != expected_identity:
        failures.append("metrics_config_hash_mismatch")
    if (
        benchmark.get("dataset_id") != spec["dataset"]
        or benchmark.get("scene_id") != spec["scene_id"]
        or benchmark.get("candidate_id") != spec["candidate_id"]
        or benchmark.get("group") != spec["group"]
        or benchmark.get("repeat") != 1
    ):
        failures.append("benchmark_identity")
    failures.extend(_environment_failures(run, lock))
    record["failures"] = failures
    try:
        failure_document = read_json(run / "trial_failure.json")
    except (OSError, ValueError):
        failure_document = {"reason": resources.get("trial_failure")}
    kind = classify_failure(run, resources, failure_document, validation)
    if kind:
        record["failure_kind"] = kind["kind"]
        record["failure_reason"] = kind["reason"]
    if not failures:
        record["status"] = "pass"
    elif kind and kind["kind"] == "algorithm":
        record["status"] = "algorithm_failure"
    elif kind and kind["kind"] == "execution":
        record["status"] = kind["reason"]
    else:
        record["status"] = "invalid"
    return record


def _trial_view(record: dict, required: bool) -> dict:
    return {
        "name": record["name"],
        "spec": record["spec"],
        "run": record["run"],
        "spec_sha256": record.get("spec_sha256"),
        "config_hash": record.get("benchmark", {}).get("config_hash"),
        "planned": record["planned"],
        "required": required,
        "status": record["status"],
        "failures": record["failures"],
        "failure_kind": record["failure_kind"],
        "failure_reason": record["failure_reason"],
    }


def _duration_summary(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        "samples": len(ordered),
        "p50_seconds": round(float(statistics.median(ordered)), 6),
        "min_seconds": round(ordered[0], 6),
        "max_seconds": round(ordered[-1], 6),
        "range_seconds": [round(ordered[0], 6), round(ordered[-1], 6)],
    }


def stage_timing_report(cells: list[dict]) -> dict:
    """Report observed per-stage P50/min/max across gated trials."""
    samples: dict[str, list[float]] = {}
    for cell in cells:
        for trial in cell["trials"].values():
            run = Path(str(trial.get("run") or ""))
            for path in sorted((run / "stages").glob("*.json")):
                try:
                    state = read_json(path)
                except (OSError, ValueError):
                    continue
                duration = state.get("duration_seconds")
                if state.get("status") not in {"success", "failed"}:
                    continue
                if finite_number(duration) and float(duration) >= 0:
                    samples.setdefault(path.stem, []).append(float(duration))
    return {stage: _duration_summary(values) for stage, values in sorted(samples.items())}


def _threshold_failures(candidate: dict, reference: dict) -> dict:
    candidate_metrics = candidate["metrics"]
    reference_metrics = reference["metrics"]
    failures = []
    for key, sign, limit in (("psnr", -1, 0.20), ("ssim", -1, 0.01), ("lpips", 1, 0.01)):
        current = candidate_metrics.get(key)
        base = reference_metrics.get(key)
        if not finite_number(current) or not finite_number(base):
            failures.append(f"{key}_missing")
        elif sign * (float(current) - float(base)) > limit + 1e-10:
            failures.append(key)
    current_rate = candidate_metrics.get("registration_rate")
    base_rate = reference_metrics.get("registration_rate")
    if not finite_number(current_rate) or not finite_number(base_rate):
        failures.append("registration_missing")
    elif float(current_rate) < float(base_rate) - 0.02 - 1e-10:
        failures.append("registration")
    current_total = candidate_metrics.get("total_seconds")
    base_total = reference_metrics.get("total_seconds")
    if not positive_number(current_total) or not positive_number(base_total):
        failures.append("total_seconds_missing")
    elif float(current_total) > 1.15 * float(base_total) + 1e-10:
        failures.append("total_seconds")
    current_wall = candidate["resources"].get("wall_seconds")
    base_wall = reference["resources"].get("wall_seconds")
    if not positive_number(current_wall) or not positive_number(base_wall):
        failures.append("wall_seconds_missing")
    elif float(current_wall) > 1.15 * float(base_wall) + 1e-10:
        failures.append("wall_seconds")
    return {
        "failures": failures,
        "psnr_delta": (
            round(float(candidate_metrics["psnr"]) - float(reference_metrics["psnr"]), 6)
            if finite_number(candidate_metrics.get("psnr")) and finite_number(reference_metrics.get("psnr"))
            else None
        ),
        "total_seconds_ratio": (
            round(float(current_total) / float(base_total), 6)
            if positive_number(current_total) and positive_number(base_total)
            else None
        ),
        "wall_seconds_ratio": (
            round(float(current_wall) / float(base_wall), 6)
            if positive_number(current_wall) and positive_number(base_wall)
            else None
        ),
    }


def _official_comparison(candidate: dict, reference: dict, scene_diagonal: float) -> dict:
    candidate_official = candidate["official"]
    reference_official = reference["official"]
    failures = []
    for key in ("official_evaluator_sha256", "ground_truth_mlp_sha256"):
        if candidate_official.get(key) != reference_official.get(key):
            failures.append(f"official_identity:{key}")
    candidate_digest = (candidate_official.get("reference_model_digest") or {}).get("combined_sha256")
    reference_digest = (reference_official.get("reference_model_digest") or {}).get("combined_sha256")
    if candidate_digest != reference_digest:
        failures.append("official_identity:reference_model")
    candidate_f1 = candidate_official.get("point_fscore")
    reference_f1 = reference_official.get("point_fscore")
    if not finite_number(candidate_f1) or not finite_number(reference_f1):
        failures.append("official_f1_missing")
    elif float(candidate_f1) < max(0.005, float(reference_f1) - 0.005) - 1e-10:
        failures.append("official_f1")
    candidate_posed = candidate_official.get("posed") or {}
    reference_posed = reference_official.get("posed") or {}
    candidate_rotation = candidate_posed.get("pose_rotation_error")
    reference_rotation = reference_posed.get("pose_rotation_error")
    if not finite_number(candidate_rotation) or not finite_number(reference_rotation):
        failures.append("pose_rotation_missing")
    elif float(candidate_rotation) > min(10.0, float(reference_rotation) + 2.0) + 1e-10:
        failures.append("pose_rotation")
    candidate_ate = candidate_posed.get("pose_ate")
    reference_ate = reference_posed.get("pose_ate")
    if not finite_number(candidate_ate) or not finite_number(reference_ate):
        failures.append("pose_ate_missing")
    elif not math.isfinite(scene_diagonal) or scene_diagonal <= 0:
        failures.append("reference_diagonal")
    else:
        candidate_ratio = float(candidate_ate) / scene_diagonal
        reference_ratio = float(reference_ate) / scene_diagonal
        if candidate_ratio > min(0.10, reference_ratio + 0.01) + 1e-10:
            failures.append("pose_ate")
    return {
        "failures": failures,
        "candidate_f1": float(candidate_f1) if finite_number(candidate_f1) else None,
        "reference_f1": float(reference_f1) if finite_number(reference_f1) else None,
        "candidate_rotation_error": (float(candidate_rotation) if finite_number(candidate_rotation) else None),
        "reference_rotation_error": float(reference_rotation) if finite_number(reference_rotation) else None,
        "reference_diagonal": scene_diagonal,
    }


def _gate_cell(fixtures: dict, scene: str, seed: int, context: dict, records: dict) -> dict:
    fast_100 = records[(ROUTE_VGGT, 100)]
    candidate_100 = records[(ROUTE_COLMAP, 100)]
    fast_7k = records[(ROUTE_VGGT, 7_000)]
    candidate_7k = records[(ROUTE_COLMAP, 7_000)]
    balanced_100 = records[(ROUTE_BALANCED, 100)]
    balanced_7k = records[(ROUTE_BALANCED, 7_000)]
    failures: list[str] = []
    required = dict.fromkeys(records, False)
    required[(ROUTE_VGGT, 100)] = True
    required[(ROUTE_COLMAP, 100)] = True
    if candidate_100["status"] != "pass":
        failures.append(f"candidate_100:{candidate_100['status']}")
    elif fast_100["status"] not in {"pass", "algorithm_failure"}:
        failures.append(f"fast_100:{fast_100['status']}")
    reference_route = None
    if candidate_100["status"] == "pass":
        if fast_100["status"] == "pass":
            required[(ROUTE_VGGT, 7_000)] = True
            if fast_7k["status"] == "pass":
                reference_route = ROUTE_VGGT
                required[(ROUTE_COLMAP, 7_000)] = True
            elif fast_7k["failure_kind"] == "algorithm":
                required[(ROUTE_BALANCED, 100)] = True
                if balanced_100["status"] == "pass":
                    required[(ROUTE_BALANCED, 7_000)] = True
                    required[(ROUTE_COLMAP, 7_000)] = True
                    reference_route = ROUTE_BALANCED
                else:
                    failures.append(f"reference_100:{balanced_100['status']}")
            else:
                failures.append(f"fast_7000:{fast_7k['status']}")
        elif fast_100["failure_kind"] == "algorithm":
            required[(ROUTE_BALANCED, 100)] = True
            if balanced_100["status"] == "pass":
                required[(ROUTE_BALANCED, 7_000)] = True
                required[(ROUTE_COLMAP, 7_000)] = True
                reference_route = ROUTE_BALANCED
            else:
                failures.append(f"reference_100:{balanced_100['status']}")
    reference = None
    candidate = candidate_7k if required[(ROUTE_COLMAP, 7_000)] else None
    if reference_route == ROUTE_VGGT:
        reference = fast_7k
    elif reference_route == ROUTE_BALANCED:
        reference = balanced_7k
    if reference_route is None:
        failures.append("reference_unavailable")
    elif reference["status"] != "pass":
        failures.append(f"reference_7000:{reference['status']}")
    if candidate is not None and candidate["status"] != "pass":
        failures.append(f"candidate_7000:{candidate['status']}")
    comparison = None
    if (
        reference is not None
        and reference["status"] == "pass"
        and candidate is not None
        and candidate["status"] == "pass"
    ):
        comparison = _threshold_failures(candidate, reference)
        failures.extend(comparison["failures"])
        if fixtures["device"] == "a100":
            assets = context.get("assets") or {}
            official = _official_comparison(candidate, reference, float(assets.get("diagonal", 0.0)))
            comparison["official"] = official
            failures.extend(official["failures"])
    for (route, steps), is_required in required.items():
        if is_required and not records[(route, steps)]["planned"]:
            failures.append(f"unplanned:{route}-{steps}")
    fast_failure = None
    for level, record in ((100, fast_100), (7_000, fast_7k)):
        if record["status"] == "algorithm_failure" or record["failure_kind"] == "algorithm":
            fast_failure = {"level": level, "reason": record["failure_reason"], "route": ROUTE_VGGT}
            break
    passed = not failures
    return {
        "scene": scene,
        "seed": seed,
        "views": context["views"],
        "validation_count": len(context["validation_sources"]),
        "expected_validation_sources": list(context["validation_sources"]),
        "trials": {
            f"{route}-{steps}": _trial_view(records[(route, steps)], required[(route, steps)])
            for route in ROUTES
            for steps in STEPS
        },
        "reference_route": reference_route,
        "fast_failure": fast_failure,
        "evaluation_controls": (context.get("assets") or {}).get("controls"),
        "comparison": comparison,
        "failures": failures,
        "passed": passed,
    }


def _planned_entry_failures(work_root: Path, stage: str, canonical: dict[str, dict]) -> list[str]:
    failures = []
    seen: set[str] = set()
    for path in wave_files(work_root, stage):
        try:
            entries = _parse_plan(path)
        except (OSError, ValueError) as error:
            failures.append(f"plan_corrupt:{path.name}:{error}")
            continue
        for entry in entries:
            name = str(entry.get("name"))
            if name in seen:
                failures.append(f"duplicate_trial:{name}")
            seen.add(name)
            if name not in canonical:
                failures.append(f"unexpected_trial:{name}")
                continue
            expected = canonical[name]
            if Path(str(entry.get("spec"))).resolve() != expected["path"].resolve():
                failures.append(f"spec_path_mismatch:{name}")
            if entry.get("profile") != expected["profile"]:
                failures.append(f"profile_mismatch:{name}")
            if entry.get("repeat") != 1:
                failures.append(f"repeat_mismatch:{name}")
            if entry.get("expected_write_bytes") != EXPECTED_WRITE_BYTES:
                failures.append(f"write_budget_mismatch:{name}")
            if entry.get("wall_estimate_seconds") != expected["wall_seconds"]:
                failures.append(f"wall_budget_mismatch:{name}")
    return failures


def _planned_environment_failures(work_root: Path, stage: str, lock: dict) -> list[str]:
    failures = []
    for path in wave_files(work_root, stage):
        try:
            entries = _parse_plan(path)
        except (OSError, ValueError) as error:
            failures.append(f"plan_corrupt:{path.name}:{error}")
            continue
        for entry in entries:
            spec_path = Path(str(entry.get("spec")))
            try:
                spec = read_json(spec_path)
            except (OSError, ValueError):
                failures.append(f"spec_missing:{entry.get('name')}")
                continue
            if spec.get("environment_lock_sha256") != lock["sha256"]:
                failures.append(f"environment_lock_changed:{entry.get('name')}")
    return failures


def gate(fixtures: dict, work_root: Path, stage: str) -> dict:
    """Gate every required cell and atomically write route-gate-<stage>.json."""
    batch = batch_name(work_root, fixtures)
    lock = environment_lock(work_root)
    contexts: dict = {}
    canonical: dict[str, dict] = {}
    for scene, seed in DEVICE_CELLS[fixtures["device"]][stage]:
        context = scene_context(fixtures, scene, contexts)
        for route in ROUTES:
            for steps in STEPS:
                name = trial_name(scene, context["views"], route, seed, steps)
                canonical[name] = {
                    "path": spec_path(work_root, stage, name),
                    "profile": ROUTE_PROFILE[route],
                    "wall_seconds": WALL_SECONDS[steps],
                }
    top_failures = _planned_entry_failures(work_root, stage, canonical)
    top_failures.extend(_planned_environment_failures(work_root, stage, lock))
    if stage == "confirm":
        screen = None
        try:
            screen = _screen_gate(work_root)
        except (OSError, ValueError):
            top_failures.append("screen_gate_corrupt")
        if screen is None:
            top_failures.append("screen_gate_missing")
        else:
            top_failures.extend(
                _screen_gate_failures(
                    screen,
                    batch=batch,
                    stage="screen",
                    device=fixtures["device"],
                    source_commit=fixtures["source_commit"],
                    lock_sha256=lock["sha256"],
                    label="screen_gate",
                )
            )
        peer_path = peer_screen_gate_path(work_root, fixtures["device"])
        peer_screen = None
        if not peer_path.is_file():
            top_failures.append("screen_gate_peer_missing")
        else:
            try:
                peer_screen = read_json(peer_path)
            except (OSError, ValueError):
                top_failures.append("screen_gate_peer_corrupt")
            else:
                top_failures.extend(
                    _screen_gate_failures(
                        peer_screen,
                        batch=batch,
                        stage="screen",
                        device=peer_device(fixtures["device"]),
                        source_commit=fixtures["source_commit"],
                        lock_sha256=None,
                        label="screen_gate_peer",
                    )
                )
        if not _combined_recovery_evidence(screen, peer_screen):
            top_failures.append("screen_recovery_missing")
    planned = planned_names(work_root, stage)
    cells = []
    for scene, seed in DEVICE_CELLS[fixtures["device"]][stage]:
        context = scene_context(fixtures, scene, contexts)
        records = {}
        for route in ROUTES:
            for steps in STEPS:
                name = trial_name(scene, context["views"], route, seed, steps)
                spec = build_spec(fixtures, work_root, stage, scene, seed, route, steps, context, lock)
                records[(route, steps)] = inspect_trial(
                    work_root,
                    spec,
                    context,
                    fixtures["device"],
                    stage,
                    lock,
                    name in planned,
                    level=7000 if steps == 7000 else 100,
                    reload_splats=True,
                )
        cells.append(_gate_cell(fixtures, scene, seed, context, records))
    recovery = [
        {"scene": cell["scene"], "seed": cell["seed"], "reference_route": cell["reference_route"]}
        for cell in cells
        if cell["passed"] and cell["fast_failure"] is not None
    ]
    failures = list(top_failures)
    for cell in cells:
        failures.extend(f"{cell['scene']}-s{cell['seed']}:{reason}" for reason in cell["failures"])
        for name, trial in cell["trials"].items():
            if trial["status"] == "algorithm_failure":
                continue
            failures.extend(f"{cell['scene']}-s{cell['seed']}:{name}:{reason}" for reason in trial["failures"])
    output = {
        "schema_version": 1,
        "batch": batch,
        "stage": stage,
        "device": fixtures["device"],
        "source_commit": fixtures["source_commit"],
        "peer_screen_gate": (str(peer_screen_gate_path(work_root, fixtures["device"])) if stage == "confirm" else None),
        "environment_lock": {
            "path": str(lock["path"]),
            "sha256": lock["sha256"],
            "source_tree_sha256": lock["payload"].get("source_tree_sha256"),
            "identity": lock["identity"],
        },
        "stage_timings": stage_timing_report(cells),
        "cells": cells,
        "recovery_cells": recovery,
        "recovery_observed": bool(recovery),
        "production_expansion_requires_combined_recovery": True,
        "failures": failures,
        "passed": not failures,
    }
    atomic_json(work_root / f"route-gate-{stage}.json", output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--stage", choices=("screen", "confirm"), required=True)
    parser.add_argument("--action", choices=("plan", "gate"), required=True)
    args = parser.parse_args()
    work_root = args.work_root.resolve()
    fixtures = load_fixtures(args.fixtures, work_root)
    if args.action == "plan":
        result = plan(fixtures, work_root, args.stage)
        print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
        return 0 if result.get("plan") else 2
    try:
        result = gate(fixtures, work_root, args.stage)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        result = {
            "schema_version": 1,
            "batch": work_root.name,
            "stage": args.stage,
            "device": fixtures.get("device"),
            "source_commit": fixtures.get("source_commit"),
            "cells": [],
            "recovery_cells": [],
            "recovery_observed": False,
            "production_expansion_requires_combined_recovery": True,
            "failures": [f"gate_error:{type(error).__name__}:{error}"],
            "passed": False,
        }
        atomic_json(work_root / f"route-gate-{args.stage}.json", result)
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
