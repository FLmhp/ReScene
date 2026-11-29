"""Dump the MV arm's per-seed numbers for the report."""
from __future__ import annotations
import json, sys
from pathlib import Path

work = Path(sys.argv[1]).resolve()
for seed in (42, 43, 44):
    meta = json.loads((work / "mv" / f"golden-s{seed}.json").read_text(encoding="utf-8"))
    g = meta["geometry_filter"]
    print("seed %s views=%s points=%s infer_s=%.1f infer_peak_mib=%s raw=%s retained=%s retention=%.4f raw_p90_within_4px=%s"
          % (seed, meta["views"], meta["points"], meta["elapsed_seconds"], meta.get("peak_memory_mib"),
             g["raw_points"], g["retained_points"], g["retained_fraction"], g["raw_p90_within_4px"]))
    for steps in (100, 7000):
        d = work / "runs" / f"golden-kitchen-12-mv-filtered-s{seed}-{steps}"
        m = json.loads((d / "metrics.json").read_text(encoding="utf-8")) if (d / "metrics.json").is_file() else {}
        print("   steps=%s psnr=%.3f ssim=%.4f lpips=%.4f train_s=%s peak_vram_mb=%.1f mv_geometry=%s comparison=%s report=%s"
              % (steps, m.get("psnr") or 0, m.get("ssim") or 0, m.get("lpips") or 0,
                 m.get("harness_training_seconds"), m.get("peak_vram_mb") or 0,
                 (d / "mv_geometry.json").is_file(), (d / "comparison.json").is_file(), (d / "report.json").is_file() or (d / "report.md").is_file()))
