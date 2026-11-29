"""Adapt independently inferred point maps and calibrated poses to COLMAP text."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
from PIL import Image


def reprojection_errors(
    intrinsics: np.ndarray, cam_from_world: np.ndarray, points: np.ndarray, pixels: np.ndarray
) -> np.ndarray:
    if intrinsics.shape != (3, 3) or cam_from_world.shape != (4, 4) or points.ndim != 2 or points.shape[1] != 3:
        raise ValueError("Expected a pinhole camera, a 4×4 world-to-camera pose, and per-view 3D points")
    if points.shape[0] < 4 or pixels.shape != (len(points), 2):
        raise ValueError("Expected at least four point/pixel pairs per image")
    if any(not np.isfinite(array).all() for array in (intrinsics, cam_from_world, points, pixels)):
        raise ValueError("Geometry contains non-finite coordinates")
    rotation = cam_from_world[:3, :3]
    if (
        not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-4)
        or not np.isclose(np.linalg.det(rotation), 1, atol=1e-4)
        or not np.allclose(cam_from_world[3], (0, 0, 0, 1), atol=1e-4)
    ):
        raise ValueError("Pose must be a proper rigid world-to-camera transform")
    if (
        min(intrinsics[0, 0], intrinsics[1, 1]) <= 0
        or not np.allclose(intrinsics[2], (0, 0, 1))
        or not np.allclose(intrinsics[[0, 1], [1, 0]], 0)
    ):
        raise ValueError("Invalid COLMAP PINHOLE intrinsics")
    camera_points = points @ rotation.T + cam_from_world[:3, 3]
    if np.any(camera_points[:, 2] <= 0):
        raise ValueError("Point map contains observations behind the camera")
    homogeneous = camera_points @ intrinsics.T
    return np.linalg.norm(homogeneous[:, :2] / homogeneous[:, 2:] - pixels, axis=1)


def _track_pairs(point3D: object) -> list[tuple[int, int]]:
    """Read a COLMAP track as ``(image_id, point2D_idx)`` pairs across pycolmap releases."""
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


def _reload_binary(sparse: Path):
    import pycolmap

    reconstruction = pycolmap.Reconstruction()
    if hasattr(reconstruction, "read_binary"):
        reconstruction.read_binary(sparse)
        return reconstruction
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory)
        for path in sparse.glob("*.bin"):
            shutil.copy2(path, binary / path.name)
        return pycolmap.Reconstruction(binary)


def _verify_tracked_reconstruction(
    reconstruction,
    names: list[str],
    points: np.ndarray,
    image_ids: np.ndarray,
    pixels: np.ndarray,
    view_indices: list[np.ndarray],
    ranks: np.ndarray,
) -> None:
    """Require the reloaded model to preserve every single-image 2D↔3D association."""
    if reconstruction.num_reg_images() != len(names) or reconstruction.num_points3D() != len(points):
        raise ValueError("COLMAP reload did not preserve geometry")
    for view, indices in enumerate(view_indices):
        image_id = view + 1
        if image_id not in reconstruction.images:
            raise ValueError(f"COLMAP reload lost image {names[view]}")
        image = reconstruction.images[image_id]
        if len(image.points2D) != len(indices):
            raise ValueError(f"COLMAP reload lost observations for {names[view]}")
        for rank, point_index in enumerate(indices):
            observation = image.points2D[rank]
            if int(observation.point3D_id) != int(point_index) + 1:
                raise ValueError(f"COLMAP reload lost the 3D assignment for {names[view]}")
            if not np.allclose(observation.xy, pixels[point_index], rtol=1e-7, atol=1e-7):
                raise ValueError(f"COLMAP reload changed the observation pixel for {names[view]}")
    for point_index in range(len(points)):
        point_id = point_index + 1
        if point_id not in reconstruction.points3D:
            raise ValueError(f"COLMAP reload lost point {point_id}")
        point = reconstruction.points3D[point_id]
        if not np.allclose(point.xyz, points[point_index], rtol=1e-7, atol=1e-7):
            raise ValueError(f"COLMAP reload changed point {point_id}")
        expected = [(int(image_ids[point_index]) + 1, int(ranks[point_index]))]
        if _track_pairs(point) != expected:
            raise ValueError(f"COLMAP reload changed the single-image track of point {point_id}")
        image_id, point2D_idx = expected[0]
        if int(reconstruction.images[image_id].points2D[point2D_idx].point3D_id) != point_id:
            raise ValueError(f"COLMAP track of point {point_id} is not reciprocal")


def export_geometry(predictions: Path, scene: Path) -> dict:
    import pycolmap

    with np.load(predictions, allow_pickle=False) as bundle:
        names = bundle["image_names"].tolist()
        intrinsics = bundle["intrinsics"]
        poses = bundle["cam_from_world"]
        points = bundle["points"]
        colors = bundle["colors"]
        image_ids = bundle["image_indices"]
        pixels = bundle["pixels"]
    if (
        not isinstance(names, list)
        or len(names) < 2
        or any(
            not isinstance(name, str) or not re.fullmatch(r"[\w.-]+\.(jpg|jpeg|png)", name, re.IGNORECASE)
            for name in names
        )
    ):
        raise ValueError("Expected at least two normalized image names")
    if len(set(names)) != len(names) or intrinsics.shape != (len(names), 3, 3) or poses.shape != (len(names), 4, 4):
        raise ValueError("Each source image needs one unique calibrated pose")
    if (
        points.ndim != 2
        or points.shape[1] != 3
        or colors.shape != points.shape
        or colors.dtype != np.uint8
        or pixels.shape != (len(points), 2)
        or image_ids.shape != (len(points),)
        or image_ids.dtype.kind not in "iu"
        or np.any(image_ids < 0)
        or np.any(image_ids >= len(names))
    ):
        raise ValueError("Invalid correspondence arrays")
    cameras = []
    images = []
    per_view = {}
    view_indices = [np.nonzero(image_ids == index)[0] for index in range(len(names))]
    ranks = np.empty(len(points), dtype=np.int64)
    points2D: list[list[str]] = []
    for indices in view_indices:
        ranks[indices] = np.arange(len(indices), dtype=np.int64)
        points2D.append(
            [f"{pixels[point_index][0]} {pixels[point_index][1]} {int(point_index) + 1}" for point_index in indices]
        )
    for index, (name, camera, pose) in enumerate(zip(names, intrinsics, poses, strict=True)):
        with Image.open(scene / "images" / name) as image:
            width, height = image.size
        indices = view_indices[index]
        observed = pixels[indices]
        errors = reprojection_errors(camera, pose, points[indices], observed)
        p90 = float(np.percentile(errors, 90))
        if p90 > 4 or np.any(observed < 0) or np.any(observed >= (width, height)):
            raise ValueError(f"Projection mismatch for {name}: p90={p90:.3f}px")
        camera_id = index + 1
        cameras.append(
            f"{camera_id} PINHOLE {width} {height} {camera[0, 0]} {camera[1, 1]} {camera[0, 2]} {camera[1, 2]}"
        )
        x, y, z, w = pycolmap.Rotation3d(pose[:3, :3]).quat
        tx, ty, tz = pose[:3, 3]
        images.append(f"{camera_id} {w} {x} {y} {z} {tx} {ty} {tz} {camera_id} {name}")
        images.append(" ".join(points2D[index]))
        per_view[name] = {"observations": len(indices), "reprojection_p90_px": p90}

    sparse = scene / "sparse" / "0"
    sparse.mkdir(parents=True, exist_ok=False)
    (sparse / "cameras.txt").write_text("\n".join(cameras) + "\n", encoding="utf-8")
    (sparse / "images.txt").write_text("\n".join(images) + "\n", encoding="utf-8")
    # Each predicted point belongs to exactly one source image. Keep that single real
    # observation instead of inventing cross-view BA tracks.
    with (sparse / "points3D.txt").open("w", encoding="utf-8") as stream:
        for point_id, (point, color, view, rank) in enumerate(
            zip(points, colors, image_ids, ranks, strict=True), 1
        ):
            stream.write(
                f"{point_id} {' '.join(map(str, point))} {' '.join(map(str, color))} -1 "
                f"{int(view) + 1} {int(rank)}\n"
            )
    reconstruction = pycolmap.Reconstruction(sparse)
    if reconstruction.num_reg_images() != len(names) or reconstruction.num_points3D() != len(points):
        raise ValueError("COLMAP reload did not preserve geometry")
    # The pipeline gates the training stage on points3D.bin, so publish the binary model too.
    if hasattr(reconstruction, "write_binary"):
        reconstruction.write_binary(sparse)
    else:
        reconstruction.write(sparse)
    if not (sparse / "points3D.bin").is_file():
        raise ValueError("Binary sparse model was not written")
    _verify_tracked_reconstruction(
        _reload_binary(sparse), names, points, image_ids, pixels, view_indices, ranks
    )
    return {"registered": len(names), "points": len(points), "views": per_view}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("scene", type=Path)
    args = parser.parse_args()
    print(json.dumps(export_geometry(args.predictions, args.scene), indent=2))
