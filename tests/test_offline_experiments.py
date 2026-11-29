import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

from rescene.colmap_runner import run
from scripts import a100_large_study as study
from scripts import supervise_route_experiments as supervisor
from scripts.export_experimental_geometry import export_geometry, reprojection_errors
from scripts.freeze_manyview import freeze
from scripts.mvdust3r_infer import (
    coverage_stats,
    crop_geometry,
    image_root,
    load_mvdust3r_model,
    mvd_plus_model_kwargs,
    reprojection_consistent_subset,
    scale_matrix,
    seed_everything,
    solve_pnp_ransac,
)
from scripts.route_experiments_v3 import archive_trial, frozen_inputs, summarize, validation_sources, verify_selection


def test_frozen_inputs_and_validation_reject_changed_or_dropped_sources(tmp_path):
    (tmp_path / "00.jpg").write_bytes(b"fixture")
    hashes = frozen_inputs({}, tmp_path)
    with pytest.raises(ValueError, match="unique"):
        validation_sources(tmp_path, {"sources": [0, 0]})
    (tmp_path / "00.jpg").write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        frozen_inputs({"source_sha256": hashes}, tmp_path)
    with pytest.raises(ValueError, match="selected sources"):
        verify_selection(
            {"selected_sources": ["a", "b", "c"]},
            {"train_source_ids": ["b"], "validation_source_ids": ["a"]},
            {"a"},
        )


def test_supervisor_enforces_budget_and_continues_after_model_failure(tmp_path, monkeypatch):
    gib = 1024**3
    trial = {"profile": "quality", "expected_write_bytes": 10 * gib, "wall_estimate_seconds": 30}
    assert supervisor.trial_requirement(trial, None, 12 * gib, 10) == "insufficient_disk"
    assert supervisor.trial_requirement(trial, 40, 13 * gib, 10) == "insufficient_time"
    assert supervisor.trial_requirement(trial, 41, 13 * gib, 10) is None
    with monkeypatch.context() as isolated:
        isolated.setenv("RESCENE_EXPERIMENT_ARCHIVE", str(tmp_path / "archive"))
        with pytest.raises(RuntimeError, match="mounted /root/autodl-fs"):
            supervisor.require_archive_mount()
    (tmp_path / "plan-status").mkdir()
    monkeypatch.setattr(supervisor, "RUNS", tmp_path)
    monkeypatch.setattr(supervisor, "free_bytes", lambda: 20 * gib)
    monitor = Mock(side_effect=[{"valid": False, "trial_failure": "algorithm"}, {"valid": True}])
    monkeypatch.setattr(supervisor, "monitor", monitor)
    plan = [{**trial, "name": name, "spec": "specs/test.json"} for name in ("r1", "r2")]
    assert supervisor.locked(plan) == 1 and monitor.call_count == 2
    status = json.loads((tmp_path / "plan-status" / "specs-r1.json").read_text())
    assert status["trials"]["r2"] == "valid"


def test_monitor_signals_only_the_trial_on_deadline(tmp_path, monkeypatch):
    spec = tmp_path / "trial.json"
    spec.write_text("{}")
    (tmp_path / "resources").mkdir()
    monkeypatch.setattr(supervisor, "RUNS", tmp_path)
    monkeypatch.setattr(supervisor, "ROOT", tmp_path)
    proc = Mock(pid=12345, returncode=-15)
    proc.poll.side_effect = [None, -15]
    proc.wait.return_value = -15
    monkeypatch.setattr(supervisor.subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(supervisor, "gpu_processes", lambda: {})
    monkeypatch.setattr(supervisor, "environment", dict)
    terminate = Mock()
    monkeypatch.setattr(supervisor, "stop_trial", terminate)
    result = supervisor.monitor({"name": "test", "profile": "fast", "spec": spec, "repeat": 1}, deadline=0)
    terminate.assert_called_once_with(proc, 12345)
    assert not result["valid"] and result["abort_reason"] == "batch deadline reached"


def test_stop_trial_checks_group_after_leader_exit_and_escalates(monkeypatch):
    calls = []
    probes = iter([True, True, True, False])

    def killpg(pgid, sig):
        calls.append((pgid, sig))
        if sig == 0 and not next(probes):
            raise ProcessLookupError

    clock = iter([0, 11, 11, 12])
    monkeypatch.setattr(supervisor, "os", SimpleNamespace(name="posix", killpg=killpg))
    monkeypatch.setattr(supervisor, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    monkeypatch.setattr(supervisor.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(supervisor.time, "sleep", lambda _: None)
    supervisor.stop_trial(Mock(pid=123, poll=Mock(return_value=0)), 123)
    assert (123, supervisor.signal.SIGTERM) in calls
    assert (123, supervisor.signal.SIGKILL) in calls
    assert all(pgid == 123 for pgid, _ in calls)
    with pytest.raises(RuntimeError, match="ownership"):
        supervisor.stop_trial(Mock(pid=123), None)


def test_monitor_keeps_phase_memory_peaks_between_utilization_samples(tmp_path, monkeypatch):
    spec = tmp_path / "trial.json"
    spec.write_text("{}")
    (tmp_path / "resources").mkdir()
    stages = tmp_path / "runs" / "test" / "stages"
    stages.mkdir(parents=True)
    (stages / "training.json").write_text('{"status": "running"}')
    proc = Mock(pid=12345, returncode=0)
    proc.poll.side_effect = [None, None, 0, 0]
    proc.wait.return_value = 0
    monkeypatch.setattr(supervisor, "RUNS", tmp_path)
    monkeypatch.setattr(supervisor, "ROOT", tmp_path)
    monkeypatch.setattr(supervisor.subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(supervisor, "gpu_processes", Mock(side_effect=[{12345: 80}, {12345: 120}]))
    monkeypatch.setattr(supervisor, "stop_trial", Mock())
    monkeypatch.setattr(supervisor, "gpu_utilization", Mock(return_value=45))
    monkeypatch.setattr(supervisor, "owned", lambda pid, owner: pid == owner)
    monkeypatch.setattr(supervisor, "free_bytes", lambda: 10 * 1024**3)
    monkeypatch.setattr(supervisor.time, "sleep", lambda seconds: None)
    result = supervisor.monitor({"name": "test", "profile": "fast", "spec": spec, "repeat": 1})
    assert result["phase_gpu"]["training"] == {"samples": 1, "peak_owned_mib": 120, "mean_utilization_percent": 45}


@pytest.mark.parametrize(
    "initial, failure, expected",
    [
        ((True, True), None, "manual"),
        ((True, False), "stop", "unsafe"),
        ((True, False), "popen", "start"),
        ((True, False), None, "start"),
        ((False, False), None, "stopped"),
    ],
)
def test_worker_recovery_respects_ownership(tmp_path, monkeypatch, capsys, initial, failure, expected):
    spec = tmp_path / "spec.json"
    spec.write_text("{}")
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([{"name": "one", "spec": str(spec), "profile": "fast", "repeat": 1}]))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(supervisor, "DATA", tmp_path)
    monkeypatch.setattr(supervisor, "ROOT", tmp_path)
    monkeypatch.setattr(supervisor, "RUNS", tmp_path / "runs-root")
    monkeypatch.setattr(supervisor, "require_free", Mock())
    monkeypatch.setattr(supervisor, "require_idle_worker", Mock())
    monkeypatch.setattr(supervisor, "worker_state", Mock(side_effect=[initial, (False, True)]))
    monkeypatch.setattr(supervisor, "stop_trial", Mock())
    monkeypatch.setattr(supervisor.signal, "SIGHUP", 1, raising=False)
    monkeypatch.setattr(supervisor.signal, "signal", Mock(return_value=None))
    monkeypatch.setattr(sys, "argv", ["supervisor", str(plan)])
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[-1] == "stop" and failure == "stop":
            raise supervisor.subprocess.TimeoutExpired(command, 60)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(supervisor.subprocess, "run", run)
    proc = Mock(pid=123, wait=Mock(return_value=0))
    popen = Mock(side_effect=OSError("launch failed")) if failure == "popen" else Mock(return_value=proc)
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    if expected == "manual":
        with pytest.raises(RuntimeError, match="manually drained"):
            supervisor.main()
        assert "restore=skipped reason=pre-existing-drain" in capsys.readouterr().out
    elif expected == "unsafe":
        with pytest.raises(RuntimeError, match="stop did not complete"):
            supervisor.main()
    elif failure == "popen":
        with pytest.raises(OSError, match="launch failed"):
            supervisor.main()
    else:
        assert supervisor.main() == 0
    starts = [command for command in calls if command[-1] == "start"]
    assert bool(starts) == (expected == "start")


def test_freeze_nested_subsets_keep_the_same_validation_views(tmp_path):
    scene = tmp_path / "scene"
    scene.mkdir()
    for index in range(12):
        data = np.random.default_rng(index).integers(20, 236, (64, 64, 3), dtype=np.uint8)
        Image.fromarray(data).save(scene / f"{index:03d}.jpg")
    result = freeze(scene, tmp_path / "frozen", [4, 8, 12], validation_count=2)
    used = set()
    for size in (4, 8, 12):
        spec = result["subsets"][str(size)]
        selected = set(spec["selected_sources"])
        directory = Path(spec["scene"])
        assert used < selected and len(selected) == size
        assert frozen_inputs(spec, directory) == spec["source_sha256"]
        assert validation_sources(directory, spec["validation"]) == set(result["validation_source_ids"])
        used = selected


def test_archived_trial_cannot_be_reused_after_corruption(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    metrics = run_dir / "metrics.json"
    metrics.write_text("{}")
    archive = tmp_path / "archive"
    verdict = {"valid": True}
    archive_trial(run_dir, archive, "id", verdict, False)
    archive_trial(run_dir, archive, "id", verdict, False)
    (archive / "run" / "metrics.json").write_text("bad")
    with pytest.raises(ValueError, match="Existing archive"):
        archive_trial(run_dir, archive, "id", verdict, False)
    assert metrics.read_text() == "{}"


def test_summary_records_a_failure_without_metrics(tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "failed.json").write_text('{"valid": false, "trial_failure": "algorithm"}')
    output = tmp_path / "summary.json"
    summarize(tmp_path / "runs", resources, output)
    result = json.loads(output.read_text())
    assert result["failures"] == [{"run": "failed", "reason": "algorithm", "validation": {"valid": False}}]


def test_summary_groups_scenes_and_validation_sets_without_guessing_identity(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    for name, scene, score, sources in (
        ("fern1", "fern", 10, ["a"]),
        ("fern2", "fern", 20, ["a"]),
        ("fern3", "fern", 30, ["b"]),
        ("flower", "flower", 40, ["a"]),
        ("unknown", None, 50, ["a"]),
    ):
        run = runs / name
        run.mkdir()
        (run / "metrics.json").write_text(json.dumps({"psnr": score, "candidate_id": "wrong"}))
        (run / "benchmark.json").write_text(
            json.dumps({"dataset_id": "dataset", "scene_id": scene, "candidate_id": "f2-5k", "repeat": 1})
        )
        (run / "environment.json").write_text('{"source_tree_sha256": "hash"}')
        (run / "trial_validation.json").write_text(json.dumps({"valid": True, "validation_sources": sources}))
    output = tmp_path / "summary.json"
    summarize(runs, tmp_path / "resources", output)
    result = json.loads(output.read_text())
    assert result["version"] == 2
    assert len(result["groups"]) == 3
    assert sorted((g["scene_id"], g["repeats"], g["medians"]["psnr"]) for g in result["groups"]) == [
        ("fern", 1, 30),
        ("fern", 2, 15),
        ("flower", 1, 40),
    ]
    assert len(result["candidates"]) == 3
    assert result["failures"][0]["reason"] == "missing benchmark identity"


def test_global_colmap_uses_a_private_copy_and_never_runs_incremental_fallback(tmp_path, monkeypatch):
    original = tmp_path / "matching.db"
    original.write_bytes(b"closed database")
    scene = tmp_path / "scene"
    scene.mkdir()
    model = Mock()
    model.num_reg_images.return_value = 3
    mapper = Mock(return_value={0: model})
    colmap = SimpleNamespace(
        ImageReaderOptions=SimpleNamespace,
        global_mapping=mapper,
        bundle_adjustment=Mock(),
        incremental_mapping=Mock(),
        extract_features=Mock(),
        set_random_seed=Mock(),
    )
    monkeypatch.setitem(sys.modules, "pycolmap", colmap)
    run(scene, "exhaustive", False, mapper="global", matching_db=original, seed=43)
    mapper.assert_called_once_with(scene / "database.db", scene / "images", scene / "sparse-work")
    colmap.set_random_seed.assert_called_once_with(43)
    colmap.incremental_mapping.assert_not_called()
    colmap.extract_features.assert_not_called()
    assert (scene / "database.db").read_bytes() == original.read_bytes()


def test_experimental_pose_projection_rejects_reflections_and_accepts_valid_pose():
    intrinsics = np.array([[100, 0, 32], [0, 100, 32], [0, 0, 1]])
    points = np.array([[-0.1, -0.1, 2], [0.1, -0.1, 2], [-0.1, 0.1, 2], [0.1, 0.1, 2]])
    pose = np.eye(4)
    pose[0, 3] = 0.2
    pixels = (points[:, :2] + [0.2, 0]) * 50 + 32
    assert np.max(reprojection_errors(intrinsics, pose, points, pixels)) < 1e-8
    pose[0, 0] = -1
    with pytest.raises(ValueError, match="proper rigid"):
        reprojection_errors(intrinsics, pose, points, pixels)


@pytest.mark.parametrize(
    ("width", "height", "expected"),
    [
        (
            640,
            480,
            {"W1": 640.0, "H1": 480.0, "W2": 299.0, "H2": 224.0, "crop_left": 37.0, "crop_top": 0.0},
        ),
        (
            480,
            640,
            {"W1": 480.0, "H1": 640.0, "W2": 224.0, "H2": 299.0, "crop_left": 0.0, "crop_top": 37.0},
        ),
    ],
)
def test_mvdust3r_crop_transform_maps_224_pixels_to_original_pixels(width, height, expected):
    geometry = crop_geometry(width, height)
    assert geometry == expected
    transform = scale_matrix(geometry)
    intrinsics_224 = np.array([[200.0, 0.0, 112.0], [0.0, 200.0, 112.0], [0.0, 0.0, 1.0]])
    intrinsics = transform @ intrinsics_224
    scale = [geometry["W1"] / geometry["W2"], geometry["H1"] / geometry["H2"]]
    for u, v in ((0.0, 0.0), (223.0, 223.0), (37.0, 200.0)):
        point = np.array([(u - 112.0) / 200.0 * 2, (v - 112.0) / 200.0 * 2, 2.0])
        projected = intrinsics @ point
        projected = projected[:2] / projected[2]
        expected_pixel = (np.array([u, v]) + [geometry["crop_left"], geometry["crop_top"]]) * scale
        assert np.allclose(projected, expected_pixel)
        assert np.allclose(projected, (transform @ np.array([u, v, 1.0]))[:2])


def test_mvdust3r_image_root_supports_run_and_images_directories(tmp_path):
    run = tmp_path / "run"
    (run / "images").mkdir(parents=True)
    assert image_root(run) == run / "images"
    assert image_root(run / "images") == run / "images"


def test_mvdust3r_plus_uses_official_multi_reference_configuration():
    spec = "AsymmetricCroCo3DStereoMultiView(..., m_ref_flag=True)"
    kwargs = mvd_plus_model_kwargs(spec)
    assert kwargs is not None
    assert kwargs["m_ref_flag"] is True
    assert kwargs["n_ref"] == 4
    assert kwargs["GS"] is True
    assert mvd_plus_model_kwargs("AsymmetricCroCo3DStereoMultiView(..., m_ref_flag=False)") is None
    assert mvd_plus_model_kwargs(None) is None
    assert mvd_plus_model_kwargs("AsymmetricCroCo3DStereoMultiView(..., m_ref_flag = True)") == kwargs


def test_mvdust3r_loader_constructs_multi_reference_model(monkeypatch, tmp_path):
    captured = {}

    class FakeModel:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs
            self.n_ref = kwargs["n_ref"]

        def load_state_dict(self, state, strict):
            captured["state"] = state
            captured["strict"] = strict

        def to(self, device):
            captured["device"] = device
            return self

    fake_model = SimpleNamespace(
        AsymmetricCroCo3DStereoMultiView=FakeModel,
        load_model=lambda *args, **kwargs: pytest.fail("generic loader used for MVDp"),
    )
    fake_torch = SimpleNamespace(
        load=lambda *args, **kwargs: {
            "args": SimpleNamespace(model="AsymmetricCroCo3DStereoMultiView(..., m_ref_flag=True)"),
            "model": {"weight": 1},
        }
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "dust3r", SimpleNamespace(__path__=[], model=fake_model))
    monkeypatch.setitem(sys.modules, "dust3r.model", fake_model)
    model = load_mvdust3r_model(tmp_path / "MVDp_s2.pth", "cuda")
    assert model.n_ref == 4
    assert captured["kwargs"]["n_ref"] == 4
    assert captured["kwargs"]["m_ref_flag"] is True
    assert captured["state"] == {"weight": 1}
    assert captured["strict"] is True
    assert captured["device"] == "cuda"


def test_pnp_ransac_fails_closed_without_success_or_inliers(monkeypatch):
    calls = {}

    class FakeCV2:
        SOLVEPNP_ITERATIVE = 0

        @staticmethod
        def setRNGSeed(seed):
            calls["seed"] = seed

        @staticmethod
        def solvePnPRansac(object_points, image_points, camera_matrix, dist_coeffs, **kwargs):
            calls["kwargs"] = kwargs
            return False, None, None, None

    monkeypatch.setitem(sys.modules, "cv2", FakeCV2)
    with pytest.raises(ValueError, match="success=False"):
        solve_pnp_ransac(
            3,
            np.zeros((4, 3), dtype=np.float64),
            np.zeros((4, 2), dtype=np.float64),
            np.ones(4, dtype=bool),
            np.eye(3, dtype=np.float64),
            42,
        )
    assert calls["seed"] == 42
    assert calls["kwargs"]["reprojectionError"] == 8.0


def test_pnp_ransac_returns_real_pose_and_inlier_record(monkeypatch):
    calls = {}

    class FakeCV2:
        SOLVEPNP_ITERATIVE = 0

        @staticmethod
        def setRNGSeed(seed):
            calls["seed"] = seed

        @staticmethod
        def solvePnPRansac(object_points, image_points, camera_matrix, dist_coeffs, **kwargs):
            calls["kwargs"] = kwargs
            return True, np.zeros((3, 1)), np.array([[1.0], [2.0], [3.0]]), np.array([[0], [1], [2], [3]])

        @staticmethod
        def Rodrigues(rvec):
            return np.eye(3), None

    monkeypatch.setitem(sys.modules, "cv2", FakeCV2)
    pose, info = solve_pnp_ransac(
        1,
        np.zeros((4, 3), dtype=np.float64),
        np.zeros((4, 2), dtype=np.float64),
        np.ones(4, dtype=bool),
        np.eye(3, dtype=np.float64),
        7,
    )
    assert np.allclose(pose[:3, 3], (1.0, 2.0, 3.0))
    assert np.allclose(pose[:3, :3], np.eye(3))
    assert info["success"] is True
    assert info["inliers"] == 4
    assert info["inlier_ratio"] == 1.0
    assert info["pnp_seed"] == 7
    assert calls["seed"] == 7


def test_seed_everything_sets_and_records_all_rngs(monkeypatch):
    calls = {}
    fake_torch = SimpleNamespace(
        manual_seed=lambda seed: calls.__setitem__("torch", seed),
        cuda=SimpleNamespace(
            is_available=lambda: True,
            manual_seed_all=lambda seed: calls.__setitem__("cuda", seed),
        ),
        backends=SimpleNamespace(cudnn=SimpleNamespace(deterministic=False, benchmark=True)),
    )
    fake_cv2 = SimpleNamespace(setRNGSeed=lambda seed: calls.__setitem__("opencv", seed))
    monkeypatch.setattr(random, "seed", lambda seed: calls.__setitem__("python", seed))
    monkeypatch.setattr(np.random, "seed", lambda seed: calls.__setitem__("numpy", seed))
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    info = seed_everything(42)
    assert calls == {"python": 42, "numpy": 42, "torch": 42, "cuda": 42, "opencv": 42}
    assert info["seed"] == 42
    assert info["python_random"] == 42
    assert info["numpy"] == 42
    assert info["torch_cpu"] == 42
    assert info["torch_cuda"] == 42
    assert info["opencv"] == 42
    assert fake_torch.backends.cudnn.deterministic is True
    assert fake_torch.backends.cudnn.benchmark is False


def test_coverage_stats_counts_occupied_tiles():
    points = np.array([[0, 0], [223, 0], [0, 223], [223, 223]], dtype=np.float64)
    result = coverage_stats(points, 224, 224)
    assert result["unique_pixels"] == 4
    assert result["occupied_tiles"] == 4
    assert result["tile_coverage"] == 0.25
    assert result["grid_coverage"] == pytest.approx(4 / (224 * 224))


def test_reprojection_filter_removes_outliers_even_when_p90_passes():
    errors = np.array([0.1] * 19 + [8.0], dtype=np.float64)
    assert np.percentile(errors, 90) <= 4.0
    keep = reprojection_consistent_subset(errors, np.ones(len(errors), dtype=bool))
    assert keep.sum() == 19
    assert not keep[-1]
    boundary = np.array([4.0, np.nextafter(4.0, np.inf)], dtype=np.float64)
    kept_boundary = reprojection_consistent_subset(boundary, np.ones(2, dtype=bool))
    assert kept_boundary.tolist() == [True, False]


def test_experimental_geometry_reloads_in_real_pycolmap(tmp_path: Path):
    pycolmap = pytest.importorskip("pycolmap")
    images = tmp_path / "images"
    images.mkdir()
    names = ["000000.jpg", "000001.jpg"]
    for name in names:
        Image.new("RGB", (64, 64)).save(images / name)
    intrinsics = np.array([[100, 0, 32], [0, 100, 32], [0, 0, 1]])
    points = np.array([[-0.1, -0.1, 2], [0.1, -0.1, 2], [-0.1, 0.1, 2], [0.1, 0.1, 2]])
    poses = np.repeat(np.eye(4)[None], 2, axis=0)
    poses[1, 0, 3] = 0.2
    predictions = tmp_path / "prediction.npz"
    np.savez(
        predictions,
        image_names=names,
        intrinsics=np.repeat(intrinsics[None], 2, axis=0),
        cam_from_world=poses,
        points=np.tile(points, (2, 1)),
        colors=np.full((8, 3), 128, dtype=np.uint8),
        image_indices=[0] * 4 + [1] * 4,
        pixels=np.vstack((points[:, :2] * 50 + 32, (points[:, :2] + [0.2, 0]) * 50 + 32)),
    )
    result = export_geometry(predictions, tmp_path)
    assert result["registered"] == 2 and result["points"] == 8
    binary = tmp_path / "sparse" / "0" / "points3D.bin"
    assert binary.is_file(), "the pipeline gates training on points3D.bin"
    reloaded = pycolmap.Reconstruction(tmp_path / "sparse" / "0")
    assert reloaded.num_reg_images() == 2 and reloaded.num_points3D() == 8


def test_global_mapping_reconstructs_a_synthetic_database_on_cpu(tmp_path: Path):
    colmap = pytest.importorskip("pycolmap")
    path = tmp_path / "matches.db"
    database = colmap.Database.open(path)
    colmap.set_random_seed(42)
    try:
        expected = colmap.synthesize_dataset(
            colmap.SyntheticDatasetOptions(
                num_rigs=1,
                num_frames_per_rig=6,
                num_points3D=80,
                camera_has_prior_focal_length=True,
                two_view_geometry_has_relative_pose=True,
            ),
            database,
        )
    finally:
        database.close()
    scene = tmp_path / "scene"
    (scene / "images").mkdir(parents=True)
    for image in expected.images.values():
        Image.new("RGB", (1024, 768)).save(scene / "images" / image.name)
    run(scene, "exhaustive", False, mapper="global", matching_db=path, seed=42)
    result = colmap.Reconstruction(scene / "sparse" / "0")
    assert result.num_reg_images() == 6 and result.num_points3D() == 80


def _a100_record(name: str, trainer_peak_mib: float, resources):
    return {
        "run": name,
        "validation": {"valid": True},
        "metrics": {
            "psnr": 20.0,
            "ssim": 0.8,
            "lpips": 0.2,
            "registration_rate": 1.0,
            "total_seconds": 100.0,
            "peak_vram_mb": trainer_peak_mib,
        },
        "resources": resources,
    }


def test_a100_peak_uses_the_whole_trial_process_tree_sample():
    sampled = {
        "peak_owned_gpu_mib_sampled": 36_538,
        "phase_gpu": {
            "geometry": {"peak_owned_mib": 36_538},
            "training": {"peak_owned_mib": 1_656},
        },
    }
    assert study.peak_mib({"resources": sampled, "metrics": {"peak_vram_mb": 1_250}}) == 36_538
    phases_only = {
        "phase_gpu": {
            "geometry": {"peak_owned_mib": 28_018},
            "training": {"peak_owned_mib": 3_042},
        }
    }
    assert study.peak_mib({"resources": phases_only, "metrics": {"peak_vram_mb": 1_693}}) == 28_018
    assert (
        study.peak_mib({"resources": {"peak_owned_gpu_mib_sampled": 1_000}, "metrics": {"peak_vram_mb": 2_500}})
        == 2_500
    )
    assert study.peak_mib({"resources": {}, "metrics": {"peak_vram_mb": 1_250}}) is None
    assert study.peak_mib({"resources": {"peak_owned_gpu_mib_sampled": 0}, "metrics": {"peak_vram_mb": 1_250}}) is None
    assert study.peak_mib({"resources": None, "metrics": {"peak_vram_mb": 1_250}}) is None


def test_a100_gate_fails_closed_without_a_whole_trial_peak():
    baseline = _a100_record(
        "baseline",
        900,
        {"peak_owned_gpu_mib_sampled": 1_000, "phase_gpu": {"training": {"peak_owned_mib": 1_000}}},
    )
    candidate = _a100_record(
        "candidate",
        1_250,
        {
            "peak_owned_gpu_mib_sampled": 38_500,
            "phase_gpu": {
                "geometry": {"peak_owned_mib": 38_500},
                "training": {"peak_owned_mib": 1_656},
            },
        },
    )
    candidate["metrics"]["total_seconds"] = 80.0
    assert study.gate("fast-depth15", baseline, candidate)["failures"] == ["gpu_headroom"]

    candidate["resources"] = None
    assert study.gate("fast-depth15", baseline, candidate)["failures"] == ["gpu_headroom_missing"]
