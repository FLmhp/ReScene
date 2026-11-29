import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from rescene.evaluation import (
    _parse_official_scores,
    _read_ply_xyz,
    _read_reference_cloud,
    _write_ply_xyz,
    evaluate_run,
    point_errors,
    pose_errors,
    similarity_alignment,
)
from scripts import evaluate_large_study as study


def test_similarity_alignment_recovers_transform() -> None:
    source = np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    rotation = np.asarray([[0.0, -1, 0], [1, 0, 0], [0, 0, 1]])
    target = 2.5 * (source @ rotation.T) + np.asarray([3.0, -2, 7])

    scale, actual_rotation, translation = similarity_alignment(source, target)

    assert np.isclose(scale, 2.5)
    assert np.allclose(actual_rotation, rotation)
    assert np.allclose(translation, [3, -2, 7])


def test_similarity_alignment_accepts_a_planar_layout() -> None:
    source = np.asarray([[0.0, 0, 5], [1, 0, 5], [0, 1, 5], [1, 1, 5]])
    rotation = np.asarray([[0.0, 0, 1], [0, 1, 0], [-1, 0, 0]])
    target = 0.5 * (source @ rotation.T) + np.asarray([1.0, 2, 3])

    scale, actual_rotation, translation = similarity_alignment(source, target)

    assert np.isclose(scale, 0.5)
    assert np.allclose(actual_rotation, rotation)
    assert np.allclose(translation, [1, 2, 3])


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        (
            np.asarray([[0.0, 0, 0], [0, 0, 0], [0, 0, 0]]),
            np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]),
            "Predicted camera positions are degenerate",
        ),
        (
            np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]),
            np.asarray([[2.0, 2, 2], [2, 2, 2], [2, 2, 2]]),
            "Reference camera positions are degenerate",
        ),
        (
            np.asarray([[0.0, 0, 0], [1, 0, 0], [2, 0, 0]]),
            np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]),
            "Predicted camera positions do not span two independent directions",
        ),
        (
            np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]),
            np.asarray([[0.0, 0, 0], [0, 1, 0], [0, 2, 0]]),
            "Reference camera positions do not span two independent directions",
        ),
        (
            np.asarray([[0.0, 0, 0], [1, 0, 0], [0, np.nan, 0]]),
            np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]),
            "Predicted camera positions must be finite",
        ),
    ],
)
def test_similarity_alignment_rejects_degenerate_layouts(source: np.ndarray, target: np.ndarray, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        similarity_alignment(source, target)


def test_degenerate_reference_layout_keeps_existing_metrics(tmp_path: Path) -> None:
    run_dir = _run_dir_with_cloud(tmp_path)
    (run_dir / "metrics.json").write_text('{"pose_ate": 0.5}', encoding="utf-8")
    mapping = {f"{index}.jpg": f"{index}.jpg" for index in range(3)}
    (run_dir / "photometric_split.json").write_text(json.dumps({"image_to_source_id": mapping}), encoding="utf-8")

    predicted_centers = [[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]

    def image(name: str, center: list[float]) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            projection_center=lambda: np.asarray(center, dtype=np.float64),
            cam_from_world=lambda: SimpleNamespace(rotation=SimpleNamespace(matrix=lambda: np.eye(3))),
        )

    def reconstruction(path: Path) -> SimpleNamespace:
        centers = predicted_centers if path == run_dir / "sparse" else [[5.0, 5, 5]] * 3
        return SimpleNamespace(images={index: image(name, centers[index]) for index, name in enumerate(mapping)})

    import rescene.evaluation as evaluation

    original = sys.modules.get("pycolmap")
    sys.modules["pycolmap"] = SimpleNamespace(Reconstruction=reconstruction)
    try:
        with pytest.raises(ValueError, match="Reference camera positions are degenerate"):
            evaluation.evaluate_run(run_dir, tmp_path / "reference", run_dir / "dense" / "fused.ply", 0.02)
    finally:
        if original is None:
            del sys.modules["pycolmap"]
        else:
            sys.modules["pycolmap"] = original

    assert json.loads((run_dir / "metrics.json").read_text(encoding="utf-8")) == {"pose_ate": 0.5}


def test_pose_errors_are_zero_after_similarity_alignment() -> None:
    source = np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    alignment = np.asarray([[0.0, -1, 0], [1, 0, 0], [0, 0, 1]])
    target = 2 * (source @ alignment.T) + 3
    predicted_rotations = np.repeat(np.eye(3)[None, ...], len(source), axis=0)
    target_rotations = predicted_rotations @ alignment.T

    ate, rotation_error, _ = pose_errors(source, target, predicted_rotations, target_rotations)

    assert ate < 1e-12
    # SVD round-off differs per BLAS; 1e-5 rad (0.0006 deg) still fails a real misalignment.
    assert rotation_error < 1e-5


def test_pose_errors_recover_a_stationary_rig_from_orientations() -> None:
    """The centre-only fit is ambiguous when a rig capture barely moves."""
    offsets = np.asarray([[0.03, 0, 0], [-0.03, 0, 0], [0, 0.03, 0], [0, -0.03, 0]])
    centers = np.tile(offsets, (20, 1))
    alignment = np.asarray([[0.0, -1, 0], [1, 0, 0], [0, 0, 1]])
    target = 2.0 * (centers @ alignment.T) + np.asarray([1.0, 2, 3])
    target_rotations = np.repeat(np.eye(3)[None, ...], len(centers), axis=0)
    predicted_rotations = target_rotations @ alignment

    ate, rotation_error, (scale, rotation, translation) = pose_errors(
        centers, target, predicted_rotations, target_rotations
    )

    assert np.isclose(scale, 2.0)
    assert np.allclose(rotation, alignment)
    assert np.allclose(translation, [1, 2, 3])
    assert ate < 1e-12
    assert rotation_error < 1e-5


def test_similarity_alignment_rejects_non_orthonormal_rotations() -> None:
    source = np.asarray([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    identity = np.repeat(np.eye(3)[None, ...], len(source), axis=0)
    broken = identity.copy()
    broken[0] = np.diag([2.0, 1.0, 1.0])

    with pytest.raises(ValueError, match="orthonormal"):
        similarity_alignment(source, source, rotations=(broken, identity))


def test_read_ascii_ply_xyz_ignores_other_properties(tmp_path: Path) -> None:
    path = tmp_path / "cloud.ply"
    path.write_text(
        "ply\nformat ascii 1.0\nelement vertex 2\nproperty float x\nproperty float y\n"
        "property float z\nproperty uchar red\nend_header\n1 2 3 255\n4 5 6 0\n",
        encoding="ascii",
    )

    assert np.array_equal(_read_ply_xyz(path), np.asarray([[1, 2, 3], [4, 5, 6]]))


def test_meshlab_reference_applies_cloud_transform(tmp_path: Path) -> None:
    cloud = tmp_path / "scan.ply"
    cloud.write_text(
        "ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\nproperty float y\n"
        "property float z\nend_header\n1 2 3\n",
        encoding="ascii",
    )
    project = tmp_path / "scan.mlp"
    project.write_text(
        '<MeshLabProject><MeshGroup><MLMesh filename="scan.ply"><MLMatrix44>'
        "1 0 0 4 0 1 0 5 0 0 1 6 0 0 0 1"
        "</MLMatrix44></MLMesh></MeshGroup></MeshLabProject>",
        encoding="utf-8",
    )

    assert np.array_equal(_read_reference_cloud(project), np.asarray([[5, 7, 9]]))


def test_point_errors_match_identical_clouds() -> None:
    pytest.importorskip("scipy")
    points = np.asarray([[0.0, 0, 0], [1, 1, 1]])

    assert point_errors(points, points, 0.01) == (0.0, 0.0, 1.0)


def test_binary_ply_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "aligned.ply"
    points = np.asarray([[1.5, 2, 3], [4, 5, 6]], dtype=np.float64)

    _write_ply_xyz(path, points)

    assert np.allclose(_read_ply_xyz(path), points)


def test_parse_official_scores() -> None:
    output = "Tolerances: 0.02\nCompletenesses: 0.75\nAccuracies: 0.5\nF1-scores: 0.6\n"

    assert _parse_official_scores(output) == (0.5, 0.75, 0.6)


def _run_dir_with_cloud(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run"
    (run_dir / "dense").mkdir(parents=True)
    _write_ply_xyz(run_dir / "dense" / "fused.ply", np.asarray([[1.0, 2, 3]]))
    (run_dir / "metrics.json").write_text("{}", encoding="utf-8")
    return run_dir


def test_official_evaluation_requires_reference_model(tmp_path: Path) -> None:
    run_dir = _run_dir_with_cloud(tmp_path)
    with pytest.raises(ValueError, match="reference COLMAP model"):
        evaluate_run(run_dir, None, tmp_path / "scan_alignment.mlp", 0.02, tmp_path / "evaluator")


def test_proxy_evaluation_requires_reference_model(tmp_path: Path) -> None:
    run_dir = _run_dir_with_cloud(tmp_path)
    ground_truth = tmp_path / "scan.ply"
    _write_ply_xyz(ground_truth, np.asarray([[1.0, 2, 3]]))

    with pytest.raises(ValueError, match="reference COLMAP model"):
        evaluate_run(run_dir, None, ground_truth, 0.02)


def test_evaluation_composes_artifact_and_pose_transforms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = _run_dir_with_cloud(tmp_path)
    mapping = {f"{index}.jpg": f"folder/{index}.jpg" for index in range(3)}
    (run_dir / "photometric_split.json").write_text(json.dumps({"image_to_source_id": mapping}), encoding="utf-8")
    transform = np.eye(4)
    transform[:3, 3] = [2, 0, 0]
    (run_dir / "geometry_frames.json").write_text(
        json.dumps(
            {
                "colmap_to_trainer": np.linalg.inv(transform).tolist(),
                "trainer_to_colmap": transform.tolist(),
                "artifacts": {"dense/fused.ply": "trainer"},
            }
        ),
        encoding="utf-8",
    )

    def image(name: str) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            projection_center=lambda: np.zeros(3),
            cam_from_world=lambda: SimpleNamespace(rotation=SimpleNamespace(matrix=lambda: np.eye(3))),
        )

    def reconstruction(path: Path) -> SimpleNamespace:
        names = mapping if path == run_dir / "sparse" else mapping.values()
        return SimpleNamespace(images={index: image(name) for index, name in enumerate(names)})

    monkeypatch.setitem(sys.modules, "pycolmap", SimpleNamespace(Reconstruction=reconstruction))
    monkeypatch.setattr("rescene.evaluation.pose_errors", lambda *args: (0, 0, (2, np.eye(3), np.array([0, 3, 0]))))
    evaluator = tmp_path / "evaluator"
    evaluator.write_text("binary", encoding="utf-8")
    monkeypatch.setattr("rescene.evaluation._official_point_scores", lambda *args: (0.25, 0.5, 0.75))

    metrics = evaluate_run(run_dir, tmp_path / "reference", tmp_path / "scan.mlp", 0.02, evaluator)

    assert metrics["evaluation_point_cloud_frame"] == "trainer"
    assert np.allclose(_read_ply_xyz(run_dir / "evaluation" / "aligned-reconstruction.ply"), [[6, 7, 6]])
    evidence = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))["evaluation_evidence"]
    assert evidence["schema_version"] == 1
    assert evidence["fields"]["point_fscore"] == 0.75
    assert evidence["fields"]["official_evaluator_sha256"]
    assert set(evidence["artifacts"]) == {"scene_spz_sha256", "final_ply_sha256", "dense_ply_sha256"}
    assert evidence["artifacts"]["dense_ply_sha256"]


def test_evaluation_rejects_missing_coordinate_metadata(tmp_path: Path) -> None:
    from rescene.coordinate_frames import artifact_to_colmap

    run_dir = _run_dir_with_cloud(tmp_path)
    with pytest.raises(FileNotFoundError, match="Coordinate frame metadata"):
        artifact_to_colmap(run_dir, run_dir / "dense" / "fused.ply")


def _rotation_matrix(axis: tuple[float, float, float], angle: float) -> np.ndarray:
    vector = np.asarray(axis, dtype=np.float64)
    vector /= np.linalg.norm(vector)
    x, y, z = vector
    cosine, sine = np.cos(angle), np.sin(angle)
    complement = 1 - cosine
    return np.asarray(
        [
            [cosine + x * x * complement, x * y * complement - z * sine, x * z * complement + y * sine],
            [y * x * complement + z * sine, cosine + y * y * complement, y * z * complement - x * sine],
            [z * x * complement - y * sine, z * y * complement + x * sine, cosine + z * z * complement],
        ]
    )


def _reference_poses(names: list[str]) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    centers = np.asarray([[0.0, 0, 0], [2, 0, 0], [0, 3, 0], [1, 1, 1.5]])
    axes = [(1.0, 0, 0), (0, 1.0, 0), (0, 0, 1.0), (1.0, 1.0, 0)]
    angles = (0.2, -0.5, 0.8, 0.3)
    return {name: (centers[index], _rotation_matrix(axes[index], angles[index])) for index, name in enumerate(names)}


def _mapping_fixture(tmp_path: Path) -> SimpleNamespace:
    scene = "delivery_area"
    sources: list[str] = []
    origins: dict[str, dict[str, object]] = {}
    for index in range(4):
        source = f"{index:020d}_cam{index % 2:02d}.png"
        sources.append(source)
        origins[source] = {
            "camera": index % 2,
            "timestamp_ns": index,
            "path": f"images_rig_cam{index % 2:02d}_undistorted/{index:020d}.png",
        }
    frozen_root = tmp_path / "frozen"
    frozen_scene = frozen_root / scene
    frozen_scene.mkdir(parents=True)
    subset = {
        "frame_limit": len(sources),
        "selected_sources": sources,
        "validation": {"sources": [0, 1]},
    }
    (frozen_scene / "frozen.json").write_text(
        json.dumps({"subsets": {str(len(sources)): subset}, "selected_source_origins": origins}),
        encoding="utf-8",
    )
    reference = tmp_path / "reference"
    model = reference / scene / "rig_calibration_undistorted"
    model.mkdir(parents=True)
    (model / "cameras.txt").write_text("", encoding="utf-8")
    lines = ["# Synthetic ETH3D reference model"]
    for image_id, source in enumerate(sources, start=1):
        lines.append(f"{image_id} 1 0 0 0 0 0 0 1 {origins[source]['path']}")
        lines.append("")
    (model / "images.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    run = tmp_path / "run"
    (run / "sparse").mkdir(parents=True)
    image_to_source = {f"{index:08d}.png": source for index, source in enumerate(sources)}
    for name in ("photometric_selection.json", "photometric_split.json"):
        (run / name).write_text(json.dumps({"image_to_source_id": image_to_source}), encoding="utf-8")
    (run / "metrics.json").write_text("{}", encoding="utf-8")
    pose_names = [str(origins[source]["path"]) for source in sources]
    return SimpleNamespace(
        scene=scene,
        sources=sources,
        origins=origins,
        frozen_root=frozen_root,
        reference=reference,
        model=model,
        run=run,
        image_to_source=image_to_source,
        poses=_reference_poses(pose_names),
    )


def _frozen_path(fixture: SimpleNamespace) -> Path:
    return fixture.frozen_root / fixture.scene / "frozen.json"


def _fake_reconstruction(images: dict[str, tuple[np.ndarray, np.ndarray]]) -> SimpleNamespace:
    def image(name: str, center: np.ndarray, rotation: np.ndarray) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            projection_center=lambda center=center: np.asarray(center, dtype=np.float64),
            cam_from_world=lambda rotation=rotation: SimpleNamespace(
                rotation=SimpleNamespace(matrix=lambda rotation=rotation: np.asarray(rotation, dtype=np.float64))
            ),
        )

    return SimpleNamespace(images={index: image(name, *pose) for index, (name, pose) in enumerate(images.items())})


def _install_reconstructions(
    monkeypatch: pytest.MonkeyPatch,
    fixture: SimpleNamespace,
    predicted: dict[str, tuple[np.ndarray, np.ndarray]],
) -> None:
    def reconstruction(path: Path) -> SimpleNamespace:
        if Path(path) == fixture.model:
            return _fake_reconstruction(fixture.poses)
        if Path(path) == fixture.run / "sparse":
            return _fake_reconstruction(predicted)
        raise AssertionError(f"Unexpected reconstruction path: {path}")

    monkeypatch.setitem(sys.modules, "pycolmap", SimpleNamespace(Reconstruction=reconstruction))


def test_source_map_uses_only_the_matching_frozen_subset(tmp_path: Path) -> None:
    fixture = _mapping_fixture(tmp_path)
    frozen = json.loads(_frozen_path(fixture).read_text(encoding="utf-8"))
    frozen["selected_source_origins"]["99999999999999999999_cam09.png"] = {
        "camera": 9,
        "timestamp_ns": 999,
        "path": "images_rig_cam09_undistorted/99999999999999999999.png",
    }
    _frozen_path(fixture).write_text(json.dumps(frozen), encoding="utf-8")

    mapping = study.source_map(
        fixture.frozen_root,
        fixture.scene,
        run_dir=fixture.run,
        reference_model_dir=fixture.model,
    )

    assert mapping == {source: fixture.origins[source]["path"] for source in fixture.sources}
    assert set(mapping.values()) <= set(fixture.poses)


def test_source_map_without_a_run_maps_all_frozen_origins(tmp_path: Path) -> None:
    fixture = _mapping_fixture(tmp_path)

    mapping = study.source_map(fixture.frozen_root, fixture.scene)

    assert mapping == {source: fixture.origins[source]["path"] for source in fixture.sources}


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda frozen, fixture: frozen["selected_source_origins"].pop(fixture.sources[-1]),
            "missing source",
        ),
        (
            lambda frozen, fixture: frozen["selected_source_origins"][fixture.sources[1]].update(
                path=frozen["selected_source_origins"][fixture.sources[0]]["path"]
            ),
            "duplicate reference image",
        ),
        (
            lambda frozen, fixture: frozen["selected_source_origins"][fixture.sources[0]].update(
                path="images_rig_cam00_undistorted/missing.png"
            ),
            "miss reference model images",
        ),
        (
            lambda frozen, fixture: frozen["subsets"][str(len(fixture.sources))].update(frame_limit=99),
            "inconsistent frame limit",
        ),
        (
            lambda frozen, fixture: frozen["selected_source_origins"][fixture.sources[0]].update(path="../outside.png"),
            "escapes the frozen scene",
        ),
    ],
)
def test_source_map_rejects_incomplete_or_non_injective_mappings(
    tmp_path: Path, mutate: Callable[[dict, SimpleNamespace], None], message: str
) -> None:
    fixture = _mapping_fixture(tmp_path)
    frozen = json.loads(_frozen_path(fixture).read_text(encoding="utf-8"))
    mutate(frozen, fixture)
    _frozen_path(fixture).write_text(json.dumps(frozen), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        study.source_map(
            fixture.frozen_root,
            fixture.scene,
            run_dir=fixture.run,
            reference_model_dir=fixture.model,
        )


def test_source_map_rejects_a_run_outside_the_frozen_subsets(tmp_path: Path) -> None:
    fixture = _mapping_fixture(tmp_path)
    split_path = fixture.run / "photometric_selection.json"
    split = json.loads(split_path.read_text(encoding="utf-8"))
    split["image_to_source_id"]["extra.png"] = "extra-source"
    split_path.write_text(json.dumps(split), encoding="utf-8")

    with pytest.raises(ValueError, match="do not match any frozen"):
        study.source_map(
            fixture.frozen_root,
            fixture.scene,
            run_dir=fixture.run,
            reference_model_dir=fixture.model,
        )


def test_source_map_rejects_registered_sources_outside_the_frozen_selection(tmp_path: Path) -> None:
    fixture = _mapping_fixture(tmp_path)
    split_path = fixture.run / "photometric_split.json"
    split = json.loads(split_path.read_text(encoding="utf-8"))
    split["image_to_source_id"]["extra.png"] = "extra-source"
    split_path.write_text(json.dumps(split), encoding="utf-8")

    with pytest.raises(ValueError, match="source mapping is incomplete"):
        study.source_map(
            fixture.frozen_root,
            fixture.scene,
            run_dir=fixture.run,
            reference_model_dir=fixture.model,
        )


def test_evaluate_fails_closed_before_official_scoring(tmp_path: Path) -> None:
    fixture = _mapping_fixture(tmp_path)
    frozen = json.loads(_frozen_path(fixture).read_text(encoding="utf-8"))
    frozen["selected_source_origins"].pop(fixture.sources[-1])
    _frozen_path(fixture).write_text(json.dumps(frozen), encoding="utf-8")
    ground_truth = fixture.reference / fixture.scene / "rig_scan_eval" / "scan_alignment.mlp"
    ground_truth.parent.mkdir(parents=True)
    ground_truth.write_text("<MeshLabProject/>", encoding="utf-8")

    record = study.evaluate(
        fixture.run,
        fixture.reference,
        fixture.frozen_root,
        tmp_path / "evaluator",
        threshold=0.02,
        pose_only=False,
        scene=fixture.scene,
    )

    assert record["available"] is False
    assert "missing source" in str(record["reason"])
    assert "point_fscore" not in record


def test_evaluate_uses_the_validated_frozen_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _mapping_fixture(tmp_path)
    mapping = study.source_map(
        fixture.frozen_root,
        fixture.scene,
        run_dir=fixture.run,
        reference_model_dir=fixture.model,
    )
    ground_truth = fixture.reference / fixture.scene / "rig_scan_eval" / "scan_alignment.mlp"
    ground_truth.parent.mkdir(parents=True)
    ground_truth.write_text("<MeshLabProject/>", encoding="utf-8")
    predicted = {image: fixture.poses[mapping[source]] for image, source in fixture.image_to_source.items()}
    _install_reconstructions(monkeypatch, fixture, predicted)

    record = study.evaluate(
        fixture.run,
        fixture.reference,
        fixture.frozen_root,
        tmp_path / "unused-evaluator",
        threshold=0.02,
        pose_only=True,
        scene=fixture.scene,
    )

    assert record["available"] is True
    assert record["frozen_source_count"] == len(fixture.sources)
    assert record["posed"]["evaluation_registered_images"] == len(fixture.sources)
    assert record["posed"]["pose_ate"] < 1e-9
    assert record["point_metric_method"] == "pose_only"


def test_reference_to_reference_pose_control_uses_frozen_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = _mapping_fixture(tmp_path)
    mapping = study.source_map(
        fixture.frozen_root,
        fixture.scene,
        run_dir=fixture.run,
        reference_model_dir=fixture.model,
    )
    predicted = {image: fixture.poses[mapping[source]] for image, source in fixture.image_to_source.items()}

    _install_reconstructions(monkeypatch, fixture, predicted)

    metrics = evaluate_run(
        fixture.run,
        fixture.model,
        None,
        0.02,
        None,
        source_to_reference=mapping,
    )

    assert metrics["evaluation_registered_images"] == len(fixture.sources)
    assert metrics["pose_ate"] < 1e-9
    assert metrics["pose_rotation_error"] < 1e-5


def test_known_sim3_pose_control_uses_frozen_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _mapping_fixture(tmp_path)
    mapping = study.source_map(
        fixture.frozen_root,
        fixture.scene,
        run_dir=fixture.run,
        reference_model_dir=fixture.model,
    )
    scale = 1.7
    rotation = _rotation_matrix((1.0, 2.0, -1.0), 0.7)
    translation = np.asarray([4.0, -2.0, 7.0])
    predicted = {}
    for image, source in fixture.image_to_source.items():
        center, camera_rotation = fixture.poses[mapping[source]]
        predicted[image] = (scale * (center @ rotation.T) + translation, camera_rotation @ rotation.T)

    _install_reconstructions(monkeypatch, fixture, predicted)

    metrics = evaluate_run(
        fixture.run,
        fixture.model,
        None,
        0.02,
        None,
        source_to_reference=mapping,
    )

    assert not np.allclose(rotation, np.eye(3))
    assert scale != 1.0
    assert metrics["evaluation_registered_images"] == len(fixture.sources)
    assert metrics["pose_ate"] < 1e-9
    assert metrics["pose_rotation_error"] < 1e-5
