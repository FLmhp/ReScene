"""Run MV-DUSt3R+ on a fixed image list and export ReScene geometry.

Executed with the isolated MV environment (torch 2.5.1+cu124, pytorch3d, curope), not
the ReScene venv. The output NPZ holds a first-camera-frame point cloud, per-view
intrinsics and poses, and the pixel coordinates of every retained point, so
`scripts/export_experimental_geometry.py` can write a COLMAP model without any
further geometry work.

The network consumes a 224x224 center crop of a resized image, so every pixel and
intrinsic is mapped back to original coordinates with an explicitly recorded
`(crop_left, crop_top, W2, H2, W1, H1)` per view. A silent mismatch here would make
the exported camera model inconsistent with the images.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def crop_geometry(width: int, height: int, size: int = 224) -> dict[str, float]:
    """Reproduce `dust3r.utils.image.load_images(..., size=224)` exactly."""
    long_edge = round(size * max(width / height, height / width))
    source = max(width, height)
    resized = (int(round(width * long_edge / source)), int(round(height * long_edge / source)))
    centre_x, centre_y = resized[0] // 2, resized[1] // 2
    half = min(centre_x, centre_y)
    left, top = centre_x - half, centre_y - half
    if (2 * half, 2 * half) != (size, size):
        raise ValueError(f"unexpected crop {2 * half}x{2 * half} for {width}x{height}")
    return {
        "W1": float(width),
        "H1": float(height),
        "W2": float(resized[0]),
        "H2": float(resized[1]),
        "crop_left": float(left),
        "crop_top": float(top),
    }


def scale_matrix(geometry: dict[str, float]) -> np.ndarray:
    sx = geometry["W1"] / geometry["W2"]
    sy = geometry["H1"] / geometry["H2"]
    return np.array([[sx, 0.0, geometry["crop_left"]], [0.0, sy, geometry["crop_top"]], [0.0, 0.0, 1.0]])


def load_image_list(path: Path, scene: Path, views: int) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    names = payload.get("images") if isinstance(payload, dict) else payload
    if not isinstance(names, list) or not names:
        raise ValueError(f"Image list must be a non-empty list: {path}")
    names = [str(name) for name in names][:views]
    for name in names:
        if not (scene / name).is_file():
            raise FileNotFoundError(f"Missing image for the frozen image list: {scene / name}")
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene-dir", type=Path, required=True)
    parser.add_argument("--image-list", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--views", type=int, default=12)
    parser.add_argument("--confidence-quantile", type=float, default=0.05)
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args()
    sys.path.insert(0, str(args.repo))
    import torch
    from dust3r.inference import inference_mv
    from dust3r.losses import calibrate_camera_pnpransac, estimate_focal_knowing_depth
    from dust3r.model import load_model
    from dust3r.utils.image import load_images
    from PIL import Image

    started = time.time()
    names = load_image_list(args.image_list, args.scene_dir, args.views)
    if len(names) < 2:
        raise ValueError("MV inference needs at least two views")
    geometry = []
    for name in names:
        with Image.open(args.scene_dir / name) as image:
            width, height = image.size
        geometry.append(crop_geometry(width, height))
    images = load_images([str(args.scene_dir / name) for name in names], size=224, verbose=False)
    model = load_model(str(args.weights), args.device, verbose=False)
    output = inference_mv(images, model, args.device, verbose=False)
    with torch.no_grad():
        pred1 = output["pred1"]
        pred2s = output["pred2s"]
        points = [pred1["pts3d"][0]] + [item["pts3d_in_other_view"][0] for item in pred2s]
        confidences = [pred1["conf"][0]] + [item["conf"][0] for item in pred2s]
        height, width = points[0].shape[0], points[0].shape[1]
        if (height, width) != (224, 224):
            raise ValueError(f"unexpected prediction grid {height}x{width}")
        pixel_grid = torch.stack(
            torch.meshgrid(torch.arange(height), torch.arange(width), indexing="ij")[::-1], dim=-1
        ).float()
        first = confidences[0].reshape(-1)
        threshold = first.sort()[0][int(first.shape[0] * 0.03)]
        focal = estimate_focal_knowing_depth(
            points[0][None].cuda(), (first >= threshold).reshape(height, width)[None].cuda()
        )[0].item()
        intrinsics_224 = torch.tensor(
            [[focal, 0.0, width / 2], [0.0, focal, height / 2], [0.0, 0.0, 1.0]], dtype=torch.float32
        ).cuda()
        poses = []
        pnp = []
        for index, (point, confidence) in enumerate(zip(points, confidences, strict=True)):
            quantile = float(torch.quantile(confidence.reshape(-1).float().cuda(), args.confidence_quantile))
            mask = (confidence.cuda() >= quantile) & (point[..., 2].cuda() > 0)
            if int(mask.sum()) < 4:
                raise ValueError(f"view {index} has only {int(mask.sum())} confident points")
            camera_to_world = calibrate_camera_pnpransac(
                point.cuda().flatten(0, 1)[None],
                pixel_grid.cuda().flatten(0, 1)[None],
                mask.cuda().flatten(0, 1)[None],
                intrinsics_224[None],
            )[0]
            poses.append(camera_to_world.cpu().numpy().astype(np.float64))
            pnp.append({"view": index, "inliers": int(mask.sum())})
        camera_to_world = np.stack(poses)
        cam_from_world = np.linalg.inv(camera_to_world)
        collected_points, collected_colours, collected_pixels, collected_views, collected_conf = [], [], [], [], []
        for index, (point, confidence) in enumerate(zip(points, confidences, strict=True)):
            quantile = float(torch.quantile(confidence.reshape(-1).float().cuda(), args.confidence_quantile))
            mask = ((confidence.cuda() >= quantile) & (point[..., 2].cuda() > 0)).cpu().numpy()
            if not mask.any():
                raise ValueError(f"view {index} lost every confident point during export")
            selected = point[None].cpu().numpy()[0][mask]
            grid = pixel_grid.numpy()[mask]
            transform = scale_matrix(geometry[index])
            pixels = (grid + np.array([geometry[index]["crop_left"], geometry[index]["crop_top"]])) * np.array(
                [transform[0, 0], transform[1, 1]]
            )
            raw = np.asarray(images[index]["img"][0].permute(1, 2, 0).cpu())
            colours = np.clip((raw[mask] + 1) / 2 * 255, 0, 255).astype(np.uint8)
            collected_points.append(selected.astype(np.float32))
            collected_colours.append(colours)
            collected_pixels.append(pixels.astype(np.float64))
            collected_views.append(np.full(len(selected), index, dtype=np.int32))
            collected_conf.append(confidence.cpu().numpy()[mask].astype(np.float32))
        points_world = np.concatenate(collected_points)
        view_indices = np.concatenate(collected_views)
        intrinsics = np.stack(
            [
                scale_matrix(item)
                @ np.array([[focal, 0.0, width / 2], [0.0, focal, height / 2], [0.0, 0.0, 1.0]], dtype=np.float64)
                for item in geometry
            ]
        )
        reprojection = []
        for index, pose in enumerate(cam_from_world):
            camera_points = points_world @ pose[:3, :3].T + pose[:3, 3]
            selected = view_indices == index
            depth = camera_points[selected, 2]
            projected = (camera_points[selected] @ intrinsics[index][:3, :3].T)[:, :2] / np.where(
                np.abs(depth) < 1e-9, 1e-9, depth
            )[:, None] + intrinsics[index][:2, 2]
            error = np.linalg.norm(projected - collected_pixels[index], axis=1)
            reprojection.append(
                {
                    "view": index,
                    "points": int(selected.sum()),
                    "median_error_px": float(np.median(error)),
                    "p95_error_px": float(np.percentile(error, 95)),
                }
            )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            args.output,
            image_names=np.array(names),
            points=points_world,
            colors=np.concatenate(collected_colours),
            pixels=np.concatenate(collected_pixels),
            image_indices=view_indices,
            intrinsics=intrinsics,
            cam_from_world=cam_from_world,
            confidence=np.concatenate(collected_conf),
        )
        meta = {
            "weights": str(args.weights),
            "weights_sha256": sha256_file(args.weights),
            "weights_bytes": args.weights.stat().st_size,
            "repo": str(args.repo),
            "views": len(names),
            "input_sources": names,
            "crop": geometry,
            "crop_size": 224,
            "focal_224": focal,
            "world_frame": "first view camera; cam_from_world[0] is identity",
            "confidence_quantile": args.confidence_quantile,
            "points": int(len(points_world)),
            "torch": torch.__version__,
            "cuda": torch.version.cuda,
            "device": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
            "peak_memory_mib": int(torch.cuda.max_memory_allocated(0) / 1024**2) if torch.cuda.is_available() else None,
            "pnp": pnp,
            "reprojection": reprojection,
            "elapsed_seconds": round(time.time() - started, 1),
        }
        args.output.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: meta[key] for key in ("views", "points", "elapsed_seconds", "peak_memory_mib")}))
        worst = max(item["p95_error_px"] for item in reprojection)
        print(json.dumps({"reprojection_p95_px_worst_view": round(worst, 3)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
