"""Collect one batch's per-run numbers into evidence/summary.json."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    runs = work / "runs"
    rows = []
    for directory in sorted(path for path in runs.iterdir() if path.is_dir()):
        resources = read(work / "resources" / f"{directory.name}.json")
        metrics = read(directory / "metrics.json")
        validation = read(directory / "trial_validation.json")
        official = read(directory / "evaluation" / "official.json")
        row = {
            "run": directory.name,
            "valid": resources.get("valid"),
            "trial_failure": resources.get("trial_failure"),
            "wall_seconds": resources.get("wall_seconds"),
            "peak_owned_gpu_mib_sampled": resources.get("peak_owned_gpu_mib_sampled"),
            "peak_vram_mb": metrics.get("peak_vram_mb"),
            "psnr": metrics.get("psnr"),
            "ssim": metrics.get("ssim"),
            "lpips": metrics.get("lpips"),
            "registered_images": metrics.get("registered_images"),
            "registration_rate": metrics.get("registration_rate"),
            "degraded": metrics.get("degraded"),
            "final_step": validation.get("final_step"),
            "ply_points": validation.get("ply_points"),
            "spz_points": validation.get("spz_points"),
            "harness_training_seconds": metrics.get("harness_training_seconds"),
            "official": {
                key: official.get(key)
                for key in (
                    "available",
                    "point_fscore",
                    "point_accuracy",
                    "point_completeness",
                    "point_metric_method",
                    "posed",
                )
            }
            if official
            else None,
        }
        rows.append(row)
    payload = {"work_root": str(work), "runs": rows}
    destination = work / "evidence" / "summary.json"
    destination.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"summary": str(destination), "runs": len(rows)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
