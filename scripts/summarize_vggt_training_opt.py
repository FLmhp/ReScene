"""Gate the 4090 VGGT training-optimization arm against its baseline run.

The comparison is a non-inferiority check on the frozen photometric holdout plus a
resource check: the optimized arm must not lose quality and must either finish
faster or sample a lower peak owned GPU memory.  Nothing here changes the study's
geometry, validation split, or quality thresholds.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

FINAL_STEP = 6999
PSNR_TOLERANCE = 0.20
SSIM_TOLERANCE = 0.01
LPIPS_TOLERANCE = 0.01
REGISTRATION_TOLERANCE = 0.02
QUALITY_FIELDS = (
    # (metric, tolerance, higher is better)
    ("psnr", PSNR_TOLERANCE, True),
    ("ssim", SSIM_TOLERANCE, True),
    ("lpips", LPIPS_TOLERANCE, False),
    ("validation_registration_rate", REGISTRATION_TOLERANCE, True),
)
REPORT_FIELDS = ("photometric_step", "photometric_split", "scene_id", *(name for name, _, _ in QUALITY_FIELDS))


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def positive_number(value: object) -> bool:
    return finite_number(value) and float(value) > 0


def _metrics(run: Path, label: str, failures: list[str]) -> dict:
    """Validate one run's final photometric metrics and return the reported subset."""
    path = run / "metrics.json"
    if not path.is_file():
        failures.append(f"{label}: metrics.json is missing: {path}")
        return {"run": str(run), "metrics": None}
    try:
        metrics = read_json(path)
    except (OSError, ValueError) as error:
        failures.append(f"{label}: unreadable metrics.json: {error}")
        return {"run": str(run), "metrics": None}
    if metrics.get("photometric_step") != FINAL_STEP:
        failures.append(f"{label}: photometric_step must be {FINAL_STEP}, got {metrics.get('photometric_step')!r}")
    if metrics.get("photometric_split") != "val":
        failures.append(f"{label}: photometric_split must be 'val', got {metrics.get('photometric_split')!r}")
    scene = metrics.get("scene_id")
    if not isinstance(scene, str) or not scene.strip():
        failures.append(f"{label}: scene_id must be a nonempty string")
    for name, _, _ in QUALITY_FIELDS:
        if not finite_number(metrics.get(name)):
            failures.append(f"{label}: {name} must be finite, got {metrics.get(name)!r}")
    return {"run": str(run), "metrics": {name: metrics.get(name) for name in REPORT_FIELDS}}


def _resources(work_root: Path, run: Path, label: str, failures: list[str]) -> dict:
    """Validate one run's supervisor resource record."""
    path = work_root / "resources" / f"{run.name}.json"
    if not path.is_file():
        failures.append(f"{label}: resource record is missing: {path}")
        return {"path": str(path), "resources": None}
    try:
        resources = read_json(path)
    except (OSError, ValueError) as error:
        failures.append(f"{label}: unreadable resource record: {error}")
        return {"path": str(path), "resources": None}
    if resources.get("valid") is not True:
        failures.append(f"{label}: resources.valid must be true, got {resources.get('valid')!r}")
    samples = resources.get("gpu_samples")
    if isinstance(samples, bool) or not isinstance(samples, int) or samples <= 0:
        failures.append(f"{label}: resources.gpu_samples must be a positive integer, got {samples!r}")
    for name in ("wall_seconds", "peak_owned_gpu_mib_sampled"):
        if not positive_number(resources.get(name)):
            failures.append(f"{label}: resources.{name} must be positive and finite, got {resources.get(name)!r}")
    return {
        "path": str(path),
        "resources": {
            name: resources.get(name) for name in ("valid", "gpu_samples", "wall_seconds", "peak_owned_gpu_mib_sampled")
        },
    }


def compare(baseline_text: dict, candidate_text: dict) -> list[str]:
    """Return the non-inferiority failures for the two metric blocks."""
    failures = []
    base_scene = (baseline_text or {}).get("scene_id")
    candidate_scene = (candidate_text or {}).get("scene_id")
    if base_scene is not None and candidate_scene is not None and base_scene != candidate_scene:
        failures.append(f"scene_id differs: baseline {base_scene!r} vs candidate {candidate_scene!r}")
    for name, tolerance, higher_is_better in QUALITY_FIELDS:
        reference = (baseline_text or {}).get(name)
        value = (candidate_text or {}).get(name)
        if not finite_number(reference) or not finite_number(value):
            continue
        reference, value = float(reference), float(value)
        if higher_is_better:
            if value < reference - tolerance:
                failures.append(f"{name} regressed: candidate {value:.6f} < baseline {reference:.6f} - {tolerance}")
        elif value > reference + tolerance:
            failures.append(f"{name} regressed: candidate {value:.6f} > baseline {reference:.6f} + {tolerance}")
    return failures


def summarize(baseline_run: Path, candidate_run: Path, work_root: Path) -> dict:
    """Compare one baseline and one optimized run and return the gate report."""
    failures: list[str] = []
    baseline = _metrics(baseline_run, "baseline", failures)
    candidate = _metrics(candidate_run, "candidate", failures)
    baseline.update(_resources(work_root, baseline_run, "baseline", failures))
    candidate.update(_resources(work_root, candidate_run, "candidate", failures))
    failures.extend(compare(baseline["metrics"], candidate["metrics"]))
    base_resources = baseline["resources"] or {}
    candidate_resources = candidate["resources"] or {}
    wall = candidate_resources.get("wall_seconds")
    peak = candidate_resources.get("peak_owned_gpu_mib_sampled")
    base_wall = base_resources.get("wall_seconds")
    base_peak = base_resources.get("peak_owned_gpu_mib_sampled")
    if positive_number(wall) and positive_number(peak) and positive_number(base_wall) and positive_number(base_peak):
        faster = float(wall) <= float(base_wall)
        lower_peak = float(peak) < float(base_peak)
        if not faster and not lower_peak:
            failures.append(
                "resources did not improve: candidate wall "
                f"{float(wall):.3f}s vs {float(base_wall):.3f}s and peak {float(peak):.1f} MiB vs {float(base_peak):.1f} MiB"
            )
    return {"passed": not failures, "baseline": baseline, "candidate": candidate, "failures": failures}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = summarize(args.baseline.resolve(), args.candidate.resolve(), args.work_root.resolve())
    atomic_json(args.out.resolve(), report)
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
