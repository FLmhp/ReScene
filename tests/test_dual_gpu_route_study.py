import hashlib
import json
import math
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from rescene.config import profile_config
from scripts import dual_gpu_route_study as study
from scripts.route_experiments_v3 import trial_config

COMMIT = "a" * 40
BATCH = "dual-route-20261129T000000Z-" + COMMIT[:12]
ENVIRONMENT = {
    "python": "3.11.9",
    "platform": "Linux-test",
    "source_tree_sha256": "1" * 64,
    "vendor_source_tree_sha256": {"vggt": "2" * 64},
    "vggt_checkpoint_sha256": "3" * 64,
    "vggsfm_tracker_sha256": "4" * 64,
    "dinov2_checkpoint_sha256": "5" * 64,
}


@pytest.fixture(autouse=True)
def isolate_archive(monkeypatch):
    monkeypatch.delenv("RESCENE_EXPERIMENT_ARCHIVE", raising=False)
    yield


def write_json(path: Path, value: object, *, allow_nan: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, allow_nan=allow_nan), encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def ply_bytes(points: int) -> bytes:
    """Return a minimal ASCII PLY header declaring the given vertex count."""
    return (
        "ply\n"
        "format ascii 1.0\n"
        f"element vertex {points}\n"
        "property float x\n"
        "property float y\n"
        "property float z\n"
        "end_header\n"
    ).encode("ascii")


def spz_bytes(points: int) -> bytes:
    """Return a minimal SPZ payload carrying a parseable point count."""
    return f"points={points}\n".encode("ascii")


def make_work(tmp_path: Path) -> Path:
    path = tmp_path / BATCH
    path.mkdir()
    write_json(path / "archive" / "environment-lock.json", dict(ENVIRONMENT))
    return path


def make_scene(directory: Path, count: int, validation: list[int]) -> dict:
    directory.mkdir(parents=True)
    for index in range(count):
        Image.new("RGB", (8, 8), (index, index // 2, 0)).save(directory / f"{index:03d}.png")
    names = sorted(path.name for path in directory.iterdir())
    hashes = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in names}
    return {
        "path": str(directory),
        "selected_sources": names,
        "source_sha256": hashes,
        "validation": {"sources": validation},
    }


def make_4090_fixtures(tmp_path: Path) -> tuple[dict, Path]:
    scenes = {
        "golden-kitchen": make_scene(tmp_path / "scenes" / "golden-kitchen", 12, [0, 4, 8]),
        "playground": make_scene(tmp_path / "scenes" / "playground", 12, [0, 5]),
    }
    fixtures = {"device": "4090", "source_commit": COMMIT, "eth3d_root": None, "scenes": scenes}
    path = tmp_path / "fixtures.json"
    write_json(path, fixtures)
    return fixtures, path


def expected_validation(fixtures: dict, scene: str) -> list[str]:
    context = study.scene_context(fixtures, scene, {})
    return list(context["validation_sources"])


def write_status(work: Path, plan_path: Path) -> None:
    entries = read_json(plan_path)
    names = [entry["name"] for entry in entries]
    write_json(
        work / "plan-status" / f"{plan_path.stem}.json",
        {"trials": dict.fromkeys(names, "valid")},
    )


def spec_for(work: Path, stage: str, name: str) -> dict:
    return read_json(study.spec_path(work, stage, name))


def write_peer_screen_gate(
    work: Path,
    local_device: str,
    *,
    passed: bool = True,
    recovery: bool = True,
) -> Path:
    peer = study.peer_device(local_device)
    cells = []
    for scene, seed in study.DEVICE_CELLS[peer]["screen"]:
        failure = {"level": 100, "reason": "ba_failure", "route": study.ROUTE_VGGT} if recovery and not cells else None
        cells.append(
            {
                "scene": scene,
                "seed": seed,
                "passed": True,
                "fast_failure": failure,
                "failures": [],
            }
        )
    gate = {
        "schema_version": 1,
        "batch": work.name,
        "stage": "screen",
        "device": peer,
        "source_commit": COMMIT,
        "environment_lock": {"sha256": "b" * 64},
        "cells": cells,
        "recovery_cells": [
            {
                "scene": cell["scene"],
                "seed": cell["seed"],
                "reference_route": study.ROUTE_BALANCED,
            }
            for cell in cells
            if cell["fast_failure"] is not None
        ],
        "recovery_observed": bool(recovery),
        "passed": passed,
    }
    path = study.peer_screen_gate_path(work, local_device)
    write_json(path, gate)
    return path


def write_trial(
    work: Path,
    fixtures: dict,
    spec: dict,
    *,
    metrics: dict | None = None,
    resources: dict | None = None,
    validation: dict | None = None,
    official: dict | None = None,
    failure_detail: str | None = None,
    environment: dict | None = None,
) -> Path:
    name = spec["candidate_id"]
    context = study.scene_context(fixtures, spec["scene_id"], {})
    run = work / "runs" / name
    run.mkdir(parents=True)
    config = study._trial_config(spec)
    if spec.get("frame_limit") is not None:
        config = replace(config, max_frames=min(config.max_frames, int(spec["frame_limit"])))
    write_json(run / "config.json", config.to_dict())
    identity = study._hash_text(study._identity_payload(spec, context))
    write_json(
        run / "benchmark.json",
        {
            "dataset_id": spec["dataset"],
            "scene_id": spec["scene_id"],
            "candidate_id": name,
            "group": spec["group"],
            "config_hash": identity,
            "repeat": 1,
        },
    )
    write_json(run / "environment.json", dict(environment or ENVIRONMENT))
    expected = expected_validation(fixtures, spec["scene_id"])
    selection = {
        "train_source_ids": [source for source in spec["selected_sources"] if source not in expected],
        "validation_source_ids": expected,
        "image_to_source_id": {source: source for source in spec["selected_sources"]},
    }
    write_json(run / "photometric_selection.json", selection)
    write_json(run / "photometric_split.json", selection)
    for stage, duration in (("preprocess", 10.0), ("geometry", 20.0), ("training", 30.0)):
        write_json(
            run / "stages" / f"{stage}.json",
            {"status": "success", "duration_seconds": duration},
        )
    write_json(
        run / "input_manifest.json",
        {
            "counts": {"selected": len(spec["selected_sources"])},
            "frames": [{"selected": True, "source_id": source} for source in spec["selected_sources"]],
        },
    )
    step = spec["steps"] - 1
    base_metrics = {
        "candidate_id": name,
        "scene_id": spec["scene_id"],
        "config_hash": identity,
        "psnr": 30.0,
        "ssim": 0.9,
        "lpips": 0.1,
        "registration_rate": 0.97,
        "validation_registered_frames": expected,
        "validation_registration_rate": 1.0,
        "photometric_step": step,
        "photometric_split": "val",
        "total_seconds": 100.0,
        "peak_vram_mb": 6_000.0,
        "degraded": None,
        "registered_images": len(spec["selected_sources"]),
        "point_fscore": 0.10,
        "point_accuracy": 0.11,
        "point_completeness": 0.12,
        "point_metric_method": "eth3d_official",
        "point_threshold": 0.02,
        "evaluation_point_cloud_frame": "colmap",
        "evaluation_artifact_to_reference": [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        "evaluation_point_cloud": str(run / "evaluation" / "aligned-reconstruction.ply"),
        "official_evaluator_sha256": "a" * 64,
    }
    if official is not None:
        base_metrics["point_fscore"] = official.get("point_fscore")
        base_metrics["point_accuracy"] = official.get("point_accuracy")
        base_metrics["point_completeness"] = official.get("point_completeness")
        base_metrics["evaluation_point_cloud_frame"] = "colmap"
        base_metrics["evaluation_artifact_to_reference"] = [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]
        base_metrics["evaluation_point_cloud"] = str(run / "evaluation" / "aligned-reconstruction.ply")
        (run / "evaluation").mkdir(parents=True, exist_ok=True)
        (run / "evaluation" / "aligned-reconstruction.ply").write_bytes(b"ply\n")
        write_json(run / "evaluation" / "official.json", official)
    base_metrics.update(metrics or {})
    write_json(run / "metrics.json", base_metrics)
    base_resources = {
        "valid": True,
        "spec_sha256": hashlib.sha256(
            (work / "specs" / spec["group"]["stage"] / f"{name}.json").read_bytes()
        ).hexdigest(),
        "gpu_samples": 10,
        "peak_owned_gpu_mib_sampled": 6_100,
        "wall_seconds": 90.0,
        "returncode": 0,
        "abort_reason": None,
        "trial_failure": None,
    }
    base_resources.update(resources or {})
    write_json(work / "resources" / f"{name}.json", base_resources)
    base_validation = {
        "valid": True,
        "final_step": step,
        "validation_sources": sorted(expected),
        "rendered_validation_sources": sorted(expected),
        "supported_validation_sources": sorted(expected),
        "ply_points": 10,
        "spz_points": 10,
    }
    base_validation.update(validation or {})
    write_json(run / "trial_validation.json", base_validation)
    write_json(run / "gsplat" / "run.json", {"ply_step": step, "eval_step": step})
    (run / "gsplat" / "ply").mkdir(parents=True)
    (run / "gsplat" / "ply" / f"point_cloud_{step}.ply").write_bytes(ply_bytes(10))
    (run / "scene.spz").write_bytes(spz_bytes(10))
    (run / "evaluation").mkdir(exist_ok=True)
    (run / "evaluation" / "aligned-reconstruction.ply").write_bytes(b"ply\n")
    evidence_ply = run / "gsplat" / "ply" / f"point_cloud_{step}.ply"
    base_metrics["evaluation_evidence"] = {
        "schema_version": 1,
        "artifacts": {
            "scene_spz_sha256": hashlib.sha256((run / "scene.spz").read_bytes()).hexdigest(),
            "final_ply_sha256": hashlib.sha256(evidence_ply.read_bytes()).hexdigest(),
            "dense_ply_sha256": None,
        },
        "fields": {},
    }
    write_json(run / "metrics.json", base_metrics)
    if failure_detail is not None:
        write_json(run / "trial_failure.json", {"reason": "algorithm", "detail": failure_detail})
        write_json(run / "stages" / "geometry.json", {"status": "failed", "error": failure_detail})
        base_resources["valid"] = False
        write_json(work / "resources" / f"{name}.json", base_resources)
        write_json(run / "trial_validation.json", {"valid": False, "reason": failure_detail})
    return run


def install_fake_spz(monkeypatch) -> dict[str, list[str]]:
    """Install a path-checking SPZ consumer that reads the real fixture files."""
    recorded = {"ply": [], "spz": []}

    class Splats:
        def __init__(self, num_points: int) -> None:
            self.num_points = num_points

    def load_splat_from_ply(path: str) -> Splats:
        recorded["ply"].append(path)
        data = Path(path).read_bytes()
        marker = b"element vertex "
        if not data.startswith(b"ply") or marker not in data:
            raise AssertionError(f"not a PLY file: {path}")
        return Splats(int(data.split(marker, 1)[1].split(b"\n", 1)[0]))

    def load_spz(path: str) -> Splats:
        recorded["spz"].append(path)
        text = Path(path).read_text(encoding="ascii")
        if not text.startswith("points="):
            raise AssertionError(f"not an SPZ file: {path}")
        return Splats(int(text.split("=", 1)[1]))

    monkeypatch.setitem(
        sys.modules,
        "spz",
        SimpleNamespace(
            load_splat_from_ply=load_splat_from_ply,
            load_spz=load_spz,
        ),
    )
    return recorded


def finish_wave(work: Path, fixtures: dict, plan_path: Path, *, metrics: dict | None = None) -> None:
    for entry in read_json(plan_path):
        spec = read_json(Path(entry["spec"]))
        write_trial(work, fixtures, spec, metrics=metrics)
    write_status(work, plan_path)


def finish_healthy_screen(work: Path, fixtures: dict) -> dict:
    first = study.plan(fixtures, work, "screen")
    finish_wave(work, fixtures, Path(first["plan"]))
    second = study.plan(fixtures, work, "screen")
    for entry in read_json(Path(second["plan"])):
        reference = "fast-vggt-v1" in entry["name"]
        write_trial(
            work,
            fixtures,
            spec_for(work, "screen", entry["name"]),
            metrics={
                "psnr": 30.0 if reference else 29.9,
                "ssim": 0.90 if reference else 0.895,
                "lpips": 0.10 if reference else 0.105,
                "registration_rate": 0.97 if reference else 0.96,
                "total_seconds": 1_000.0 if reference else 1_100.0,
            },
            resources={"wall_seconds": 1_100.0 if reference else 1_200.0},
        )
    write_status(work, Path(second["plan"]))
    return study.gate(fixtures, work, "screen")


def test_fixtures_reject_cross_device_envelopes(tmp_path):
    work = make_work(tmp_path)
    fixtures, path = make_4090_fixtures(tmp_path)
    fixtures["eth3d_root"] = str(tmp_path / "eth3d")
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="eth3d_root"):
        study.load_fixtures(path, work)
    fixtures["device"] = "a100"
    fixtures["eth3d_root"] = None
    fixtures["scenes"] = {"delivery_area": {}}
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="eth3d_root"):
        study.load_fixtures(path, work)
    fixtures["device"] = "h100"
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="device"):
        study.load_fixtures(path, work)


def test_trial_config_fast_backend_and_nonfast_rejection():
    base = trial_config({"profile": "fast", "scene": "x", "candidate_id": "c"})
    assert base == profile_config("fast")
    colmap = trial_config(
        {
            "profile": "fast",
            "scene": "x",
            "candidate_id": "c",
            "steps": 100,
            "fast_geometry_backend": "colmap",
        }
    )
    assert colmap.geometry_backend == "colmap"
    assert colmap.use_bundle_adjustment is True
    assert colmap.dense_reconstruction is False
    assert colmap.gsplat_steps == 100
    with pytest.raises(ValueError, match="only supported by the FAST"):
        trial_config({"profile": "balanced", "fast_geometry_backend": "colmap"})
    with pytest.raises(ValueError):
        trial_config({"profile": "fast", "fast_geometry_backend": "mv"})


def test_plan_emits_main_pair_and_reuses_an_open_wave(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    result = study.plan(loaded, work, "screen")
    plan_path = Path(result["plan"])
    assert result["wave"] == 1
    entries = read_json(plan_path)
    assert [entry["name"] for entry in entries] == [
        "golden-kitchen-12-fast-vggt-v1-s42-100",
        "golden-kitchen-12-fast-colmap-sparse-v1-s42-100",
        "playground-12-fast-vggt-v1-s42-100",
        "playground-12-fast-colmap-sparse-v1-s42-100",
    ]
    assert all(entry["profile"] == "fast" and entry["repeat"] == 1 for entry in entries)
    assert all(entry["expected_write_bytes"] == 5 * 1024**3 for entry in entries)
    assert all(entry["wall_estimate_seconds"] == 600 for entry in entries)
    before = plan_path.read_bytes()
    again = study.plan(loaded, work, "screen")
    assert again["reused"] is True and again["plan"] == str(plan_path)
    assert plan_path.read_bytes() == before
    for entry in entries:
        spec = spec_for(work, "screen", entry["name"])
        assert spec["retain_frozen_sources"] is True
        assert spec["allow_missing_validation"] is False
        assert spec["keep_artifacts"] is True
        assert spec["frame_limit"] == 12
    colmap = spec_for(work, "screen", "golden-kitchen-12-fast-colmap-sparse-v1-s42-100")
    assert colmap["fast_geometry_backend"] == "colmap"
    vggt = spec_for(work, "screen", "golden-kitchen-12-fast-vggt-v1-s42-100")
    assert vggt["fast_geometry_backend"] == "vggt"


def test_plan_advances_to_qualified_7000_pair(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    finish_wave(work, loaded, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    assert second["wave"] == 2
    entries = read_json(Path(second["plan"]))
    assert [entry["name"] for entry in entries] == [
        "golden-kitchen-12-fast-vggt-v1-s42-7000",
        "golden-kitchen-12-fast-colmap-sparse-v1-s42-7000",
        "playground-12-fast-vggt-v1-s42-7000",
        "playground-12-fast-colmap-sparse-v1-s42-7000",
    ]
    assert all(entry["wall_estimate_seconds"] == 2_400 for entry in entries)


def test_plan_uses_balanced_only_after_a_real_fast_failure(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    for entry in read_json(Path(first["plan"])):
        spec = spec_for(work, "screen", entry["name"])
        if "fast-vggt-v1" in entry["name"]:
            write_trial(work, loaded, spec, failure_detail="No reconstruction can be built with BA")
        else:
            write_trial(work, loaded, spec)
    write_status(work, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    assert second["wave"] == 2
    assert [entry["name"] for entry in read_json(Path(second["plan"]))] == [
        "golden-kitchen-12-balanced-vggt-reference-v1-s42-100",
        "playground-12-balanced-vggt-reference-v1-s42-100",
    ]
    for entry in read_json(Path(second["plan"])):
        write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
    write_status(work, Path(second["plan"]))
    third = study.plan(loaded, work, "screen")
    assert third["wave"] == 3
    assert [entry["name"] for entry in read_json(Path(third["plan"]))] == [
        "golden-kitchen-12-fast-colmap-sparse-v1-s42-7000",
        "golden-kitchen-12-balanced-vggt-reference-v1-s42-7000",
        "playground-12-fast-colmap-sparse-v1-s42-7000",
        "playground-12-balanced-vggt-reference-v1-s42-7000",
    ]


def test_plan_does_not_reference_a_missing_fast_result(tmp_path, monkeypatch):
    install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    for entry in read_json(Path(first["plan"])):
        if "fast-colmap-sparse-v1" in entry["name"]:
            write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
    write_status(work, Path(first["plan"]))
    result = study.plan(loaded, work, "screen")
    assert result["plan"] is None
    gate = study.gate(loaded, work, "screen")
    assert gate["passed"] is False
    assert any("candidate_100" in failure or "reference" in failure for failure in gate["failures"])


def test_plan_late_balanced_reference_after_fast_7000_failure(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    finish_wave(work, loaded, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    for entry in read_json(Path(second["plan"])):
        spec = spec_for(work, "screen", entry["name"])
        if "fast-vggt-v1" in entry["name"]:
            write_trial(work, loaded, spec, failure_detail="No reconstruction can be built with BA")
        else:
            write_trial(work, loaded, spec)
    write_status(work, Path(second["plan"]))
    third = study.plan(loaded, work, "screen")
    assert third["wave"] == 3
    assert [entry["name"] for entry in read_json(Path(third["plan"]))] == [
        "golden-kitchen-12-balanced-vggt-reference-v1-s42-100",
        "playground-12-balanced-vggt-reference-v1-s42-100",
    ]
    for entry in read_json(Path(third["plan"])):
        write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
    write_status(work, Path(third["plan"]))
    fourth = study.plan(loaded, work, "screen")
    assert fourth["wave"] == 4
    assert [entry["name"] for entry in read_json(Path(fourth["plan"]))] == [
        "golden-kitchen-12-balanced-vggt-reference-v1-s42-7000",
        "playground-12-balanced-vggt-reference-v1-s42-7000",
    ]


def test_gate_accepts_a_healthy_4090_matrix_and_confirms(tmp_path, monkeypatch):
    install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    finish_wave(work, loaded, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    for entry in read_json(Path(second["plan"])):
        reference = "fast-vggt-v1" in entry["name"]
        write_trial(
            work,
            loaded,
            spec_for(work, "screen", entry["name"]),
            metrics={
                "psnr": 30.0 if reference else 29.9,
                "ssim": 0.90 if reference else 0.895,
                "lpips": 0.10 if reference else 0.105,
                "registration_rate": 0.97 if reference else 0.96,
                "total_seconds": 1_000.0 if reference else 1_100.0,
            },
            resources={"wall_seconds": 1_100.0 if reference else 1_200.0},
        )
    write_status(work, Path(second["plan"]))
    gate = study.gate(loaded, work, "screen")
    assert gate["passed"] is True, gate["failures"]
    assert len(gate["cells"]) == 2
    assert all(cell["passed"] for cell in gate["cells"])
    assert gate["recovery_observed"] is False
    assert gate["production_expansion_requires_combined_recovery"] is True
    assert gate["stage_timings"]["geometry"] == {
        "samples": 8,
        "p50_seconds": 20.0,
        "min_seconds": 20.0,
        "max_seconds": 20.0,
        "range_seconds": [20.0, 20.0],
    }
    write_peer_screen_gate(work, "4090", recovery=True)
    confirm = study.plan(loaded, work, "confirm")
    assert confirm["wave"] == 1
    assert confirm["trials"]
    assert len(read_json(Path(confirm["plan"]))) == 8


def test_gate_reloads_written_splat_files_and_rejects_a_true_mismatch(tmp_path, monkeypatch):
    recorded = install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    assert finish_healthy_screen(work, loaded)["passed"] is True

    expected_spz = set()
    expected_ply = set()
    for plan_path in study.wave_files(work, "screen"):
        for entry in read_json(plan_path):
            run = work / "runs" / entry["name"]
            step = spec_for(work, "screen", entry["name"])["steps"] - 1
            expected_spz.add(str(run / "scene.spz"))
            expected_ply.add(str(run / "gsplat" / "ply" / f"point_cloud_{step}.ply"))
    assert set(recorded["spz"]) == expected_spz
    assert set(recorded["ply"]) == expected_ply
    assert all(Path(path).is_file() for path in recorded["spz"] + recorded["ply"])

    target = work / "runs" / "golden-kitchen-12-fast-colmap-sparse-v1-s42-7000"
    (target / "scene.spz").write_bytes(spz_bytes(9))
    rejected = study.gate(loaded, work, "screen")
    assert rejected["passed"] is False
    assert any(failure.endswith("splat_points_mismatch") for failure in rejected["failures"])


def test_gate_rejects_telemetry_validation_environment_and_timing_defects(tmp_path, monkeypatch):
    install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    finish_wave(work, loaded, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    for entry in read_json(Path(second["plan"])):
        write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
    write_status(work, Path(second["plan"]))
    assert study.gate(loaded, work, "screen")["passed"] is True
    target = "golden-kitchen-12-fast-colmap-sparse-v1-s42-7000"
    resource_path = work / "resources" / f"{target}.json"
    validation_path = work / "runs" / target / "trial_validation.json"
    environment_path = work / "runs" / target / "environment.json"
    original_resources = read_json(resource_path)
    original_validation = read_json(validation_path)
    original_environment = read_json(environment_path)
    resources = dict(original_resources)
    resources["gpu_samples"] = 0
    write_json(resource_path, resources)
    result = study.gate(loaded, work, "screen")
    assert result["passed"] is False
    assert any("gpu_samples_missing" in failure for failure in result["failures"])
    write_json(resource_path, original_resources)
    validation = dict(original_validation)
    validation["supported_validation_sources"] = validation["supported_validation_sources"][:-1]
    write_json(validation_path, validation)
    result = study.gate(loaded, work, "screen")
    assert result["passed"] is False
    assert any("validation_supported_validation_sources" in failure for failure in result["failures"])
    write_json(validation_path, original_validation)
    environment = dict(original_environment)
    environment["source_tree_sha256"] = "f" * 64
    write_json(environment_path, environment)
    result = study.gate(loaded, work, "screen")
    assert result["passed"] is False
    assert any("environment_mismatch" in failure for failure in result["failures"])
    write_json(environment_path, original_environment)
    resources = dict(original_resources)
    resources["wall_seconds"] = float("inf")
    write_json(resource_path, resources, allow_nan=True)
    result = study.gate(loaded, work, "screen")
    assert result["passed"] is False
    assert any("wall_seconds_invalid" in failure for failure in result["failures"])
    write_json(resource_path, original_resources)
    assert study.gate(loaded, work, "screen")["passed"] is True


def test_gate_recovers_fast_only_with_a_healthy_balanced_reference(tmp_path, monkeypatch):
    install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    for entry in read_json(Path(first["plan"])):
        spec = spec_for(work, "screen", entry["name"])
        if "fast-vggt-v1" in entry["name"]:
            write_trial(work, loaded, spec, failure_detail="No reconstruction can be built with BA")
        else:
            write_trial(work, loaded, spec)
    write_status(work, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    for entry in read_json(Path(second["plan"])):
        write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
    write_status(work, Path(second["plan"]))
    third = study.plan(loaded, work, "screen")
    for entry in read_json(Path(third["plan"])):
        reference = "balanced-vggt-reference-v1" in entry["name"]
        write_trial(
            work,
            loaded,
            spec_for(work, "screen", entry["name"]),
            metrics={
                "psnr": 30.0 if reference else 29.9,
                "ssim": 0.90 if reference else 0.895,
                "lpips": 0.10 if reference else 0.105,
                "registration_rate": 0.97 if reference else 0.96,
                "total_seconds": 1_000.0 if reference else 1_100.0,
            },
            resources={"wall_seconds": 1_100.0 if reference else 1_200.0},
        )
    write_status(work, Path(third["plan"]))
    gate = study.gate(loaded, work, "screen")
    assert gate["passed"] is True, gate["failures"]
    assert gate["recovery_observed"] is True
    assert {entry["scene"] for entry in gate["recovery_cells"]} == {"golden-kitchen", "playground"}


def test_gate_rejects_confirm_without_the_screen_gate(tmp_path, monkeypatch):
    install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    with pytest.raises(FileNotFoundError):
        study.plan(loaded, work, "confirm")
    gate = study.gate(loaded, work, "confirm")
    assert gate["passed"] is False
    assert "screen_gate_missing" in gate["failures"]


def test_duration_summary_reports_median_and_range():
    assert study._duration_summary([30.0, 10.0, 20.0]) == {
        "samples": 3,
        "p50_seconds": 20.0,
        "min_seconds": 10.0,
        "max_seconds": 30.0,
        "range_seconds": [10.0, 30.0],
    }


def test_confirm_requires_peer_gate_and_combined_recovery(tmp_path, monkeypatch):
    install_fake_spz(monkeypatch)
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    assert finish_healthy_screen(work, loaded)["passed"] is True

    peer_path = study.peer_screen_gate_path(work, "4090")
    assert peer_path.name == "route-gate-screen-a100.json"
    with pytest.raises(FileNotFoundError, match="route-gate-screen-a100.json"):
        study.plan(loaded, work, "confirm")
    gate = study.gate(loaded, work, "confirm")
    assert gate["passed"] is False
    assert "screen_gate_peer_missing" in gate["failures"]
    assert "screen_recovery_missing" in gate["failures"]

    write_peer_screen_gate(work, "4090", recovery=False)
    with pytest.raises(ValueError, match="recovery"):
        study.plan(loaded, work, "confirm")
    gate = study.gate(loaded, work, "confirm")
    assert gate["passed"] is False
    assert "screen_recovery_missing" in gate["failures"]

    write_peer_screen_gate(work, "4090", recovery=True)
    confirm = study.plan(loaded, work, "confirm")
    assert confirm["wave"] == 1
    assert len(read_json(Path(confirm["plan"]))) == 8


def make_a100_origin_assets(tmp_path: Path) -> tuple[dict, list[str], dict, Path, dict]:
    eth3d = tmp_path / "eth3d"
    scene = "delivery_area"
    ready = eth3d / "ready" / scene
    ready.mkdir(parents=True)
    selected = [f"source-{index:03d}.png" for index in range(80)]
    hashes = dict.fromkeys(selected, "1" * 64)
    origins = {source: {"path": f"cameras/{index:03d}.png"} for index, source in enumerate(selected)}
    origins.update({f"extra-{index:03d}.png": {"path": f"extra/{index:03d}.png"} for index in range(170)})
    frozen = {
        "subsets": {
            "80": {
                "selected_sources": selected,
                "source_sha256": hashes,
                "validation": {"sources": [0, 1]},
            }
        },
        "selected_source_origins": origins,
    }
    write_json(ready / "frozen.json", frozen)
    model = eth3d / "reference" / scene / "rig_calibration_undistorted"
    model.mkdir(parents=True)
    lines = []
    for index, source in enumerate(selected):
        center_x = float(index % 10)
        center_y = float(index // 10)
        center_z = float(index // 40)
        lines.append(f"{index + 1} 1 0 0 0 {-center_x} {-center_y} {-center_z} 1 {origins[source]['path']}")
        lines.append("")
    (model / "images.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    ground_truth = eth3d / "reference" / scene / "rig_scan_eval" / "scan_alignment.mlp"
    ground_truth.parent.mkdir(parents=True)
    ground_truth.write_bytes(b"mlp")
    evaluator = eth3d / "evaluator"
    evaluator.write_bytes(b"evaluator")
    fixtures = {
        "device": "a100",
        "source_commit": COMMIT,
        "eth3d_root": str(eth3d),
        "scenes": {},
        "official": {"evaluator": str(evaluator)},
    }
    return fixtures, selected, hashes, ready / "frozen.json", frozen


def test_a100_frozen_origins_allow_full_manifest_superset(tmp_path):
    fixtures, selected, hashes, frozen_path, frozen = make_a100_origin_assets(tmp_path)
    assets = study._a100_scene_assets(fixtures, "delivery_area", selected, hashes, [0, 1])
    assert len(frozen["selected_source_origins"]) == 250
    assert set(assets["origins"]) == set(selected)
    assert len(assets["origins"]) == 80
    assert len(assets["poses"]) == 80
    assert assets["controls"]["passed"] is True

    invalid = json.loads(json.dumps(frozen))
    del invalid["selected_source_origins"][selected[0]]
    write_json(frozen_path, invalid)
    with pytest.raises(ValueError, match="must map every selected source"):
        study._a100_scene_assets(fixtures, "delivery_area", selected, hashes, [0, 1])

    missing_target = json.loads(json.dumps(frozen))
    missing_target["selected_source_origins"][selected[0]]["path"] = "missing/target.png"
    write_json(frozen_path, missing_target)
    with pytest.raises(ValueError, match="missing frozen origins"):
        study._a100_scene_assets(fixtures, "delivery_area", selected, hashes, [0, 1])


def test_a100_duplicate_origin_paths_are_rejected(tmp_path):
    eth3d = tmp_path / "eth3d"
    scene = "delivery_area"
    ready = eth3d / "ready" / scene
    ready.mkdir(parents=True)
    selected = ["0.png", "1.png"]
    hashes = dict.fromkeys(selected, "1" * 64)
    write_json(
        ready / "frozen.json",
        {
            "subsets": {
                "80": {
                    "selected_sources": selected,
                    "source_sha256": hashes,
                    "validation": {"sources": [0]},
                }
            },
            "selected_source_origins": {
                "0.png": {"path": "camera00/0.png"},
                "1.png": {"path": "camera00/0.png"},
            },
        },
    )
    fixtures = {"device": "a100", "source_commit": COMMIT, "eth3d_root": str(eth3d), "scenes": {}}
    with pytest.raises(ValueError, match="duplicate frozen origin"):
        study._a100_scene_assets(fixtures, scene, selected, hashes, [0])


def test_sim3_controls_recover_a_known_transform_and_reject_degenerate_geometry():
    poses = {
        "a": ((0.0, 0.0, 0.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        "b": ((1.0, 0.0, 0.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        "c": ((0.0, 1.0, 0.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        "d": ((0.0, 0.0, 1.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
    }
    result = study.sim3_controls(poses)
    assert result["passed"] is True
    assert math.isclose(result["control_scale"], 1.7, rel_tol=1e-9)
    assert math.isclose(result["expected_recovered_scale"], 1.0 / 1.7, rel_tol=1e-9)
    assert math.isclose(result["recovered_scale"], 1.0 / 1.7, rel_tol=1e-9)
    collinear = {
        "a": ((0.0, 0.0, 0.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        "b": ((1.0, 0.0, 0.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        "c": ((2.0, 0.0, 0.0), [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
    }
    with pytest.raises(ValueError):
        study.sim3_controls(collinear)


def test_official_evidence_requires_frozen_evaluator_and_f1(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    write_json(run / "config.json", {"gsplat_steps": 7_000})
    write_json(run / "gsplat" / "run.json", {"ply_step": 6_999, "eval_step": 6_999})
    ply = run / "gsplat" / "ply" / "point_cloud_6999.ply"
    ply.parent.mkdir(parents=True)
    ply.write_bytes(b"ply\n")
    (run / "scene.spz").write_bytes(b"spz")
    assets = {
        "evaluator": "/evaluator",
        "evaluator_sha256": "a" * 64,
        "reference_model": "/reference",
        "reference_model_digest": {"files": {"images.txt": "b" * 64}, "combined_sha256": "c" * 64},
        "ground_truth_mlp": "/scan.mlp",
        "ground_truth_mlp_sha256": "d" * 64,
    }
    spec = {"official_assets": assets}
    official = {
        "available": True,
        "point_metric_method": "eth3d_official",
        "threshold": 0.02,
        "official_evaluator_sha256": "e" * 64,
        "ground_truth_mlp_sha256": "d" * 64,
        "reference_model_digest": {"files": {"images.txt": "b" * 64}, "combined_sha256": "c" * 64},
        "posed": {
            "evaluation_registered_images": 10,
            "pose_ate": 0.1,
            "pose_rotation_error": 1.0,
        },
        "point_fscore": None,
    }
    write_json(run / "evaluation" / "official.json", official)
    metrics = {"registered_images": 10}
    failures = study._official_failures(run, metrics, spec)
    assert "official_evaluator_identity" in failures
    assert "official_f1" in failures


def test_environment_lock_change_blocks_the_next_wave(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    finish_wave(work, loaded, Path(first["plan"]))
    lock_path = work / "archive" / "environment-lock.json"
    changed = dict(ENVIRONMENT)
    changed["source_tree_sha256"] = "9" * 64
    write_json(lock_path, changed)
    with pytest.raises(ValueError, match="Environment lock changed"):
        study.plan(loaded, work, "screen")


def write_classifier_trial(
    tmp_path: Path,
    *,
    geometry_status: str,
    geometry_log: str,
    geometry_error: str | None = None,
    training_status: str | None = "failed",
    training_log: str = "",
    abort_reason: str | None = None,
) -> tuple[Path, dict, dict, dict]:
    """Write the minimal run evidence consumed by classify_failure."""
    run = tmp_path / "run"
    geometry = {"status": geometry_status, "backend": "colmap"}
    if geometry_error is not None:
        geometry["error"] = geometry_error
    write_json(run / "stages" / "geometry.json", geometry)
    (run / "logs").mkdir(parents=True, exist_ok=True)
    (run / "logs" / "geometry.log").write_text(geometry_log, encoding="utf-8")
    if training_status is not None:
        write_json(
            run / "stages" / "training.json",
            {"status": training_status, "error": "BackendError(1): training failed"},
        )
    if training_log:
        (run / "logs" / "training.log").write_text(training_log, encoding="utf-8")
    write_json(run / "trial_failure.json", {"reason": "algorithm", "detail": "BackendError(1): training failed"})
    resources = {"valid": False, "abort_reason": abort_reason, "trial_failure": "algorithm"}
    failure = {"reason": "algorithm", "detail": "BackendError(1): training failed"}
    return run, resources, failure, {"valid": False}


def test_classify_prefers_explicit_missing_validation_over_successful_geometry_warning(tmp_path):
    run, resources, failure, validation = write_classifier_trial(
        tmp_path,
        geometry_status="success",
        geometry_log="[COLMAP] No good initial image pair\n[COLMAP] bad initial pair\n",
        training_log=(
            "Traceback (most recent call last):\n"
            "ValueError: Selected validation sources are missing from registered images\n"
        ),
    )
    assert study.classify_failure(run, resources, failure, validation) == {
        "kind": "algorithm",
        "reason": "frozen_views_missing",
    }


def test_classify_keeps_a_genuine_geometry_initial_pair_failure(tmp_path):
    run, resources, failure, validation = write_classifier_trial(
        tmp_path,
        geometry_status="failed",
        geometry_log="[COLMAP] No good initial image pair\n[COLMAP] bad initial pair\n",
        geometry_error="No good initial image pair",
        training_status=None,
    )
    assert study.classify_failure(run, resources, failure, validation) == {
        "kind": "algorithm",
        "reason": "no_good_initial_image_pair",
    }


def test_classify_oom_precedes_missing_validation_attribution(tmp_path):
    run, resources, failure, validation = write_classifier_trial(
        tmp_path,
        geometry_status="success",
        geometry_log="[COLMAP] No good initial image pair\n",
        training_log=(
            "torch.OutOfMemoryError: CUDA out of memory\n"
            "ValueError: Selected validation sources are missing from registered images\n"
        ),
        abort_reason="CUDA out of memory",
    )
    assert study.classify_failure(run, resources, failure, validation) == {
        "kind": "execution",
        "reason": "oom",
    }


def test_classify_does_not_attribute_successful_geometry_warning_to_unknown_failure(tmp_path):
    run, resources, failure, validation = write_classifier_trial(
        tmp_path,
        geometry_status="success",
        geometry_log="[COLMAP] No good initial image pair\n",
        training_log="RuntimeError: unexpected trainer state\n",
    )
    assert study.classify_failure(run, resources, failure, validation) == {
        "kind": "execution",
        "reason": "unclassified",
    }


def mark_training_failure(work: Path, run: Path, message: str, *, abort_reason: str | None = None) -> None:
    """Turn a healthy trial run into a terminal training failure."""
    write_json(run / "stages" / "training.json", {"status": "failed", "error": "BackendError(1): training failed"})
    (run / "logs").mkdir(exist_ok=True)
    (run / "logs" / "geometry.log").write_text("[COLMAP] No good initial image pair\n", encoding="utf-8")
    (run / "logs" / "training.log").write_text(message, encoding="utf-8")
    write_json(run / "trial_failure.json", {"reason": "algorithm", "detail": "BackendError(1): training failed"})
    resource_path = work / "resources" / f"{run.name}.json"
    resources = read_json(resource_path)
    resources["valid"] = False
    resources["abort_reason"] = abort_reason
    resources["trial_failure"] = None if abort_reason else "algorithm"
    write_json(resource_path, resources)
    write_json(run / "trial_validation.json", {"valid": False, "reason": "BackendError(1): training failed"})


def test_plan_uses_balanced_for_terminal_missing_validation_failure(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    for entry in read_json(Path(first["plan"])):
        run = write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
        if "fast-vggt-v1" in entry["name"]:
            mark_training_failure(
                work,
                run,
                "ValueError: Selected validation sources are missing from registered images\n",
            )
    write_status(work, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    assert second["wave"] == 2
    assert [entry["name"] for entry in read_json(Path(second["plan"]))] == [
        "golden-kitchen-12-balanced-vggt-reference-v1-s42-100",
        "playground-12-balanced-vggt-reference-v1-s42-100",
    ]


def test_plan_does_not_use_balanced_after_oom_missing_validation_failure(tmp_path):
    fixtures, fixture_path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    loaded = study.load_fixtures(fixture_path, work)
    first = study.plan(loaded, work, "screen")
    for entry in read_json(Path(first["plan"])):
        run = write_trial(work, loaded, spec_for(work, "screen", entry["name"]))
        if "fast-vggt-v1" in entry["name"]:
            mark_training_failure(
                work,
                run,
                "ValueError: Selected validation sources are missing from registered images\n",
                abort_reason="CUDA out of memory",
            )
    write_status(work, Path(first["plan"]))
    second = study.plan(loaded, work, "screen")
    assert second["plan"] is None
    assert second["trials"] == []


def test_route_overrides_reach_only_the_named_route(tmp_path):
    fixtures, path = make_4090_fixtures(tmp_path)
    work = make_work(tmp_path)
    fixtures["route_overrides"] = {study.ROUTE_COLMAP: {"colmap_mapper": "global"}}
    write_json(path, fixtures)
    loaded = study.load_fixtures(path, work)
    lock = study.environment_lock(work)
    context = study.scene_context(loaded, "golden-kitchen")
    candidate = study.build_spec(loaded, work, "screen", "golden-kitchen", 42, study.ROUTE_COLMAP, 100, context, lock)
    control = study.build_spec(loaded, work, "screen", "golden-kitchen", 42, study.ROUTE_VGGT, 100, context, lock)
    assert candidate["overrides"] == {"colmap_mapper": "global"}
    assert control["overrides"] == {}
    assert trial_config(candidate).colmap_mapper == "global"
    assert trial_config(control).colmap_mapper == "incremental"
    assert candidate["selected_sources"] == control["selected_sources"]


def test_fixtures_reject_invalid_route_overrides(tmp_path):
    work = make_work(tmp_path)
    fixtures, path = make_4090_fixtures(tmp_path)
    fixtures["route_overrides"] = {"fast-colmap-global-v1": {"colmap_mapper": "global"}}
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="Unsupported route in route_overrides"):
        study.load_fixtures(path, work)
    fixtures["route_overrides"] = {study.ROUTE_COLMAP: ["colmap_mapper"]}
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="route_overrides for fast-colmap-sparse-v1 must be a mapping"):
        study.load_fixtures(path, work)
    fixtures["route_overrides"] = []
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="route_overrides must be a mapping"):
        study.load_fixtures(path, work)


def test_fixtures_only_accept_a_frozen_root_on_a100(tmp_path):
    work = make_work(tmp_path)
    fixtures, path = make_4090_fixtures(tmp_path)
    fixtures["frozen_root"] = str(tmp_path)
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="Only A100 fixtures may set frozen_root"):
        study.load_fixtures(path, work)
    fixtures, _selected, _hashes, frozen_path, _frozen = make_a100_origin_assets(tmp_path)
    fixtures["scenes"] = {"delivery_area": {}}
    fixtures["frozen_root"] = str(tmp_path / "missing-frozen")
    write_json(path, fixtures)
    with pytest.raises(ValueError, match="frozen_root must be an existing directory"):
        study.load_fixtures(path, work)
    fixtures["frozen_root"] = str(frozen_path.parent)
    write_json(path, fixtures)
    assert study.load_fixtures(path, work)["frozen_root"] == str(frozen_path.parent)


def test_a100_custom_frozen_root_supplies_the_window(tmp_path):
    fixtures, selected, hashes, frozen_path, frozen = make_a100_origin_assets(tmp_path)
    scene = "delivery_area"
    batch_root = tmp_path / "batch-frozen" / "eth3d-ready"
    batch = json.loads(json.dumps(frozen))
    batch["subsets"]["80"]["validation"] = {"sources": [0, 1, 2]}
    batch["subsets"]["80"]["scene"] = str(tmp_path / "inputs" / scene)
    write_json(batch_root / scene / "frozen.json", batch)
    fixtures["frozen_root"] = str(batch_root)
    assets = study._a100_scene_assets(fixtures, scene, selected, hashes, [0, 1, 2])
    assert set(assets["origins"]) == set(selected)
    assert len(assets["poses"]) == 80
    assert assets["controls"]["passed"] is True
    default = {key: value for key, value in fixtures.items() if key != "frozen_root"}
    with pytest.raises(ValueError, match="validation indexes differ"):
        study._a100_scene_assets(default, scene, selected, hashes, [0, 1, 2])
    with pytest.raises(ValueError, match="source_sha256 differs"):
        study._a100_scene_assets(fixtures, scene, selected, {**hashes, selected[0]: "9" * 64}, [0, 1, 2])
    assert frozen_path == tmp_path / "eth3d" / "ready" / scene / "frozen.json"


def test_a100_missing_eighty_subset_names_scene_and_key(tmp_path):
    fixtures, selected, hashes, _frozen_path, frozen = make_a100_origin_assets(tmp_path)
    batch_root = tmp_path / "batch-frozen" / "eth3d-ready"
    batch = json.loads(json.dumps(frozen))
    del batch["subsets"]["80"]
    write_json(batch_root / "delivery_area" / "frozen.json", batch)
    fixtures["frozen_root"] = str(batch_root)
    with pytest.raises(ValueError, match=r"delivery_area: frozen.json has no subsets\['80'\]"):
        study._a100_scene_assets(fixtures, "delivery_area", selected, hashes, [0, 1])
