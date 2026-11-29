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

Raw MV point maps can contain inconsistent observations.  The adapter applies the
same fixed four-original-pixel reprojection-consistency filter to every view, then
reports raw and retained statistics, removal fractions, and coverage.  The output
is always labeled as filtered-MV geometry: it is not evidence that the unfiltered
geometry passed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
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


def git_commit(repo: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            check=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    commit = result.stdout.strip()
    return commit or None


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
    """Map 224-crop pixel coordinates to original-image pixel coordinates."""
    sx = geometry["W1"] / geometry["W2"]
    sy = geometry["H1"] / geometry["H2"]
    # The crop offset lives in resized coordinates, so it is scaled too:
    # p_original = S @ p_crop with p_crop = (u, v, 1).
    return np.array(
        [
            [sx, 0.0, sx * geometry["crop_left"]],
            [0.0, sy, sy * geometry["crop_top"]],
            [0.0, 0.0, 1.0],
        ]
    )


def image_root(scene: Path) -> Path:
    """Return the directory holding the image files named by the image list."""
    nested = scene / "images"
    return nested if nested.is_dir() else scene


MVD_PLUS_N_REF = 4
PNP_REPROJECTION_ERROR_PX = 8.0
MAX_EXPORT_REPROJECTION_PX = 4.0
MIN_RETAINED_POINTS = 4
COVERAGE_TILES = 4
MVD_PLUS_MODEL_KWARGS: dict[str, object] = {
    "pos_embed": "RoPE100",
    "img_size": (224, 224),
    "head_type": "linear",
    "output_mode": "pts3d",
    "depth_mode": ("exp", -float("inf"), float("inf")),
    "conf_mode": ("exp", 1, 1e9),
    "enc_embed_dim": 1024,
    "enc_depth": 24,
    "enc_num_heads": 16,
    "dec_embed_dim": 768,
    "dec_depth": 12,
    "dec_num_heads": 12,
    "GS": True,
    "sh_degree": 0,
    "pts_head_config": {"skip": True},
    "m_ref_flag": True,
    "n_ref": MVD_PLUS_N_REF,
}


def mvd_plus_model_kwargs(checkpoint_spec: str | None) -> dict[str, object] | None:
    """Return the official MVDp constructor kwargs for a checkpoint spec.

    `load_model` reconstructs the class from the checkpoint's `args.model` string.
    MVDp checkpoints store `m_ref_flag=True` but not the inference-time `n_ref`, so
    the generic loader leaves `model.n_ref=None`; `forward` then falls back to the
    batch default of one and asserts.  The upstream demo constructs MVDp with
    `n_ref=4`, which is the number of internal reference paths, not a request to
    duplicate input views or change a train/validation split.
    """
    normalized = "".join(str(checkpoint_spec).split()) if checkpoint_spec else ""
    if "m_ref_flag=True" not in normalized:
        return None
    return dict(MVD_PLUS_MODEL_KWARGS)


def load_mvdust3r_model(weights: Path, device: str):
    """Load the checkpoint the way upstream `demo.py` does for MVDp.

    Plain MVD checkpoints keep the generic loader.  For MVDp, instantiate the
    official multi-reference architecture before loading the state dict so
    `n_ref` is set at construction time.
    """
    import torch
    from dust3r.model import AsymmetricCroCo3DStereoMultiView, load_model

    checkpoint = torch.load(str(weights), map_location="cpu")
    args = checkpoint.get("args")
    spec = getattr(args, "model", None)
    if spec is None and isinstance(args, dict):
        spec = args.get("model")
    kwargs = mvd_plus_model_kwargs(spec)
    if kwargs is None:
        model = load_model(str(weights), device, verbose=False)
        if getattr(model, "m_ref_flag", False) and (getattr(model, "n_ref", None) or 1) <= 1:
            raise ValueError("MVDp checkpoint was loaded without its required multi-reference n_ref")
        return model
    model = AsymmetricCroCo3DStereoMultiView(**kwargs)
    model.load_state_dict(checkpoint["model"], strict=True)
    del checkpoint
    return model.to(device)


def seed_everything(seed: int) -> dict[str, object]:
    """Seed every RNG that can affect inference or PnP, and record coverage."""
    import cv2
    import torch

    random.seed(seed)
    np.random.seed(seed % (2**32))
    torch.manual_seed(seed)
    cuda = torch.cuda.is_available()
    if cuda:
        torch.cuda.manual_seed_all(seed)
    cv2.setRNGSeed(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
    return {
        "seed": seed,
        "python_random": seed,
        "numpy": seed % (2**32),
        "torch_cpu": seed,
        "torch_cuda": seed if cuda else None,
        "opencv": seed,
        "numpy_version": np.__version__,
        "torch_version": getattr(torch, "__version__", None),
        "opencv_version": getattr(cv2, "__version__", None),
        "cudnn_deterministic": True,
        "cudnn_benchmark": False,
    }


def solve_pnp_ransac(
    view: int,
    points: np.ndarray,
    pixels: np.ndarray,
    mask: np.ndarray,
    intrinsics: np.ndarray,
    seed: int,
) -> tuple[np.ndarray, dict[str, object]]:
    """Estimate a real world-to-camera pose with OpenCV, failing closed."""
    import cv2

    object_points = np.ascontiguousarray(points[mask], dtype=np.float64)
    image_points = np.ascontiguousarray(pixels[mask], dtype=np.float64)
    if object_points.shape[0] < 4:
        raise ValueError(f"PnP view {view} has only {object_points.shape[0]} points")
    cv2.setRNGSeed(int(seed))
    success, rvec, tvec, inliers = cv2.solvePnPRansac(
        object_points,
        image_points,
        np.ascontiguousarray(intrinsics, dtype=np.float64),
        np.zeros((5, 1), dtype=np.float64),
        iterationsCount=100,
        reprojectionError=PNP_REPROJECTION_ERROR_PX,
        confidence=0.99,
        flags=cv2.SOLVEPNP_ITERATIVE,
    )
    if not success or inliers is None or len(inliers) < 4:
        count = 0 if inliers is None else len(inliers)
        raise ValueError(f"PnP failed for view {view}: success={success}, inliers={count}")
    rotation, _ = cv2.Rodrigues(rvec)
    pose = np.eye(4, dtype=np.float64)
    pose[:3, :3] = np.asarray(rotation, dtype=np.float64).reshape(3, 3)
    pose[:3, 3] = np.asarray(tvec, dtype=np.float64).reshape(3)
    inlier_count = int(len(inliers))
    return pose, {
        "success": True,
        "inliers": inlier_count,
        "inlier_ratio": inlier_count / len(object_points),
        "pnp_seed": int(seed),
        "reprojection_threshold_px": PNP_REPROJECTION_ERROR_PX,
    }


def error_stats(errors: np.ndarray) -> dict[str, float]:
    if errors.size == 0 or not np.isfinite(errors).all():
        raise ValueError("Reprojection errors must be finite and non-empty")
    return {
        "median_error_px": float(np.median(errors)),
        "p90_error_px": float(np.percentile(errors, 90)),
        "p95_error_px": float(np.percentile(errors, 95)),
        "max_error_px": float(np.max(errors)),
    }


def reprojection_consistent_subset(errors: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Apply the same fixed 4px consistency rule to every view."""
    return valid & np.isfinite(errors) & (errors <= MAX_EXPORT_REPROJECTION_PX)


def coverage_stats(points_uv: np.ndarray, width: int, height: int) -> dict[str, object]:
    if points_uv.size == 0:
        raise ValueError("Coverage needs retained pixels")
    unique = np.unique(points_uv.astype(np.int64), axis=0)
    tile_x = np.clip(unique[:, 0] * COVERAGE_TILES // width, 0, COVERAGE_TILES - 1)
    tile_y = np.clip(unique[:, 1] * COVERAGE_TILES // height, 0, COVERAGE_TILES - 1)
    occupied = len(set(zip(tile_x.tolist(), tile_y.tolist(), strict=True)))
    return {
        "unique_pixels": int(len(unique)),
        "grid_coverage": float(len(unique) / (width * height)),
        "tiles": COVERAGE_TILES,
        "occupied_tiles": occupied,
        "tile_coverage": float(occupied / (COVERAGE_TILES**2)),
        "bbox_uv": [
            float(unique[:, 0].min()),
            float(unique[:, 1].min()),
            float(unique[:, 0].max()),
            float(unique[:, 1].max()),
        ],
    }


def load_image_list(path: Path, scene: Path, views: int) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    names = payload.get("images") if isinstance(payload, dict) else payload
    if not isinstance(names, list) or not names:
        raise ValueError(f"Image list must be a non-empty list: {path}")
    names = [str(name) for name in names]
    if len(names) < views:
        raise ValueError(f"Image list has {len(names)} images, {views} requested: {path}")
    names = names[:views]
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
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args()
    if args.views < 2:
        parser.error("--views must be at least two")
    if not 0.0 <= args.confidence_quantile < 1.0:
        parser.error("--confidence-quantile must be in [0, 1)")
    if args.seed < 0:
        parser.error("--seed must be non-negative")
    sys.path.insert(0, str(args.repo))
    import torch
    from dust3r.inference import inference_mv
    from dust3r.losses import estimate_focal_knowing_depth
    from dust3r.utils.image import load_images
    from PIL import Image

    seed_info = seed_everything(args.seed)
    device = torch.device(args.device)
    started = time.time()
    images_dir = image_root(args.scene_dir)
    names = load_image_list(args.image_list, images_dir, args.views)
    if len(names) < 2:
        raise ValueError("MV inference needs at least two views")
    geometry = []
    for name in names:
        with Image.open(images_dir / name) as image:
            width, height = image.size
        geometry.append(crop_geometry(width, height))
    images = load_images([str(images_dir / name) for name in names], size=224, verbose=False)
    # `inference_mv` concatenates `true_shape` with torch.cat; keep it a tensor like demo.py.
    for image in images:
        image["true_shape"] = torch.from_numpy(image["true_shape"]).long()
    model_started = time.time()
    model = load_mvdust3r_model(args.weights, args.device)
    model.eval()
    model_load_seconds = round(time.time() - model_started, 3)
    inference_started = time.time()
    output = inference_mv(images, model, args.device, verbose=False)
    inference_seconds = round(time.time() - inference_started, 3)
    postprocess_started = time.time()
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
        focal = float(
            estimate_focal_knowing_depth(
                points[0][None].to(device), (first >= threshold).reshape(height, width)[None].to(device)
            )[0].item()
        )
        if not np.isfinite(focal) or focal <= 0:
            raise ValueError(f"invalid focal estimate: {focal}")
        intrinsics_224 = np.array(
            [[focal, 0.0, width / 2], [0.0, focal, height / 2], [0.0, 0.0, 1.0]], dtype=np.float64
        )
        masks_np = []
        for index, (point, confidence) in enumerate(zip(points, confidences, strict=True)):
            quantile = float(torch.quantile(confidence.reshape(-1).float().to(device), args.confidence_quantile))
            mask = (confidence.to(device) >= quantile) & (point[..., 2].to(device) > 0)
            if int(mask.sum()) < 4:
                raise ValueError(f"view {index} has only {int(mask.sum())} confident points")
            masks_np.append(mask.cpu().numpy().reshape(-1).astype(bool))

        point_arrays = [point.detach().cpu().numpy().reshape(-1, 3).astype(np.float64) for point in points]
        confidence_arrays = [confidence.cpu().numpy().reshape(-1).astype(np.float32) for confidence in confidences]
        grid_np = pixel_grid.numpy().reshape(-1, 2).astype(np.float64)
        w2c = [np.eye(4, dtype=np.float64)]
        pnp = [
            {
                "view": 0,
                "pose": "first_view_identity",
                "pnp_called": False,
                "mask_points": int(masks_np[0].sum()),
                "success": None,
                "inliers": None,
                "inlier_ratio": None,
                "pnp_seed": None,
                "reprojection_threshold_px": None,
                "note": "anchor frame; identity by construction, no PnP call",
            }
        ]
        for index in range(1, len(points)):
            pose, info = solve_pnp_ransac(
                index,
                point_arrays[index],
                grid_np,
                masks_np[index],
                intrinsics_224,
                args.seed + index,
            )
            w2c.append(pose)
            pnp.append(
                {
                    "view": index,
                    "pose": "pnp",
                    "pnp_called": True,
                    "mask_points": int(masks_np[index].sum()),
                    **info,
                }
            )
        cam_from_world = np.stack(w2c)
        intrinsics = np.stack([scale_matrix(item) @ intrinsics_224 for item in geometry])

        collected_points, collected_colours, collected_pixels, collected_views, collected_conf = [], [], [], [], []
        reprojection = []
        total_raw = 0
        total_retained = 0
        raw_pass_all = True
        raw_p90_pass_all = True
        for index, point in enumerate(point_arrays):
            mask = masks_np[index]
            if not mask.any():
                raise ValueError(f"view {index} lost every confident point during export")
            selected = point[mask]
            grid = grid_np[mask]
            transform = scale_matrix(geometry[index])
            pixels = grid @ transform[:2, :2].T + transform[:2, 2]
            in_bounds = (
                (pixels[:, 0] >= 0)
                & (pixels[:, 0] < geometry[index]["W1"])
                & (pixels[:, 1] >= 0)
                & (pixels[:, 1] < geometry[index]["H1"])
            )
            raw = np.asarray(images[index]["img"][0].detach().cpu().permute(1, 2, 0)).reshape(-1, 3)
            colours = np.clip((raw[mask] + 1) / 2 * 255, 0, 255).astype(np.uint8)
            pose = cam_from_world[index]
            camera_points = selected @ pose[:3, :3].T + pose[:3, 3]
            depth = camera_points[:, 2]
            valid_depth = depth > 0
            if not valid_depth.any():
                raise ValueError(f"view {index} has no points in front of its camera")
            projected = np.empty((len(selected), 2), dtype=np.float64)
            projected[valid_depth] = (camera_points[valid_depth] @ intrinsics[index].T)[:, :2] / depth[valid_depth, None]
            errors = np.full(len(selected), np.inf, dtype=np.float64)
            errors[valid_depth] = np.linalg.norm(projected[valid_depth] - pixels[valid_depth], axis=1)
            valid_observations = valid_depth & in_bounds & np.isfinite(errors)
            if not valid_observations.any():
                raise ValueError(f"view {index} has no finite reprojections in bounds")
            raw_stats = error_stats(errors[valid_observations])
            raw_p90 = raw_stats["p90_error_px"]
            raw_p90_pass_all = raw_p90_pass_all and raw_p90 <= MAX_EXPORT_REPROJECTION_PX
            raw_pass_all = raw_pass_all and bool(
                valid_observations.all()
                and np.all(errors[valid_observations] <= MAX_EXPORT_REPROJECTION_PX)
            )

            keep = reprojection_consistent_subset(errors, valid_observations)
            retained_count = int(keep.sum())
            if retained_count < MIN_RETAINED_POINTS:
                raise ValueError(
                    f"view {index} retained {retained_count}/{len(selected)} points "
                    f"({retained_count / len(selected):.2%}) after fixed 4px reprojection filtering"
                )
            coverage = coverage_stats(grid[keep], width, height)
            retained_stats = error_stats(errors[keep])
            if retained_stats["p90_error_px"] > MAX_EXPORT_REPROJECTION_PX + 1e-6:
                raise ValueError(
                    f"view {index} retained p90={retained_stats['p90_error_px']:.3f}px "
                    f"> {MAX_EXPORT_REPROJECTION_PX:.3f}px"
                )

            projected_224 = np.empty((len(selected), 2), dtype=np.float64)
            projected_224[valid_depth] = (
                camera_points[valid_depth] @ intrinsics_224.T
            )[:, :2] / depth[valid_depth, None]
            error_224 = np.full(len(selected), np.inf, dtype=np.float64)
            error_224[valid_depth] = np.linalg.norm(projected_224[valid_depth] - grid[valid_depth], axis=1)
            raw_inliers_8px = int((error_224[valid_observations] < 8).sum())
            retained_inliers_8px = int((error_224[keep] < 8).sum())

            pnp[index].update(
                {
                    "raw_points": int(len(selected)),
                    "raw_valid_depth": int(valid_depth.sum()),
                    "behind_camera": int((~valid_depth).sum()),
                    "out_of_bounds": int((~in_bounds).sum()),
                    "raw_error_px": raw_stats,
                    "raw_inliers_8px": raw_inliers_8px,
                    "filter_threshold_px": MAX_EXPORT_REPROJECTION_PX,
                    "filtered": retained_count < len(selected),
                    "retained_points": retained_count,
                    "removed_points": int(len(selected) - retained_count),
                    "retained_fraction": retained_count / len(selected),
                    "retained_error_px": retained_stats,
                    "coverage": coverage,
                }
            )
            reprojection.append(
                {
                    "view": index,
                    "points": retained_count,
                    "raw_points": int(len(selected)),
                    "removed_points": int(len(selected) - retained_count),
                    "raw_inliers_8px": raw_inliers_8px,
                    "inliers_8px": retained_inliers_8px,
                    "raw_median_error_px": raw_stats["median_error_px"],
                    "raw_p90_error_px": raw_stats["p90_error_px"],
                    "raw_p95_error_px": raw_stats["p95_error_px"],
                    "median_error_px": retained_stats["median_error_px"],
                    "p90_error_px": retained_stats["p90_error_px"],
                    "p95_error_px": retained_stats["p95_error_px"],
                }
            )
            total_raw += len(selected)
            total_retained += retained_count
            selected = selected[keep]
            pixels = pixels[keep]
            colours = colours[keep]
            collected_points.append(selected.astype(np.float32))
            collected_colours.append(colours)
            collected_pixels.append(pixels.astype(np.float64))
            collected_views.append(np.full(len(selected), index, dtype=np.int32))
            collected_conf.append(confidence_arrays[index][mask][keep].astype(np.float32))
        points_world = np.concatenate(collected_points)
        view_indices = np.concatenate(collected_views)
        filter_summary = {
            "mode": "filtered_mv_geometry",
            "algorithm": "per_view_fixed_4px_reprojection_consistency",
            "threshold_px": MAX_EXPORT_REPROJECTION_PX,
            "units": "original_image_px",
            "raw_geometry_passed_4px": bool(raw_pass_all),
            "raw_p90_within_4px": bool(raw_p90_pass_all),
            "applied": total_retained < total_raw,
            "raw_points": total_raw,
            "retained_points": total_retained,
            "removed_points": total_raw - total_retained,
            "retained_fraction": total_retained / total_raw,
            "minimum_retained_points": MIN_RETAINED_POINTS,
        }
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
            geometry_filter=np.array(json.dumps(filter_summary, sort_keys=True)),
        )
        peak_memory_mib = (
            int(torch.cuda.max_memory_allocated(device) / 1024**2)
            if device.type == "cuda" and torch.cuda.is_available()
            else None
        )
        postprocess_seconds = round(time.time() - postprocess_started, 3)
        meta = {
            "weights": str(args.weights),
            "weights_sha256": sha256_file(args.weights),
            "weights_bytes": args.weights.stat().st_size,
            "repo": str(args.repo),
            "repo_commit": git_commit(args.repo),
            "images_dir": str(images_dir),
            "views": len(names),
            "input_sources": names,
            "model_reference_views": getattr(model, "n_ref", None),
            "crop": geometry,
            "crop_size": 224,
            "focal_224": focal,
            "world_frame": "first view camera; cam_from_world[0] is identity",
            "confidence_quantile": args.confidence_quantile,
            "seed": args.seed,
            "seed_sources": seed_info,
            "geometry_mode": filter_summary["mode"],
            "geometry_filter": filter_summary,
            "points": int(len(points_world)),
            "torch": torch.__version__,
            "cuda": torch.version.cuda,
            "device": (
                torch.cuda.get_device_name(device)
                if device.type == "cuda" and torch.cuda.is_available()
                else None
            ),
            "peak_memory_mib": peak_memory_mib,
            "model_load_seconds": model_load_seconds,
            "inference_seconds": inference_seconds,
            "postprocess_seconds": postprocess_seconds,
            "pnp": pnp,
            "reprojection": reprojection,
            "elapsed_seconds": round(time.time() - started, 1),
        }
        args.output.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: meta[key] for key in ("views", "points", "elapsed_seconds", "peak_memory_mib")}))
        worst = max(item["p95_error_px"] for item in reprojection)
        worst_raw = max(item["raw_p90_error_px"] for item in reprojection)
        print(
            json.dumps(
                {
                    "reprojection_p95_px_worst_view": round(worst, 3),
                    "raw_reprojection_p90_px_worst_view": round(worst_raw, 3),
                    "retained_fraction": round(filter_summary["retained_fraction"], 4),
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
