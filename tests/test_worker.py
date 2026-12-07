import errno
import hashlib
import json
import os
import re
import shutil
import tarfile
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from threading import Event, Lock, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import oss2
import pytest
from PIL import Image

from rescene_worker.main import (
    Api,
    AssetProbeError,
    AssetTransferError,
    CheckpointTransferError,
    IncompleteCheckpoint,
    InvalidInput,
    JobCancelled,
    LeaseLost,
    archive_stage,
    artifacts,
    download_inputs,
    execute,
    execute_attempt,
    gate_environment,
    is_resumed_stage,
    load_config,
    monitor_job,
    restore_archive,
    run_forever,
    safe_cleanup,
    stage_progress,
    validate_asset,
)


def test_publication_uses_declared_final_ply_not_largest_or_lexical_file(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(json.dumps({"gsplat_steps": 7000}), encoding="utf-8")
    output = tmp_path / "gsplat"
    ply_dir = output / "ply"
    ply_dir.mkdir(parents=True)
    (output / "run.json").write_text(json.dumps({"ply_step": 6999, "eval_step": 6999}), encoding="utf-8")
    final = b"ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\nend_header\n1\n"
    (ply_dir / "point_cloud_6999.ply").write_bytes(final)
    (ply_dir / "point_cloud_699.ply").write_bytes(final * 4)
    (ply_dir / "point_cloud_9999.ply").write_bytes(final * 8)
    for name in ("scene.spz", "metrics.json", "report.md"):
        (tmp_path / name).write_bytes(b"fixture")
    uploaded = {}

    class Bucket:
        def put_object_from_file(self, key, filename, **kwargs):
            uploaded[key] = Path(filename).read_bytes()

    monkeypatch.setattr(
        "rescene_worker.main.oss2.resumable_upload",
        lambda bucket, key, filename, **kwargs: bucket.put_object_from_file(key, filename),
    )
    published = artifacts(tmp_path, Bucket(), "projects/p/jobs/j/", lambda: None)
    record = next(item for item in published if item["kind"] == "ply")
    assert uploaded[record["object_key"]] == final
    assert record["sha256"] == hashlib.sha256(final).hexdigest()
    assert record["size"] == len(final)
    manifest = json.loads(uploaded["projects/p/jobs/j/artifacts/manifest/manifest.json"])
    assert next(item for item in manifest["artifacts"] if item["kind"] == "ply") == record


@pytest.mark.parametrize("interruption", [JobCancelled, LeaseLost])
@pytest.mark.parametrize("stop_after", [0, 1, 4])
def test_artifact_upload_stops_at_object_boundaries(tmp_path, monkeypatch, interruption, stop_after):
    from rescene_worker.main import check_lease

    for name in ("scene.spz", "metrics.json", "report.md", "final.ply"):
        (tmp_path / name).write_bytes(b"fixture")
    monkeypatch.setattr("rescene_worker.main.final_ply_path", lambda _path: tmp_path / "final.ply")
    events = (Event(), Event())
    event = events[0 if interruption is JobCancelled else 1]
    if stop_after == 0:
        event.set()
    uploaded = []

    def upload(_bucket, key, _filename, **_kwargs):
        uploaded.append(key)
        if len(uploaded) == stop_after:
            event.set()

    bucket = Mock()
    monkeypatch.setattr("rescene_worker.main.oss2.resumable_upload", upload)
    with pytest.raises(interruption):
        artifacts(tmp_path, bucket, "attempt/", lambda: check_lease(events))
    assert len(uploaded) == stop_after
    bucket.put_object_from_file.assert_not_called()


def test_gpu_probe_timeouts_and_warning_throttle(monkeypatch, capsys):
    import subprocess

    import rescene_worker.main as worker

    clock = iter([0, 1, 59, 60])
    monkeypatch.setattr(worker.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(worker, "_last_gpu_probe_warning", None)
    run = Mock(side_effect=subprocess.TimeoutExpired("nvidia-smi", 10))
    monkeypatch.setattr(worker.subprocess, "run", run)
    assert worker.gpu_name() == "unknown"
    assert worker.gpu_has_compute_process()
    assert worker.gpu_has_compute_process()
    assert worker.gpu_has_compute_process()
    assert all(call.kwargs["timeout"] == 10 for call in run.call_args_list)
    assert capsys.readouterr().err.count("worker GPU probe:") == 2


@pytest.mark.parametrize("returncode,stdout,busy", [(0, "123\n", True), (0, "", False), (1, "", True)])
def test_gpu_compute_probe_results(monkeypatch, returncode, stdout, busy):
    import rescene_worker.main as worker

    run = Mock(return_value=SimpleNamespace(returncode=returncode, stdout=stdout))
    monkeypatch.setattr(worker.subprocess, "run", run)
    assert worker.gpu_has_compute_process() is busy
    assert run.call_args.kwargs["timeout"] == 10


def test_gpu_timeout_releases_slot_and_next_idle_poll_leases(tmp_path, monkeypatch):
    import subprocess

    import rescene_worker.main as worker

    config = SimpleNamespace(work_root=tmp_path, poll_seconds=1, slots=1, gpu_stage_slots=1, gpu_vram_budget_mb=None)
    api = Mock()
    api.post.return_value = {"job": None}
    monkeypatch.setattr(worker, "load_config", lambda: config)
    monkeypatch.setattr(worker, "Api", lambda _config: api)
    monkeypatch.setenv("RESCENE_DRAIN_FILE", str(tmp_path / "drain"))
    (tmp_path / "root").mkdir()
    monkeypatch.setenv("RESCENE_ROOT", str(tmp_path / "root"))
    state = {"held": False, "released": 0}

    def take(_lock):
        assert not state["held"]
        state["held"] = True
        return True

    def drop(_lock):
        assert state["held"]
        state["held"] = False
        state["released"] += 1

    run = Mock(side_effect=[subprocess.TimeoutExpired("nvidia-smi", 10), SimpleNamespace(returncode=0, stdout="")])
    monkeypatch.setattr(worker, "try_lock", take)
    monkeypatch.setattr(worker, "unlock_file", drop)
    monkeypatch.setattr(worker.subprocess, "run", run)

    def sleep(_seconds):
        assert not state["held"]
        if state["released"] == 1:
            api.post.assert_not_called()
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(worker.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        worker.run_forever()
    assert state["released"] == 2
    api.post.assert_called_once_with("/v1/worker/lease")


@pytest.fixture
def shutdown_event(monkeypatch):
    import rescene_worker.main as worker

    event = Event()
    monkeypatch.setattr(worker, "_shutdown", event)
    return event


def _worker_config(tmp_path, slots, poll_seconds=0.01):
    return SimpleNamespace(
        work_root=tmp_path,
        poll_seconds=poll_seconds,
        slots=slots,
        gpu_stage_slots=1,
        gpu_vram_budget_mb=None,
    )


def _start_worker(monkeypatch, tmp_path, jobs, run_attempt, slots=1, probe=None, gpu_lock=None):
    import rescene_worker.main as worker

    config = _worker_config(tmp_path, slots)
    remaining = list(jobs)
    api = Mock()
    api.post.side_effect = lambda _path, _payload=None: {"job": remaining.pop(0) if remaining else None}
    monkeypatch.setattr(worker, "load_config", lambda: config)
    monkeypatch.setattr(worker, "Api", lambda _config: api)
    monkeypatch.setattr(worker, "execute", run_attempt)
    monkeypatch.setattr(worker, "gpu_has_compute_process", probe or (lambda: False))
    if gpu_lock is None:
        monkeypatch.setattr(worker, "try_lock", lambda _lock: True)
        monkeypatch.setattr(worker, "unlock_file", lambda _lock: None)
    else:
        monkeypatch.setattr(worker, "GpuLock", lambda _root: gpu_lock)
    monkeypatch.setenv("RESCENE_DRAIN_FILE", str(tmp_path / "drain"))
    (tmp_path / "root").mkdir()
    monkeypatch.setenv("RESCENE_ROOT", str(tmp_path / "root"))
    thread = Thread(target=worker.run_forever, daemon=True)
    thread.start()
    return worker, api, thread


def _stop_worker(shutdown, thread):
    shutdown.set()
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_worker_single_slot_leases_one_attempt_at_a_time(tmp_path, monkeypatch, shutdown_event):
    started = Event()
    allow_first = Event()
    done = Event()
    order = []

    def run_attempt(_config, job, _lock_fd, *, gate_env=None):
        order.append(("start", job["job_id"]))
        if job["job_id"] == "j0":
            started.set()
            assert allow_first.wait(5)
        order.append(("end", job["job_id"]))
        if job["job_id"] == "j1":
            done.set()

    _worker, api, thread = _start_worker(monkeypatch, tmp_path, [{"job_id": "j0"}, {"job_id": "j1"}], run_attempt)
    try:
        assert started.wait(5)
        assert order == [("start", "j0")]
        assert api.post.call_count == 1
        allow_first.set()
        assert done.wait(5)
    finally:
        _stop_worker(shutdown_event, thread)
    assert order == [("start", "j0"), ("end", "j0"), ("start", "j1"), ("end", "j1")]


def test_worker_slots_run_two_attempts_without_leasing_a_third(tmp_path, monkeypatch, shutdown_event):
    both_started = Event()
    release = Event()
    gate_environments = []
    started = []

    def run_attempt(_config, job, _lock_fd, *, gate_env=None):
        gate_environments.append(gate_env)
        started.append(job["job_id"])
        if len(started) == 2:
            both_started.set()
        assert release.wait(5)

    jobs = [{"job_id": "j0"}, {"job_id": "j1"}, {"job_id": "j2"}]
    _worker, api, thread = _start_worker(monkeypatch, tmp_path, jobs, run_attempt, slots=2)
    try:
        assert both_started.wait(5)
        assert sorted(started) == ["j0", "j1"]
        assert api.post.call_count == 2
        assert gate_environments[0] == {
            "RESCENE_GPU_GATE_DIR": str((tmp_path / "gpu-gate").resolve()),
            "RESCENE_GPU_GATE_SLOTS": "1",
        }
        assert (tmp_path / "gpu-gate").is_dir()
    finally:
        shutdown_event.set()
        release.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert sorted(started) == ["j0", "j1"]
    assert api.post.call_count == 2


def test_worker_slot_exception_does_not_stop_the_loop(tmp_path, monkeypatch, shutdown_event, capsys):
    started = []
    second_started = Event()
    release_second = Event()
    second_done = Event()

    def run_attempt(_config, job, _lock_fd, *, gate_env=None):
        started.append(job["job_id"])
        if job["job_id"] == "j0":
            raise RuntimeError("slot exploded")
        second_started.set()
        assert release_second.wait(5)
        second_done.set()

    jobs = [{"job_id": "j0"}, {"job_id": "j1"}]
    _worker, _api, thread = _start_worker(monkeypatch, tmp_path, jobs, run_attempt, slots=2)
    try:
        assert second_started.wait(5)
        assert not second_done.is_set()
        release_second.set()
        assert second_done.wait(5)
    finally:
        release_second.set()
        _stop_worker(shutdown_event, thread)
    assert sorted(started) == ["j0", "j1"]
    assert "worker error: RuntimeError (job j0 attempt None)" in capsys.readouterr().err


def test_worker_drain_finishes_active_attempt_and_stops_leasing(tmp_path, monkeypatch, shutdown_event):
    started = Event()
    release = Event()
    finished = Event()
    real_sleep = time.sleep
    drain_sleep = Event()

    def run_attempt(_config, job, _lock_fd, *, gate_env=None):
        started.set()
        assert release.wait(5)
        finished.set()

    def sleep(_seconds):
        drain_sleep.set()
        real_sleep(0.005)

    jobs = [{"job_id": "j0"}, {"job_id": "j1"}]
    monkeypatch.setattr("rescene_worker.main.time.sleep", sleep)
    _worker, api, thread = _start_worker(monkeypatch, tmp_path, jobs, run_attempt, slots=1)
    try:
        assert started.wait(5)
        (tmp_path / "drain").touch()
        release.set()
        assert finished.wait(5)
        assert drain_sleep.wait(5)
        assert api.post.call_count == 1
    finally:
        _stop_worker(shutdown_event, thread)


def test_worker_foreign_compute_process_blocks_lease_until_clear(tmp_path, monkeypatch, shutdown_event):
    busy = [True]
    probes = []
    blocked = Event()
    executed = Event()
    real_sleep = time.sleep

    def probe():
        probes.append(busy[0])
        return busy[0]

    def run_attempt(_config, _job, _lock_fd, *, gate_env=None):
        executed.set()

    def sleep(_seconds):
        blocked.set()
        real_sleep(0.005)

    _worker, api, thread = _start_worker(monkeypatch, tmp_path, [{"job_id": "j0"}], run_attempt, probe=probe)
    monkeypatch.setattr("rescene_worker.main.time.sleep", sleep)
    try:
        assert blocked.wait(5)
        assert api.post.call_count == 0
        busy[0] = False
        assert executed.wait(5)
    finally:
        _stop_worker(shutdown_event, thread)
    assert probes[0] is True
    assert api.post.call_count >= 1


def test_worker_lock_is_released_only_after_the_last_attempt(tmp_path, monkeypatch, shutdown_event):
    import rescene_worker.main as worker

    events = []
    event_lock = Lock()
    first_started, second_started = Event(), Event()
    first_release, second_release = Event(), Event()
    first_ended, second_ended = Event(), Event()

    def record(event):
        with event_lock:
            events.append(event)

    monkeypatch.setattr(worker, "try_lock", lambda _lock: True)
    monkeypatch.setattr(worker, "unlock_file", lambda _lock: record("unlock"))
    gpu_lock = worker.GpuLock(tmp_path)
    acquire, release = gpu_lock.acquire, gpu_lock.release

    def tracked_acquire():
        result = acquire()
        record("acquire")
        return result

    def tracked_release():
        record("release")
        release()

    gpu_lock.acquire = tracked_acquire
    gpu_lock.release = tracked_release

    def run_attempt(_config, job, _lock_fd, *, gate_env=None):
        if job["job_id"] == "j0":
            first_started.set()
            assert first_release.wait(5)
            first_ended.set()
            record("end:j0")
        else:
            second_started.set()
            assert second_release.wait(5)
            second_ended.set()
            record("end:j1")

    _worker, _api, thread = _start_worker(
        monkeypatch,
        tmp_path,
        [{"job_id": "j0"}, {"job_id": "j1"}],
        run_attempt,
        slots=2,
        gpu_lock=gpu_lock,
    )
    try:
        assert first_started.wait(5) and second_started.wait(5)
        first_release.set()
        assert first_ended.wait(5)
        with event_lock:
            assert "unlock" not in events
        shutdown_event.set()
        second_release.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
    finally:
        second_release.set()
        _stop_worker(shutdown_event, thread)
    with event_lock:
        assert second_ended.is_set()
        assert events.index("unlock") > events.index("end:j1")
    assert gpu_lock._holders == 0
    assert gpu_lock._file is None


def test_gpu_probe_ignores_own_engine_processes_and_their_descendants(tmp_path, monkeypatch):
    import rescene_worker.main as worker

    proc = tmp_path / "proc"
    stats = {
        100: (1, 100, "engine"),
        101: (100, 101, "engine-child"),
        102: (101, 100, "engine-grandchild"),
        200: (1, 200, "foreign"),
    }
    for pid, (parent, group, name) in stats.items():
        directory = proc / str(pid)
        directory.mkdir(parents=True)
        (directory / "stat").write_text(f"{pid} ({name}) S {parent} {group} 1 1 1 0", encoding="utf-8")
    monkeypatch.setattr(worker, "PROC_ROOT", proc)
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="100\n101\n102\n"))
    monkeypatch.setattr(worker.subprocess, "run", run)

    with worker.track_engine_process(100):
        assert not worker.gpu_has_compute_process()

    run.return_value = SimpleNamespace(returncode=0, stdout="200\n")
    with worker.track_engine_process(100):
        assert worker.gpu_has_compute_process()

    run.return_value = SimpleNamespace(returncode=0, stdout="999\n")
    with worker.track_engine_process(100):
        assert worker.gpu_has_compute_process()


def test_gpu_lock_refcounts_concurrent_attempts(tmp_path, monkeypatch):
    import rescene_worker.main as worker

    unlocked = []
    monkeypatch.setattr(worker, "try_lock", lambda _lock: True)
    monkeypatch.setattr(worker, "unlock_file", lambda lock: unlocked.append(lock))
    gpu_lock = worker.GpuLock(tmp_path)

    assert gpu_lock.acquire() == gpu_lock.acquire()
    gpu_lock.release()
    assert not unlocked
    gpu_lock.release()
    assert len(unlocked) == 1


def test_gpu_lock_uses_the_external_exclusive_lock(monkeypatch):
    import sys

    import rescene_worker.main as worker

    calls = []

    def flock(_handle, operation):
        calls.append(operation)

    fake = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, LOCK_UN=4, flock=flock)
    monkeypatch.setitem(sys.modules, "fcntl", fake)

    handle = Mock()
    assert worker.try_lock(handle)
    worker.unlock_file(handle)
    assert calls == [3, 4]


def test_gpu_lock_respects_an_external_holder(tmp_path, monkeypatch):
    import rescene_worker.main as worker

    monkeypatch.setattr(worker, "try_lock", lambda _lock: False)
    assert worker.GpuLock(tmp_path).acquire() is None


def test_worker_config_reads_parallel_limits(tmp_path, monkeypatch):
    _worker_env(monkeypatch, tmp_path, "vggt")
    monkeypatch.delenv("RESCENE_WORKER_SLOTS", raising=False)
    monkeypatch.delenv("RESCENE_WORKER_GPU_STAGE_SLOTS", raising=False)
    monkeypatch.delenv("RESCENE_WORKER_GPU_VRAM_BUDGET_MB", raising=False)

    config = load_config()
    assert (config.slots, config.gpu_stage_slots, config.gpu_vram_budget_mb) == (1, 1, None)

    monkeypatch.setenv("RESCENE_WORKER_SLOTS", "99")
    monkeypatch.setenv("RESCENE_WORKER_GPU_STAGE_SLOTS", "3")
    monkeypatch.setenv("RESCENE_WORKER_GPU_VRAM_BUDGET_MB", "20480")

    config = load_config()
    assert config.slots == 8
    assert config.gpu_stage_slots == 3
    assert config.gpu_vram_budget_mb == 20480
    assert gate_environment(config, tmp_path / "gpu-gate") == {
        "RESCENE_GPU_GATE_DIR": str(tmp_path / "gpu-gate"),
        "RESCENE_GPU_GATE_SLOTS": "3",
        "RESCENE_GPU_VRAM_BUDGET_MB": "20480",
    }


def test_deployment_templates_default_to_the_validated_parallel_config(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for line in (root / "worker.env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            monkeypatch.setenv(key, value)
    token = tmp_path / "token"
    token.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("RESCENE_WORKER_TOKEN_FILE", str(token))

    config = load_config()
    assert (config.slots, config.gpu_stage_slots, config.gpu_vram_budget_mb) == (2, 2, 28000)

    compose = (root / "infra" / "compose.yaml").read_text(encoding="utf-8")
    api_limit = re.search(r"\$\{RESCENE_WORKER_MAX_ACTIVE_JOBS:-(\d+)\}", compose)
    assert api_limit is not None
    # An API lease cap below the worker's slots leaves the extra slots idle.
    assert int(api_limit.group(1)) >= config.slots


@pytest.mark.parametrize("budget", [None, "0", "-1", "invalid"])
def test_worker_never_leases_without_a_valid_parallel_gpu_budget(tmp_path, monkeypatch, budget):
    _worker_env(monkeypatch, tmp_path, "vggt")
    monkeypatch.setenv("RESCENE_WORKER_GPU_STAGE_SLOTS", "2")
    if budget is None:
        monkeypatch.delenv("RESCENE_WORKER_GPU_VRAM_BUDGET_MB", raising=False)
    else:
        monkeypatch.setenv("RESCENE_WORKER_GPU_VRAM_BUDGET_MB", budget)
    api = Mock()
    monkeypatch.setattr("rescene_worker.main.Api", lambda *args, **kwargs: api)

    with pytest.raises(ValueError, match="RESCENE_WORKER_GPU_VRAM_BUDGET_MB"):
        run_forever()

    api.post.assert_not_called()


def _worker_env(monkeypatch, tmp_path, rollout):
    token = tmp_path / "token"
    token.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("RESCENE_WORKER_TOKEN_FILE", str(token))
    monkeypatch.setenv("RESCENE_API_URL", "https://api.example/")
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", rollout)


def test_worker_config_accepts_the_supported_fast_rollouts(tmp_path, monkeypatch):
    _worker_env(monkeypatch, tmp_path, "vggt")
    assert load_config().api_url == "https://api.example"

    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "colmap")
    assert load_config().token == "secret"

    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "canary:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    assert load_config().token == "secret"


def test_worker_never_leases_with_an_invalid_fast_rollout(tmp_path, monkeypatch):
    _worker_env(monkeypatch, tmp_path, "canary:not-a-uuid")
    api = Mock()
    monkeypatch.setattr("rescene_worker.main.Api", lambda *args, **kwargs: api)

    with pytest.raises(ValueError, match="canary IDs"):
        run_forever()

    api.post.assert_not_called()


def test_stage_progress_is_bounded():
    assert stage_progress("geometry", "running") == pytest.approx(0.4)
    assert stage_progress("geometry", "success") == pytest.approx(0.5)
    assert 0 <= stage_progress("unknown", "running") <= 1


def test_worker_api_retries_invalid_gateway_response(monkeypatch):
    config = type("Config", (), {"api_url": "https://api.example", "token": "token", "worker_id": "worker"})()
    bad, good = MagicMock(), MagicMock()
    bad.__enter__.return_value.read.return_value = b"not-json"
    good.__enter__.return_value.read.return_value = b'{"job":null}'
    monkeypatch.setattr("rescene_worker.main.urllib.request.urlopen", Mock(side_effect=[bad, good]))
    monkeypatch.setattr("rescene_worker.main.time.sleep", lambda _seconds: None)
    monkeypatch.setattr("rescene_worker.main.gpu_name", lambda: "GPU")

    assert Api(config).post("/lease") == {"job": None}


def test_resumed_stage_is_not_archived_again():
    job = {"resume_artifact_key": "projects/p/jobs/j/checkpoints/preprocess.tar.gz"}

    assert is_resumed_stage(job, "preprocess")
    assert not is_resumed_stage(job, "geometry")


def test_degraded_training_checkpoint_is_completed_again():
    job = {"resume_artifact_key": "projects/p/jobs/j/checkpoints/training-degraded.tar.gz"}

    assert is_resumed_stage(job, "preprocess")
    assert is_resumed_stage(job, "geometry")
    assert not is_resumed_stage(job, "training")


@pytest.mark.parametrize("filename", ["a.png", "wechat-temp.jpg"])
def test_download_checks_bytes_and_preserves_duplicate_basenames(tmp_path, monkeypatch, filename):
    # The 8 GiB headroom guard must not make this test depend on the runner's disk.
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=10**12))
    source = tmp_path / "source"
    source.mkdir()
    original = source / "a.png"
    Image.new("RGB", (8, 8)).save(original)
    content = original.read_bytes()
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, path: Path(path).write_bytes(content)
    assets = [
        {
            "id": str(index),
            "filename": filename,
            "object_key": str(index),
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        for index in range(2)
    ]
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    assert download_inputs(bucket, assets, inputs, (Event(), Event())) == inputs
    assert len(list(inputs.glob("*.png"))) == 2
    assert not list(inputs.glob("*.jpg"))
    assets[0]["sha256"] = hashlib.sha256(bytes(len(content))).hexdigest()
    with pytest.raises(AssetTransferError, match="integrity"):
        download_inputs(bucket, assets, inputs, (Event(), Event()))


def test_mpo_input_is_accepted_as_jpeg(tmp_path):
    path = tmp_path / "000000.jpg"
    first = Image.new("RGB", (16, 16), "red")
    second = Image.new("RGB", (16, 16), "blue")
    first.save(path, format="MPO", save_all=True, append_images=[second])
    with Image.open(path) as image:
        assert image.format == "MPO"
        assert image.n_frames == 2

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert validate_asset(path, path.stat().st_size, digest) == path
    assert path.name == "000000.jpg"


def test_malformed_mpo_is_reported_as_invalid_input(tmp_path, monkeypatch):
    path = tmp_path / "000000.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe2")

    def malformed(*_args, **_kwargs):
        raise ValueError("malformed MPF")

    monkeypatch.setattr("rescene_worker.main.Image.open", malformed)
    with pytest.raises(InvalidInput, match="Cannot decode asset"):
        validate_asset(path, path.stat().st_size, None)


def test_probe_timeout_is_retryable_not_invalid_input(tmp_path, monkeypatch):
    import subprocess

    import rescene_worker.main as worker

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("ffmpeg", 45)

    monkeypatch.setattr(worker.subprocess, "run", timeout)
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"not-really-a-video")

    with pytest.raises(AssetProbeError, match="Cannot probe asset"):
        worker.validate_asset(path, path.stat().st_size, None)


def test_safe_cleanup_rejects_work_root(tmp_path):
    with pytest.raises(RuntimeError, match="unsafe path"):
        safe_cleanup(tmp_path, tmp_path)


def test_cancel_signals_only_the_spawned_process_group(monkeypatch):
    import os
    import signal

    from rescene_worker.main import terminate_job_group

    kill_group = Mock()
    monkeypatch.setattr(os, "killpg", kill_group, raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    process = Mock(pid=42)
    terminate_job_group(process)
    assert kill_group.call_args_list[0].args == (42, signal.SIGTERM)
    assert kill_group.call_args_list[1].args[0] == 42


def test_safe_cleanup_removes_only_child(tmp_path):
    child = tmp_path / "job"
    child.mkdir()
    (child / "result.txt").write_text("ok", encoding="utf-8")
    safe_cleanup(child, tmp_path)
    assert not child.exists()
    assert Path(tmp_path).exists()


def test_restore_rejects_symlinks(tmp_path):
    source = tmp_path / "source.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        member = tarfile.TarInfo("escape")
        member.type = tarfile.SYMTYPE
        member.linkname = "../../outside"
        archive.addfile(member)
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: Path(destination).write_bytes(source.read_bytes())

    with pytest.raises(RuntimeError, match="Unsafe archive member type"):
        restore_archive(bucket, "resume", tmp_path / "output")
    assert not (tmp_path / "output.resume.tar.gz").exists()


@pytest.mark.parametrize("stage,has_selection", [("geometry", True), ("geometry", False), ("training", True)])
def test_checkpoint_preserves_photometric_selection_and_rebases_images(tmp_path, monkeypatch, stage, has_selection):
    output = tmp_path / "output"
    (output / "stages").mkdir(parents=True)
    for completed in ("preprocess", "geometry", "training"):
        (output / "stages" / f"{completed}.json").write_text('{"status":"success"}', encoding="utf-8")
    (output / "images").mkdir()
    image = output / "images" / "000001.jpg"
    image.write_bytes(b"fixture")
    (output / "input_manifest.json").write_text(
        json.dumps({"frames": [{"file": str(image), "selected": True, "source_id": "test"}]}), encoding="utf-8"
    )
    for provenance in ("photometric_split.json", "geometry_frames.json"):
        (output / provenance).write_text("{}", encoding="utf-8")
    if has_selection:
        (output / "photometric_selection.json").write_text("{}", encoding="utf-8")
    stored = tmp_path / "stored.tar.gz"
    monkeypatch.setattr("oss2.resumable_upload", lambda _bucket, _key, path, **_kw: shutil.copyfile(path, stored))
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: shutil.copyfile(stored, destination)
    key = archive_stage(bucket, output, "job/", stage)
    restored = tmp_path / "restored"
    if has_selection:
        restore_archive(bucket, key, restored)
        assert (restored / "photometric_selection.json").read_text(encoding="utf-8") == "{}"
        manifest = json.loads((restored / "input_manifest.json").read_text(encoding="utf-8"))
        assert manifest["frames"][0]["file"] == str(restored / "images" / image.name)
        if stage == "training":
            assert (restored / "geometry_frames.json").is_file()
    else:
        with pytest.raises(IncompleteCheckpoint, match="photometric selection"):
            restore_archive(bucket, key, restored)


VALID_CHECKPOINT_MANIFEST = b'{"frames": [{"selected": true, "file": "/old/images/view.jpg"}]}'
CHECKPOINT_KEY = "projects/p/jobs/first/checkpoints/preprocess.tar.gz"


def _bucket_with_checkpoint(tmp_path, manifest):
    source = tmp_path / "checkpoint.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        for name, payload in (
            ("photometric_selection.json", b"{}"),
            ("input_manifest.json", manifest),
            ("images/view.jpg", b"checkpoint image"),
            ("stages/preprocess.json", b'{"status":"success"}'),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, BytesIO(payload))
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: shutil.copyfile(source, destination)
    return bucket


@pytest.mark.parametrize("manifest", [b'{"frames":', b'{"frames": [false]}'])
def test_restore_invalid_manifest_as_incomplete_checkpoint(tmp_path, manifest):
    bucket = _bucket_with_checkpoint(tmp_path, manifest)
    with pytest.raises(IncompleteCheckpoint, match="invalid input manifest"):
        restore_archive(bucket, CHECKPOINT_KEY, tmp_path / "output")
    assert not (tmp_path / "output.resume.tar.gz").exists()


def test_restore_cleans_up_partial_download_and_keeps_oss_error(tmp_path):
    bucket = Mock()
    error = oss2.exceptions.RequestError(ConnectionError("disconnected"))

    def failed_download(_key, destination):
        Path(destination).write_bytes(b"partial download")
        raise error

    bucket.get_object_to_file.side_effect = failed_download
    with pytest.raises(oss2.exceptions.RequestError) as failure:
        restore_archive(bucket, CHECKPOINT_KEY, tmp_path / "output")
    assert failure.value is error
    assert not (tmp_path / "output.resume.tar.gz").exists()


def test_restore_cleans_up_unreadable_archive(tmp_path):
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: Path(destination).write_bytes(b"invalid archive")
    with pytest.raises(tarfile.ReadError):
        restore_archive(bucket, CHECKPOINT_KEY, tmp_path / "output")
    assert not (tmp_path / "output.resume.tar.gz").exists()


def test_restore_keeps_manifest_write_error(tmp_path, monkeypatch):
    bucket = _bucket_with_checkpoint(tmp_path, VALID_CHECKPOINT_MANIFEST)
    monkeypatch.setattr(Path, "write_text", Mock(side_effect=PermissionError("manifest is read only")))
    with pytest.raises(PermissionError, match="manifest is read only"):
        restore_archive(bucket, CHECKPOINT_KEY, tmp_path / "output")
    assert not (tmp_path / "output.resume.tar.gz").exists()


@pytest.mark.parametrize("interruption", [None, JobCancelled, LeaseLost])
def test_execute_attempt_restarts_corrupt_checkpoint_when_lease_allows(tmp_path, monkeypatch, interruption):
    bucket = _bucket_with_checkpoint(tmp_path, b'{"frames":')
    cancelled, lost = events = (Event(), Event())
    copy_checkpoint = bucket.get_object_to_file.side_effect

    def download_checkpoint(key, destination):
        copy_checkpoint(key, destination)
        if interruption is JobCancelled:
            cancelled.set()
        if interruption is LeaseLost:
            lost.set()

    def download_input(_bucket, _assets, input_dir, _events):
        source = input_dir / "input.mp4"
        source.write_bytes(b"downloaded input")
        return source

    bucket.get_object_to_file.side_effect = download_checkpoint
    open_bucket = Mock(return_value=bucket)
    start_engine = Mock(return_value=SimpleNamespace(returncode=0, pid=43210))
    monitor = Mock()
    published = [{"kind": "spz"}]
    inputs = Mock(side_effect=download_input)
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", open_bucket)
    monkeypatch.setattr("rescene_worker.main.download_inputs", inputs)
    monkeypatch.setattr("rescene_worker.main.subprocess.Popen", start_engine)
    monkeypatch.setattr("rescene_worker.main.LogShipper", Mock())
    monkeypatch.setattr("rescene_worker.main.monitor_job", monitor)
    monkeypatch.setattr("rescene_worker.main.artifacts", Mock(return_value=published))
    job = {
        "job_id": "first",
        "profile": "fast",
        "attempt": 2,
        "assets": [],
        "output_prefix": "projects/p/jobs/first/attempts/2/",
        "resume_artifact_key": CHECKPOINT_KEY,
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }
    api = Mock()
    job_dir = tmp_path / "first" / "attempt-2"
    if interruption:
        with pytest.raises(interruption):
            execute_attempt(api, "/first", job, job_dir, events, lock_fd=7)
        start_engine.assert_not_called()
        api.post.assert_not_called()
        assert not (job_dir / "job.json").exists()
    else:
        execute_attempt(api, "/first", job, job_dir, events, lock_fd=7)
        start_engine.assert_called_once()
        inputs.assert_called_once()
        first_spec = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        assert first_spec == {
            "job_id": "first",
            "profile": "fast",
            "input_path": str(job_dir / "input" / "input.mp4"),
            "resume": False,
        }
        assert monitor.call_args.args[2]["resume_artifact_key"] is None
        assert monitor.call_args.args[2]["attempt"] == 2
        api.post.assert_called_once_with("/first/complete", {"artifacts": published, "quality_score": None})

        open_bucket.return_value = _bucket_with_checkpoint(tmp_path, VALID_CHECKPOINT_MANIFEST)
        following_checkpoint = CHECKPOINT_KEY.replace("/first/", "/following/")
        following_job = {
            **job,
            "job_id": "following",
            "output_prefix": "projects/p/jobs/following/attempts/2/",
            "resume_artifact_key": following_checkpoint,
        }
        next_dir = tmp_path / "following" / "attempt-2"
        execute_attempt(api, "/following", following_job, next_dir, events, lock_fd=7)
        assert start_engine.call_count == inputs.call_count == 2
        next_spec = json.loads((next_dir / "job.json").read_text(encoding="utf-8"))
        assert next_spec["job_id"] == "following" and next_spec["resume"] is True
        assert (next_dir / "output" / "stages" / "preprocess.json").is_file()
        assert monitor.call_args.args[2]["resume_artifact_key"] == following_checkpoint
        api.post.assert_called_with("/following/complete", {"artifacts": published, "quality_score": None})
    assert (job_dir / "input" / "input.mp4").read_bytes() == b"downloaded input"
    assert list((job_dir / "output").iterdir()) == []
    assert not (job_dir / "output.resume.tar.gz").exists()


@pytest.mark.parametrize("error_number", [errno.ECONNRESET, errno.ENOSPC])
def test_checkpoint_download_error_retries_without_losing_key(tmp_path, monkeypatch, error_number):
    bucket = _bucket_with_checkpoint(tmp_path, VALID_CHECKPOINT_MANIFEST)
    copy_checkpoint = bucket.get_object_to_file.side_effect
    error = OSError(error_number, "download interrupted")
    downloads = []

    def download(key, destination):
        downloads.append(key)
        if len(downloads) == 1:
            Path(destination).write_bytes(b"partial checkpoint")
            raise error
        copy_checkpoint(key, destination)

    bucket.get_object_to_file.side_effect = download
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", Mock(return_value=bucket))
    monkeypatch.setattr("rescene_worker.main.download_inputs", Mock(return_value=tmp_path / "input.mp4"))
    engine = Mock(return_value=SimpleNamespace(returncode=0, pid=43210))
    monkeypatch.setattr("rescene_worker.main.subprocess.Popen", engine)
    monkeypatch.setattr("rescene_worker.main.LogShipper", Mock())
    monitor = Mock()
    monkeypatch.setattr("rescene_worker.main.monitor_job", monitor)
    monkeypatch.setattr("rescene_worker.main.artifacts", Mock(return_value=[{"kind": "spz"}]))
    api = Mock()
    monkeypatch.setattr("rescene_worker.main.Api", Mock(return_value=api))

    @contextmanager
    def lease(_api, _endpoint):
        yield (Event(), Event())

    monkeypatch.setattr("rescene_worker.main.lease_watch", lease)
    config = SimpleNamespace(work_root=tmp_path.resolve())
    job = {
        "job_id": "first",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "job/",
        "resume_artifact_key": CHECKPOINT_KEY,
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }
    execute(config, job, lock_fd=7)
    engine.assert_not_called()
    api.post.assert_called_once_with(
        "/v1/worker/jobs/first/fail",
        {"error_code": "INFRASTRUCTURE_ERROR", "error_message": "INFRASTRUCTURE_ERROR", "retryable": True},
    )
    assert job["resume_artifact_key"] == CHECKPOINT_KEY
    assert not (tmp_path / "first" / "attempt-1").exists()

    execute(config, {**job, "attempt": 2}, lock_fd=7)
    assert downloads == [CHECKPOINT_KEY, CHECKPOINT_KEY]
    engine.assert_called_once()
    assert monitor.call_args.args[2]["resume_artifact_key"] == CHECKPOINT_KEY
    api.post.assert_called_with(
        "/v1/worker/jobs/first/complete", {"artifacts": [{"kind": "spz"}], "quality_score": None}
    )


def test_checkpoint_transfer_error_preserves_cause_and_cleans_partial_file(tmp_path):
    bucket = Mock()
    error = OSError(errno.ECONNRESET, "connection reset")

    def download(_key, destination):
        Path(destination).write_bytes(b"partial")
        raise error

    bucket.get_object_to_file.side_effect = download
    with pytest.raises(CheckpointTransferError) as failure:
        restore_archive(bucket, CHECKPOINT_KEY, tmp_path / "output")
    assert failure.value.__cause__ is error
    assert not (tmp_path / "output.resume.tar.gz").exists()


def test_execute_attempt_does_not_complete_after_upload_lease_loss(tmp_path, monkeypatch):
    events = (Event(), Event())
    bucket = Mock()
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", Mock(return_value=bucket))
    monkeypatch.setattr("rescene_worker.main.download_inputs", Mock(return_value=tmp_path / "input.mp4"))
    monkeypatch.setattr(
        "rescene_worker.main.subprocess.Popen", Mock(return_value=SimpleNamespace(returncode=0, pid=43210))
    )
    monkeypatch.setattr("rescene_worker.main.LogShipper", Mock())
    monkeypatch.setattr("rescene_worker.main.monitor_job", Mock())

    def lose_lease(_directory, _bucket, _prefix, check):
        events[1].set()
        check()

    monkeypatch.setattr("rescene_worker.main.artifacts", lose_lease)
    job = {
        "job_id": "first",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "attempt/",
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }
    api = Mock()
    with pytest.raises(LeaseLost):
        execute_attempt(api, "/first", job, tmp_path / "job", events, lock_fd=7)
    api.post.assert_not_called()


def test_execute_attempt_passes_gate_environment_to_engine(tmp_path, monkeypatch):
    events = (Event(), Event())
    bucket = Mock()
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", Mock(return_value=bucket))
    monkeypatch.setattr("rescene_worker.main.download_inputs", Mock(return_value=tmp_path / "input.mp4"))
    engine = Mock(return_value=SimpleNamespace(returncode=0, pid=43210))
    monkeypatch.setattr("rescene_worker.main.subprocess.Popen", engine)
    monkeypatch.setattr("rescene_worker.main.LogShipper", Mock())
    monkeypatch.setattr("rescene_worker.main.monitor_job", Mock())
    monkeypatch.setattr("rescene_worker.main.artifacts", Mock(return_value=[{"kind": "spz"}]))
    job = {
        "job_id": "first",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "job/",
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }
    gate_env = {"RESCENE_GPU_GATE_DIR": "/state/gpu-gate", "RESCENE_GPU_GATE_SLOTS": "2"}

    execute_attempt(Mock(), "/first", job, tmp_path / "job", events, lock_fd=7, gate_env=gate_env)

    kwargs = engine.call_args.kwargs
    assert kwargs["pass_fds"] == (7,)
    assert {key: kwargs["env"][key] for key in gate_env} == gate_env
    assert kwargs["env"]["PATH"] == os.environ["PATH"]


def test_failed_oss_archive_does_not_publish_a_resume_key(tmp_path, monkeypatch):
    run = tmp_path / "output"
    (run / "stages").mkdir(parents=True)
    (run / "stages" / "preprocess.json").write_text('{"status":"success"}', encoding="utf-8")
    monkeypatch.setattr("oss2.resumable_upload", Mock(side_effect=OSError("temporary OSS outage")))
    api = Mock()
    with pytest.raises(OSError, match="temporary OSS outage"):
        monitor_job(api, "/attempt", {"output_prefix": "job/"}, Mock(), run, Mock(), (Event(), Event()))
    api.post.assert_not_called()
    assert not (tmp_path / "output-preprocess.tar.gz").exists()
    assert (run / "stages" / "preprocess.json").is_file()


def test_stage_report_failure_is_retried_without_killing_the_engine(tmp_path, monkeypatch):
    import urllib.error

    run = tmp_path / "output"
    (run / "stages").mkdir(parents=True)
    (run / "stages" / "preprocess.json").write_text('{"status":"success"}', encoding="utf-8")
    monkeypatch.setattr("rescene_worker.main.archive_stage", Mock(return_value="job/checkpoints/preprocess.tar.gz"))
    error = urllib.error.HTTPError("https://api.example/attempt/stage", 422, "Unprocessable Entity", {}, None)
    posted = []

    def post(path, payload=None):
        posted.append(path)
        if len(posted) == 1:
            raise error
        return {}

    class Idle:
        def is_set(self):
            return False

        def wait(self, _timeout):
            return False

    api = Mock()
    api.post.side_effect = post
    process = Mock()
    process.poll.side_effect = [None, 0]

    monitor_job(api, "/attempt", {"job_id": "j1", "output_prefix": "job/"}, process, run, Mock(), (Idle(), Idle()))

    assert posted == ["/attempt/stage", "/attempt/stage"]


def _checkpoint_run(tmp_path):
    output = tmp_path / "output"
    (output / "stages").mkdir(parents=True)
    for name in ("preprocess", "geometry", "training", "export"):
        (output / "stages" / f"{name}.json").write_text('{"status":"success"}', encoding="utf-8")
    (output / "config.json").write_text('{"gsplat_steps": 2}', encoding="utf-8")
    (output / "input_manifest.json").write_text('{"frames": []}', encoding="utf-8")
    (output / "photometric_selection.json").write_text("{}", encoding="utf-8")
    (output / "sparse" / "0").mkdir(parents=True)
    (output / "sparse" / "0" / "points3D.bin").write_bytes(b"\0" * 16)
    for relative in ("stereo/a.bin", "images/b.jpg", "sparse/c.bin"):
        path = output / "dense" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"work tree")
    (output / "dense" / "fused.ply").write_bytes(b"fused cloud")
    (output / "dense" / "meshed-poisson.ply").write_bytes(b"mesh")
    (output / "gsplat").mkdir()
    (output / "gsplat" / "run.json").write_text('{"ply_step": 1, "eval_step": 1}', encoding="utf-8")
    (output / "gsplat" / "ply").mkdir()
    (output / "gsplat" / "ply" / "point_cloud_1.ply").write_bytes(b"ply fixture")
    for name in ("photometric_split.json", "geometry_frames.json", "metrics.json", "report.md"):
        (output / name).write_bytes(b"{}")
    (output / "scene.spz").write_bytes(b"spz fixture")
    return output


@pytest.mark.parametrize("stage", ["geometry", "training"])
def test_checkpoint_keeps_only_resume_dense_files(tmp_path, monkeypatch, stage):
    output = _checkpoint_run(tmp_path)
    stored = tmp_path / "stored.tar.gz"
    monkeypatch.setattr("oss2.resumable_upload", lambda _bucket, _key, path, **_kw: shutil.copyfile(path, stored))

    archive_stage(Mock(), output, "job/", stage)

    with tarfile.open(stored) as archive:
        names = set(archive.getnames())
    assert {"dense/fused.ply", "dense/meshed-poisson.ply"} <= names
    assert not [name for name in names if name.startswith(("dense/stereo", "dense/images", "dense/sparse"))]


def test_checkpoint_rejects_unknown_stage_before_creating_archive(tmp_path):
    with pytest.raises(ValueError, match="Unsupported checkpoint stage"):
        archive_stage(Mock(), tmp_path / "output", "job/", "export")
    assert not (tmp_path / "output-export.tar.gz").exists()


def test_successful_export_skips_checkpoint_but_preserves_deliverables(tmp_path, monkeypatch):
    output = _checkpoint_run(tmp_path)
    uploads = {}

    def upload(_bucket, key, path, **_kwargs):
        uploads[key] = Path(path).read_bytes()

    monkeypatch.setattr("oss2.resumable_upload", upload)
    bucket = Mock()
    api = Mock()
    process = Mock()
    process.poll.side_effect = [None, 0]
    cancelled = Mock()
    cancelled.is_set.return_value = False
    lost = Event()
    monitor_job(api, "/attempt", {"output_prefix": "job/"}, process, output, bucket, (cancelled, lost))
    published = artifacts(output, bucket, "job/", lambda: None)

    stage_payloads = [call.args[1] for call in api.post.call_args_list]
    assert [payload["stage"] for payload in stage_payloads] == ["preprocess", "geometry", "training", "export"]
    assert stage_payloads[-2]["resume_artifact_key"] == "job/checkpoints/training.tar.gz"
    assert stage_payloads[-1]["status"] == "success"
    assert stage_payloads[-1]["resume_artifact_key"] is None
    assert cancelled.wait.call_count == 1
    assert set(uploads) == {
        "job/checkpoints/preprocess.tar.gz",
        "job/checkpoints/geometry.tar.gz",
        "job/checkpoints/training.tar.gz",
        "job/artifacts/spz/scene.spz",
        "job/artifacts/metrics/metrics.json",
        "job/artifacts/report/report.md",
        "job/artifacts/ply/point_cloud_1.ply",
        "job/artifacts/dense/fused.ply",
        "job/artifacts/mesh/meshed-poisson.ply",
    }
    assert {item["kind"] for item in published} == {"spz", "metrics", "report", "ply", "dense", "mesh", "manifest"}
    manifest_bytes = (output / "manifest.json").read_bytes()
    bucket.put_object_from_file.assert_called_once()

    # Reconstruct the old export archive with the original members and compression.
    legacy = tmp_path / "output-export.tar.gz"
    names = (
        "config.json",
        "images",
        "input_manifest.json",
        "photometric_selection.json",
        "sparse",
        "dense/fused.ply",
        "dense/meshed-poisson.ply",
        "gsplat",
        "photometric_split.json",
        "geometry_frames.json",
        "scene.spz",
        "metrics.json",
        "report.md",
    )
    with tarfile.open(legacy, "w:gz", compresslevel=1) as archive:
        for name in sorted(names):
            path = output / name
            if path.exists():
                archive.add(path, arcname=name)
        for name in ("preprocess", "geometry", "training", "export"):
            archive.add(output / "stages" / f"{name}.json", arcname=f"stages/{name}.json")
    legacy_uploads = {**uploads, "job/checkpoints/export.tar.gz": legacy.read_bytes()}
    new_total = sum(map(len, uploads.values())) + len(manifest_bytes)
    old_total = sum(map(len, legacy_uploads.values())) + len(manifest_bytes)
    assert set(legacy_uploads) - set(uploads) == {"job/checkpoints/export.tar.gz"}
    assert old_total - new_total == len(legacy_uploads["job/checkpoints/export.tar.gz"]) > 0


def test_restored_checkpoint_includes_dense_resume_inputs(tmp_path, monkeypatch):
    output = _checkpoint_run(tmp_path)
    stored = tmp_path / "stored.tar.gz"
    monkeypatch.setattr("oss2.resumable_upload", lambda _bucket, _key, path, **_kw: shutil.copyfile(path, stored))
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: shutil.copyfile(stored, destination)
    key = archive_stage(bucket, output, "job/", "training")

    restored = tmp_path / "restored"
    restore_archive(bucket, key, restored)

    assert (restored / "dense" / "fused.ply").read_bytes() == b"fused cloud"
    assert (restored / "dense" / "meshed-poisson.ply").read_bytes() == b"mesh"
    assert not (restored / "dense" / "stereo").exists()


def test_failed_degraded_training_uploads_resume_checkpoint(tmp_path, monkeypatch):
    run = tmp_path / "output"
    (run / "stages").mkdir(parents=True)
    for name in ("preprocess", "geometry"):
        (run / "stages" / f"{name}.json").write_text('{"status":"success"}', encoding="utf-8")
    (run / "stages" / "training.json").write_text('{"status":"failed"}', encoding="utf-8")
    (run / "degradation.json").write_text(
        json.dumps({"stage": "training", "reason": "cuda_oom", "config": {"max_frames": 40}}), encoding="utf-8"
    )
    (run / "gsplat").mkdir()
    (run / "gsplat" / "partial.bin").write_bytes(b"partial output")
    stored = tmp_path / "stored.tar.gz"
    monkeypatch.setattr("oss2.resumable_upload", lambda _bucket, _key, path, **_kw: shutil.copyfile(path, stored))
    api = Mock()

    monitor_job(
        api,
        "/attempt",
        {"output_prefix": "job/"},
        SimpleNamespace(poll=lambda: 0),
        run,
        Mock(),
        (Event(), Event()),
    )

    payload = api.post.call_args_list[-1].args[1]
    assert payload["stage"] == "training"
    assert payload["resume_artifact_key"] == "job/checkpoints/training-degraded.tar.gz"
    with tarfile.open(stored) as archive:
        names = set(archive.getnames())
    assert "degradation.json" in names
    assert "stages/training.json" in names
    assert not [name for name in names if name == "gsplat" or name.startswith("gsplat/")]


def _write_checkpoint_archive(path, members, *, symlink=False):
    with tarfile.open(path, "w:gz") as archive:
        if symlink:
            member = tarfile.TarInfo("escape")
            member.type = tarfile.SYMTYPE
            member.linkname = "../../outside"
            archive.addfile(member)
        for name, payload in members:
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, BytesIO(payload))


def test_restore_legacy_export_checkpoint(tmp_path):
    source = tmp_path / "legacy.tar.gz"
    _write_checkpoint_archive(
        source,
        [
            ("photometric_selection.json", b"{}"),
            ("photometric_split.json", b"{}"),
            ("geometry_frames.json", b"{}"),
            ("input_manifest.json", VALID_CHECKPOINT_MANIFEST),
            ("images/view.jpg", b"checkpoint image"),
            ("stages/export.json", b'{"status":"success"}'),
            ("scene.spz", b"legacy scene"),
        ],
    )
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: shutil.copyfile(source, destination)
    key = "job/checkpoints/export.tar.gz"
    restore_archive(bucket, key, tmp_path / "restored")
    assert (tmp_path / "restored" / "scene.spz").read_bytes() == b"legacy scene"
    assert is_resumed_stage({"resume_artifact_key": key}, "training")
    assert is_resumed_stage({"resume_artifact_key": key}, "export")


@pytest.mark.parametrize("damage", ["crc", "truncated", "unsafe"])
def test_execute_attempt_cleanly_restarts_structural_checkpoint_damage(tmp_path, monkeypatch, damage):
    source = tmp_path / "checkpoint.tar.gz"
    members = [
        ("photometric_selection.json", b"{}"),
        ("input_manifest.json", VALID_CHECKPOINT_MANIFEST),
        ("images/view.jpg", b"checkpoint image"),
        ("stages/preprocess.json", b'{"status":"success"}'),
    ]
    _write_checkpoint_archive(source, [] if damage == "unsafe" else members, symlink=damage == "unsafe")
    if damage == "unsafe":
        _write_checkpoint_archive(source, members, symlink=True)
    else:
        payload = bytearray(source.read_bytes())
        if damage == "crc":
            payload[-8] ^= 0xFF
        else:
            payload = payload[: len(payload) // 2]
        source.write_bytes(bytes(payload))
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: shutil.copyfile(source, destination)
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", Mock(return_value=bucket))
    monkeypatch.setattr(
        "rescene_worker.main.download_inputs",
        Mock(side_effect=lambda _bucket, _assets, input_dir, _events: input_dir / "input.mp4"),
    )
    start_engine = Mock(return_value=SimpleNamespace(returncode=0, pid=43210))
    monkeypatch.setattr("rescene_worker.main.subprocess.Popen", start_engine)
    monkeypatch.setattr("rescene_worker.main.LogShipper", Mock())
    monkeypatch.setattr("rescene_worker.main.monitor_job", Mock())
    monkeypatch.setattr("rescene_worker.main.artifacts", Mock(return_value=[{"kind": "spz"}]))
    job = {
        "job_id": "damaged",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "projects/p/jobs/damaged/attempts/1/",
        "resume_artifact_key": "projects/p/jobs/damaged/attempts/1/checkpoints/training.tar.gz",
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }
    api = Mock()
    job_dir = tmp_path / "damaged" / "attempt-1"
    execute_attempt(api, "/damaged", job, job_dir, (Event(), Event()), lock_fd=7)

    start_engine.assert_called_once()
    spec = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    assert spec["resume"] is False
    assert not (job_dir / "output.resume.tar.gz").exists()


def test_execute_attempt_retries_disk_full_checkpoint_failure(tmp_path, monkeypatch):
    source = tmp_path / "checkpoint.tar.gz"
    _write_checkpoint_archive(source, [("photometric_selection.json", b"{}")])
    bucket = Mock()
    bucket.get_object_to_file.side_effect = lambda _key, destination: shutil.copyfile(source, destination)
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", Mock(return_value=bucket))
    monkeypatch.setattr(
        "rescene_worker.main.download_inputs",
        Mock(side_effect=lambda _bucket, _assets, input_dir, _events: input_dir / "input.mp4"),
    )
    start_engine = Mock()
    monkeypatch.setattr("rescene_worker.main.subprocess.Popen", start_engine)

    def no_space(_self, _path, *args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "extractall", no_space)
    job = {
        "job_id": "full",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "projects/p/jobs/full/attempts/1/",
        "resume_artifact_key": "projects/p/jobs/full/attempts/1/checkpoints/training.tar.gz",
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }
    with pytest.raises(OSError) as failure:
        execute_attempt(Mock(), "/full", job, tmp_path / "full" / "attempt-1", (Event(), Event()), lock_fd=7)
    assert failure.value.errno == errno.ENOSPC
    start_engine.assert_not_called()


def test_log_shipper_tails_incrementally(tmp_path):
    from rescene_worker.logs import LogShipper

    log_path = tmp_path / "worker.log"
    stage_dir = tmp_path / "logs"
    stage_dir.mkdir()
    log_path.write_text("", encoding="utf-8")

    shipped: list[tuple[str, dict]] = []

    class Recorder:
        def post(self, path, payload=None):
            shipped.append((path, payload))
            return {}

    shipper = LogShipper(Recorder(), "/v1/worker/jobs/j1", 2, lambda: [log_path, *sorted(stage_dir.glob("*.log"))])

    with log_path.open("a", encoding="utf-8") as handle:
        handle.write("colmap started\nsparse warning\nhalf")
    assert shipper.drain() == [
        {"level": "info", "message": "colmap started"},
        {"level": "warning", "message": "sparse warning"},
    ]

    with log_path.open("a", encoding="utf-8") as handle:
        handle.write("-line done\n\nTraceback: boom\n")
    assert shipper.drain() == [
        {"level": "info", "message": "half-line done"},
        {"level": "error", "message": "Traceback: boom"},
    ]
    assert shipper.drain() == []

    (stage_dir / "gsplat.log").write_text("gsplat iters 1\n", encoding="utf-8")
    assert shipper.drain() == [{"level": "info", "message": "gsplat iters 1"}]

    log_path.write_text("truncated\n", encoding="utf-8")
    assert shipper.drain() == [{"level": "info", "message": "truncated"}]

    log_path.write_text("y" * 5000 + "\n", encoding="utf-8")
    assert [len(line["message"]) for line in shipper.drain()] == [4000]

    shipper.ship([{"level": "info", "message": f"line {index}"} for index in range(450)])
    assert [len(payload["lines"]) for _, payload in shipped] == [200, 200, 50]
    assert shipped[0][0] == "/v1/worker/jobs/j1/logs"
    assert shipped[0][1]["attempt"] == 2

    class Broken:
        def post(self, path, payload=None):
            raise OSError("api down")

    LogShipper(Broken(), "/v1/worker/jobs/j1", 1, lambda: [log_path]).ship([{"level": "info", "message": "x"}])

    flushed: list[str] = []

    class Collector:
        def post(self, path, payload=None):
            flushed.extend(line["message"] for line in payload["lines"])
            return {}

    log_path.write_text("final words\n", encoding="utf-8")
    flusher = LogShipper(Collector(), "/v1/worker/jobs/j1", 1, lambda: [log_path], interval=30.0)
    flusher.start()
    flusher.stop()
    assert flushed == ["final words"]


@pytest.mark.parametrize(
    ("marker", "expected_code", "expected_message"),
    [
        ("Input media cannot be reconstructed: 2 selected frame(s)", "INVALID_INPUT", None),
        (None, "ENGINE_FAILED", "Engine failed"),
    ],
)
def test_engine_failure_uses_the_invalid_input_marker(tmp_path, monkeypatch, marker, expected_code, expected_message):
    monkeypatch.setattr("rescene_worker.main.oss2.Bucket", Mock())
    monkeypatch.setattr(
        "rescene_worker.main.download_inputs",
        Mock(side_effect=lambda _bucket, _assets, input_dir, _events: input_dir / "input.jpg"),
    )
    process = Mock(returncode=1, pid=4321)
    monkeypatch.setattr("rescene_worker.main.subprocess.Popen", Mock(return_value=process))

    def engine(_api, _endpoint, _job, _process, output_dir, _bucket, _events):
        if marker is not None:
            (output_dir / "input-error.json").write_text(
                json.dumps({"error_code": "INVALID_INPUT", "message": marker}, ensure_ascii=False),
                encoding="utf-8",
            )

    monkeypatch.setattr("rescene_worker.main.monitor_job", engine)
    api = Mock()
    job = {
        "job_id": "degenerate",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "projects/p/jobs/degenerate/attempts/1/",
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }

    execute_attempt(
        api,
        "/v1/worker/jobs/degenerate",
        job,
        tmp_path / "degenerate" / "attempt-1",
        (Event(), Event()),
        lock_fd=7,
    )

    failures = [call for call in api.post.call_args_list if call.args[0].endswith("/fail")]
    assert failures[-1].args[1]["error_code"] == expected_code
    assert failures[-1].args[1]["retryable"] is False
    assert failures[-1].args[1]["error_message"] == (marker if expected_message is None else expected_message)


def test_unexpected_attempt_error_is_reported_without_killing_the_worker(tmp_path, monkeypatch):
    monkeypatch.setattr("rescene_worker.main.execute_attempt", Mock(side_effect=ValueError("malformed metrics")))
    api = Mock()
    monkeypatch.setattr("rescene_worker.main.Api", Mock(return_value=api))

    @contextmanager
    def lease(_api, _endpoint):
        yield (Event(), Event())

    monkeypatch.setattr("rescene_worker.main.lease_watch", lease)
    config = SimpleNamespace(work_root=tmp_path.resolve())
    job = {
        "job_id": "unexpected",
        "profile": "fast",
        "attempt": 1,
        "assets": [],
        "output_prefix": "job/",
        "oss": {"endpoint": "oss.example", "bucket": "fixture"},
    }

    execute(config, job, lock_fd=7)

    api.post.assert_called_once_with(
        "/v1/worker/jobs/unexpected/fail",
        {"error_code": "ENGINE_FAILED", "error_message": "ENGINE_FAILED", "retryable": False},
    )
    assert not (tmp_path / "unexpected" / "attempt-1").exists()
