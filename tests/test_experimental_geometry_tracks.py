"""Real-pycolmap checks that exported point maps keep their single-image observations."""

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from scripts.export_experimental_geometry import export_geometry

pycolmap = pytest.importorskip("pycolmap")


def _rotation(axis: str, angle: float) -> np.ndarray:
    cosine, sine = np.cos(angle), np.sin(angle)
    if axis == "x":
        return np.array([[1, 0, 0], [0, cosine, -sine], [0, sine, cosine]])
    if axis == "y":
        return np.array([[cosine, 0, sine], [0, 1, 0], [-sine, 0, cosine]])
    return np.array([[cosine, -sine, 0], [sine, cosine, 0], [0, 0, 1]])


def _track_pairs(point3D: object) -> list[tuple[int, int]]:
    track = point3D.track
    elements = getattr(track, "elements", track)
    if callable(elements):
        elements = elements()
    if hasattr(elements, "items"):
        elements = elements.items()
    pairs = []
    for element in elements:
        if hasattr(element, "image_id"):
            pairs.append((int(element.image_id), int(element.point2D_idx)))
        else:
            image_id, point2D_idx = element
            pairs.append((int(image_id), int(point2D_idx)))
    return pairs


def _write_scene(root: Path, names: list[str], sizes: list[tuple[int, int]]) -> None:
    images = root / "images"
    images.mkdir(parents=True)
    for name, size in zip(names, sizes, strict=True):
        Image.new("RGB", size).save(images / name)


def _project_assigned_points(
    poses: np.ndarray,
    intrinsics: np.ndarray,
    image_indices: np.ndarray,
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    points = []
    pixels = []
    for view in image_indices:
        camera_point = np.array(
            [rng.uniform(-0.25, 0.25), rng.uniform(-0.2, 0.2), rng.uniform(2.0, 5.0)]
        )
        points.append(poses[view, :3, :3].T @ (camera_point - poses[view, :3, 3]))
        homogeneous = intrinsics[view] @ camera_point
        pixels.append(homogeneous[:2] / homogeneous[2])
    return np.asarray(points), np.asarray(pixels)


def _write_predictions(
    root: Path,
    names: list[str],
    intrinsics: np.ndarray,
    poses: np.ndarray,
    points: np.ndarray,
    image_indices: np.ndarray,
    pixels: np.ndarray,
) -> Path:
    predictions = root / "predictions.npz"
    np.savez(
        predictions,
        image_names=np.array(names),
        intrinsics=intrinsics,
        cam_from_world=poses,
        points=points,
        colors=np.tile(np.array([17, 34, 51], dtype=np.uint8), (len(points), 1)),
        image_indices=image_indices,
        pixels=pixels,
    )
    return predictions


def _load_text_model(sparse: Path, root: Path):
    text_model = root / "text-model"
    text_model.mkdir()
    for filename in ("cameras.txt", "images.txt", "points3D.txt"):
        (text_model / filename).write_text((sparse / filename).read_text(encoding="utf-8"), encoding="utf-8")
    return pycolmap.Reconstruction(text_model)


def _load_binary_model(sparse: Path):
    reconstruction = pycolmap.Reconstruction()
    reconstruction.read_binary(sparse)
    return reconstruction


def _assert_single_image_tracks(
    reconstruction,
    names: list[str],
    points: np.ndarray,
    image_indices: np.ndarray,
    pixels: np.ndarray,
) -> None:
    assert reconstruction.num_reg_images() == len(names)
    assert reconstruction.num_points3D() == len(points)
    ranks = np.empty(len(points), dtype=np.int64)
    for view in range(len(names)):
        indices = np.nonzero(image_indices == view)[0]
        ranks[indices] = np.arange(len(indices), dtype=np.int64)
        image = reconstruction.images[view + 1]
        assert image.name == names[view]
        assert len(image.points2D) == len(indices)
        assert sum(1 for observation in image.points2D if observation.has_point3D()) == len(indices)
        num_points3D = image.num_points3D
        if callable(num_points3D):
            num_points3D = num_points3D()
        assert int(num_points3D) == len(indices), "validation_registration counts image.num_points3D"
        for rank, point_index in enumerate(indices):
            observation = image.points2D[rank]
            assert observation.has_point3D()
            assert int(observation.point3D_id) == int(point_index) + 1
            np.testing.assert_array_equal(np.asarray(observation.xy), pixels[point_index])
    for point_index in range(len(points)):
        point = reconstruction.points3D[point_index + 1]
        np.testing.assert_array_equal(np.asarray(point.xyz), points[point_index])
        expected = [(int(image_indices[point_index]) + 1, int(ranks[point_index]))]
        assert _track_pairs(point) == expected
        image_id, point2D_idx = expected[0]
        assert int(reconstruction.images[image_id].points2D[point2D_idx].point3D_id) == point_index + 1


def test_export_preserves_real_single_image_tracks_across_text_and_binary(tmp_path):
    names = ["view-2.jpg", "view-0.png", "view-1.jpeg", "view-3.jpg"]
    sizes = [(64, 48), (48, 64), (80, 60), (64, 64)]
    _write_scene(tmp_path, names, sizes)
    poses = np.repeat(np.eye(4)[None], len(names), axis=0)
    poses[1, :3, :3] = _rotation("y", 0.2)
    poses[1, :3, 3] = [0.1, 0.0, 0.0]
    poses[2, :3, :3] = _rotation("x", -0.15)
    poses[2, :3, 3] = [0.0, -0.2, 0.05]
    poses[3, :3, :3] = _rotation("z", 0.3) @ _rotation("y", 0.1)
    poses[3, :3, 3] = [0.2, -0.1, 0.3]
    intrinsics = np.array(
        [[[60.0, 0.0, width / 2], [0.0, 60.0, height / 2], [0.0, 0.0, 1.0]] for width, height in sizes]
    )
    image_indices = np.array([2, 0, 3, 2, 0, 1, 3, 2, 1, 3, 0, 2, 1, 3, 0, 1, 2, 0, 3, 1])
    points, pixels = _project_assigned_points(poses, intrinsics, image_indices, np.random.default_rng(7))
    predictions = _write_predictions(tmp_path, names, intrinsics, poses, points, image_indices, pixels)

    result = export_geometry(predictions, tmp_path)

    assert result["registered"] == len(names) and result["points"] == len(points)
    assert [result["views"][name]["observations"] for name in names] == [5, 5, 5, 5]
    sparse = tmp_path / "sparse" / "0"
    assert (sparse / "points3D.bin").is_file()
    _assert_single_image_tracks(_load_text_model(sparse, tmp_path), names, points, image_indices, pixels)
    binary = _load_binary_model(sparse)
    _assert_single_image_tracks(binary, names, points, image_indices, pixels)
    assert all(len(_track_pairs(binary.points3D[point_id])) == 1 for point_id in range(1, len(points) + 1))


def test_duplicate_world_coordinates_stay_separate_single_image_tracks(tmp_path):
    names = ["left.jpg", "right.jpg"]
    sizes = [(64, 48), (64, 48)]
    _write_scene(tmp_path, names, sizes)
    poses = np.repeat(np.eye(4)[None], 2, axis=0)
    intrinsics = np.repeat(np.array([[[60.0, 0.0, 32.0], [0.0, 60.0, 24.0], [0.0, 0.0, 1.0]]]), 2, axis=0)
    base = np.array([[-0.2, -0.15, 2.5], [0.2, -0.15, 2.5], [-0.2, 0.15, 2.5], [0.2, 0.15, 2.5]])
    points = np.tile(base, (2, 1))
    pixels = np.tile(base[:, :2] / base[:, 2:3] * 60.0 + [32.0, 24.0], (2, 1))
    image_indices = np.array([0, 0, 0, 0, 1, 1, 1, 1])
    predictions = _write_predictions(tmp_path, names, intrinsics, poses, points, image_indices, pixels)

    export_geometry(predictions, tmp_path)

    binary = _load_binary_model(tmp_path / "sparse" / "0")
    _assert_single_image_tracks(binary, names, points, image_indices, pixels)
    assert binary.num_points3D() == 8, "identical coordinates must not be merged across views"
    assert [_track_pairs(binary.points3D[point_id]) for point_id in range(1, 9)] == [
        [(1, 0)],
        [(1, 1)],
        [(1, 2)],
        [(1, 3)],
        [(2, 0)],
        [(2, 1)],
        [(2, 2)],
        [(2, 3)],
    ]


def test_export_rejects_mismatched_pixels_without_writing_a_model(tmp_path):
    names = ["first.jpg", "second.jpg"]
    sizes = [(64, 48), (64, 48)]
    _write_scene(tmp_path, names, sizes)
    poses = np.repeat(np.eye(4)[None], 2, axis=0)
    intrinsics = np.repeat(np.array([[[60.0, 0.0, 32.0], [0.0, 60.0, 24.0], [0.0, 0.0, 1.0]]]), 2, axis=0)
    points = np.array([[-0.2, -0.15, 2.5], [0.2, -0.15, 2.5], [-0.2, 0.15, 2.5], [0.2, 0.15, 2.5]] * 2)
    pixels = points[:, :2] * 60.0 + [32.0, 24.0]
    pixels[:4] += 40.0
    image_indices = np.array([0, 0, 0, 0, 1, 1, 1, 1])
    predictions = _write_predictions(tmp_path, names, intrinsics, poses, points, image_indices, pixels)

    with pytest.raises(ValueError, match="Projection mismatch"):
        export_geometry(predictions, tmp_path)
    assert not (tmp_path / "sparse").exists()


def test_export_rejects_image_indices_outside_the_manifest(tmp_path):
    names = ["first.jpg", "second.jpg"]
    sizes = [(64, 48), (64, 48)]
    _write_scene(tmp_path, names, sizes)
    poses = np.repeat(np.eye(4)[None], 2, axis=0)
    intrinsics = np.repeat(np.array([[[60.0, 0.0, 32.0], [0.0, 60.0, 24.0], [0.0, 0.0, 1.0]]]), 2, axis=0)
    points = np.array([[-0.2, -0.15, 2.5], [0.2, -0.15, 2.5], [-0.2, 0.15, 2.5], [0.2, 0.15, 2.5]] * 2)
    pixels = points[:, :2] * 60.0 + [32.0, 24.0]
    image_indices = np.array([0, 0, 0, 0, 2, 2, 2, 2])
    predictions = _write_predictions(tmp_path, names, intrinsics, poses, points, image_indices, pixels)

    with pytest.raises(ValueError, match="Invalid correspondence arrays"):
        export_geometry(predictions, tmp_path)
    assert not (tmp_path / "sparse").exists()
