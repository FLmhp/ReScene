import json
from pathlib import Path

from scripts import summarize_vggt_training_opt as summary

BASE = "golden-kitchen-12-fast-vggt-v1-base-s42-7000"
OPT = "golden-kitchen-12-fast-vggt-v1-opt-s42-7000"


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def make_run(
    root: Path,
    name: str,
    *,
    psnr: float = 26.0,
    ssim: float = 0.8,
    lpips: float = 0.3,
    registration: float = 1.0,
    step: int = 6999,
    scene: str = "golden-kitchen",
) -> Path:
    run = root / "runs" / name
    write_json(
        run / "metrics.json",
        {
            "photometric_step": step,
            "photometric_split": "val",
            "scene_id": scene,
            "psnr": psnr,
            "ssim": ssim,
            "lpips": lpips,
            "validation_registration_rate": registration,
        },
    )
    return run


def make_resources(
    root: Path,
    name: str,
    *,
    wall: float = 300.0,
    peak: float = 9000.0,
    valid: bool = True,
    samples: int = 120,
) -> None:
    write_json(
        root / "resources" / f"{name}.json",
        {
            "valid": valid,
            "gpu_samples": samples,
            "wall_seconds": wall,
            "peak_owned_gpu_mib_sampled": peak,
        },
    )


def test_non_inferior_and_faster_candidate_passes(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT, psnr=25.85, ssim=0.795, lpips=0.305)
    make_resources(tmp_path, BASE)
    make_resources(tmp_path, OPT, wall=240.0, peak=9300.0)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is True
    assert report["failures"] == []
    assert report["baseline"]["metrics"]["psnr"] == 26.0
    assert report["candidate"]["resources"]["wall_seconds"] == 240.0


def test_lower_peak_only_candidate_passes(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT)
    make_resources(tmp_path, BASE, wall=200.0, peak=9000.0)
    make_resources(tmp_path, OPT, wall=200.0, peak=8000.0)
    assert summary.summarize(baseline, candidate, tmp_path)["passed"] is True


def test_psnr_regression_beyond_tolerance_fails(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT, psnr=25.79)
    make_resources(tmp_path, BASE)
    make_resources(tmp_path, OPT, wall=240.0)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is False
    assert any(failure.startswith("psnr regressed") for failure in report["failures"])


def test_unfinished_baseline_step_fails(tmp_path):
    baseline = make_run(tmp_path, BASE, step=6998)
    candidate = make_run(tmp_path, OPT)
    make_resources(tmp_path, BASE)
    make_resources(tmp_path, OPT, wall=240.0)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is False
    assert any("photometric_step must be 6999" in failure for failure in report["failures"])


def test_missing_candidate_resource_record_fails(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT)
    make_resources(tmp_path, BASE)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is False
    assert any("resource record is missing" in failure for failure in report["failures"])


def test_slower_and_higher_peak_candidate_fails(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT)
    make_resources(tmp_path, BASE, wall=300.0, peak=9000.0)
    make_resources(tmp_path, OPT, wall=320.0, peak=9500.0)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is False
    assert any(failure.startswith("resources did not improve") for failure in report["failures"])


def test_invalid_resource_telemetry_fails(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT)
    make_resources(tmp_path, BASE)
    make_resources(tmp_path, OPT, wall=200.0, valid=False)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is False
    assert any("resources.valid must be true" in failure for failure in report["failures"])


def test_different_scene_and_quality_drops_fail(tmp_path):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT, ssim=0.788, lpips=0.312, scene="playground")
    make_resources(tmp_path, BASE)
    make_resources(tmp_path, OPT, wall=240.0)
    report = summary.summarize(baseline, candidate, tmp_path)
    assert report["passed"] is False
    failures = " | ".join(report["failures"])
    assert "scene_id differs" in failures
    assert "ssim regressed" in failures
    assert "lpips regressed" in failures


def test_main_writes_the_gate_and_returns_nonzero_on_failure(tmp_path, monkeypatch):
    baseline = make_run(tmp_path, BASE)
    candidate = make_run(tmp_path, OPT, psnr=25.0)
    make_resources(tmp_path, BASE)
    make_resources(tmp_path, OPT, wall=240.0)
    out = tmp_path / "training-opt-gate.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "summarize_vggt_training_opt.py",
            "--baseline",
            str(baseline),
            "--candidate",
            str(candidate),
            "--work-root",
            str(tmp_path),
            "--out",
            str(out),
        ],
    )
    assert summary.main() == 1
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert report["baseline"]["run"] == str(baseline.resolve())
