import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from rescene import gpu_gate, pipeline

HOLD_SCRIPT = """
import sys, time
from pathlib import Path
from rescene.gpu_gate import gpu_stage

flag, exited = sys.argv[1:3]
with gpu_stage("training", 1000):
    Path(flag).write_text(str(time.time()), encoding="utf-8")
    time.sleep(0.6)
Path(exited).write_text(str(time.time()), encoding="utf-8")
"""

WAIT_SCRIPT = """
import sys, time
from pathlib import Path
from rescene.gpu_gate import gpu_stage

flag, entered = sys.argv[1:3]
deadline = time.time() + 10
while not Path(flag).exists():
    if time.time() > deadline:
        raise SystemExit("holder never entered the gate")
    time.sleep(0.01)
with gpu_stage("training", 1000):
    Path(entered).write_text(str(time.time()), encoding="utf-8")
"""


@pytest.fixture(autouse=True)
def clean_gate_environment(monkeypatch):
    for name in (gpu_gate.GATE_DIR_ENV, gpu_gate.GATE_SLOTS_ENV, gpu_gate.GATE_BUDGET_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(f"{gpu_gate.STAGE_VRAM_ENV_PREFIX}TRAINING", raising=False)


def _configure(monkeypatch, tmp_path, *, slots, budget=None):
    gate = tmp_path / "gate"
    monkeypatch.setenv(gpu_gate.GATE_DIR_ENV, str(gate))
    monkeypatch.setenv(gpu_gate.GATE_SLOTS_ENV, str(slots))
    if budget is not None:
        monkeypatch.setenv(gpu_gate.GATE_BUDGET_ENV, str(budget))
    return gate


class _Run:
    def __init__(self, stage, vram_mb, *, log_path=None):
        self.stage = stage
        self.vram_mb = vram_mb
        self.log_path = log_path
        self.entered = threading.Event()
        self.release = threading.Event()
        self.start = None
        self.end = None

    def __call__(self):
        with gpu_gate.gpu_stage(self.stage, self.vram_mb, log_path=self.log_path):
            self.start = time.monotonic()
            self.entered.set()
            self.release.wait(timeout=10)
            self.end = time.monotonic()

    def join(self):
        self.release.set()
        self.thread.join(timeout=10)
        assert not self.thread.is_alive()


def _start(run):
    run.thread = threading.Thread(target=run)
    run.thread.start()
    assert run.entered.wait(timeout=10)
    return run


def test_gate_without_directory_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setenv(gpu_gate.GATE_SLOTS_ENV, "1")
    monkeypatch.setenv(gpu_gate.GATE_BUDGET_ENV, "1")
    marker = tmp_path / "body"

    with gpu_gate.gpu_stage("training"):
        marker.write_text("ran", encoding="utf-8")

    assert marker.read_text(encoding="utf-8") == "ran"
    assert list(tmp_path.iterdir()) == [marker]


@pytest.mark.parametrize("budget", [None, "0", "invalid"])
def test_multiple_slots_require_a_positive_vram_budget(tmp_path, monkeypatch, budget):
    gate = _configure(monkeypatch, tmp_path, slots=2, budget=budget)

    with pytest.raises(ValueError, match=gpu_gate.GATE_BUDGET_ENV), gpu_gate.gpu_stage("geometry"):
        pytest.fail("admitted a GPU stage without a valid budget")

    assert not gate.exists()


def test_single_slot_serializes_threads(tmp_path, monkeypatch):
    _configure(monkeypatch, tmp_path, slots=1)
    intervals = []
    lock = threading.Lock()

    def worker():
        with gpu_gate.gpu_stage("training", 1000):
            start = time.monotonic()
            time.sleep(0.25)
            with lock:
                intervals.append((start, time.monotonic()))

    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker)
    first.start()
    time.sleep(0.05)
    second.start()
    first.join(timeout=10)
    second.join(timeout=10)

    assert len(intervals) == 2
    ordered = sorted(intervals)
    assert ordered[0][1] <= ordered[1][0]


def test_two_slots_allow_overlap_until_the_budget_is_full(tmp_path, monkeypatch):
    _configure(monkeypatch, tmp_path, slots=2, budget=1000)
    first = _start(_Run("geometry", 400))
    second = _start(_Run("geometry", 400))
    third = _Run("dense", 300)
    thread = threading.Thread(target=third)
    thread.start()
    assert not third.entered.wait(timeout=0.25)
    first.join()
    second.join()
    assert third.entered.wait(timeout=5)
    third.release.set()
    thread.join(timeout=10)

    assert (
        sorted([first, second], key=lambda run: run.start)[0].end
        > sorted([first, second], key=lambda run: run.start)[1].start
    )
    assert third.start >= min(first.end, second.end)


def test_fifo_prevents_small_stages_from_starving_a_large_one(tmp_path, monkeypatch):
    _configure(monkeypatch, tmp_path, slots=2, budget=1000)
    first = _start(_Run("geometry", 400))
    second = _start(_Run("geometry", 400))

    large = _Run("training", 900)
    large_thread = threading.Thread(target=large)
    large_thread.start()
    assert not large.entered.wait(timeout=0.2)

    small = _Run("dense", 100)
    small_thread = threading.Thread(target=small)
    small_thread.start()
    assert not small.entered.wait(timeout=0.2)

    first.join()
    # 400 MiB are still reserved: the large stage does not fit, and the small
    # one that would fit must keep queueing behind it.
    assert not large.entered.wait(timeout=0.2)
    assert not small.entered.wait(timeout=0.2)

    second.join()
    assert large.entered.wait(timeout=5)
    large.release.set()
    large_thread.join(timeout=10)
    assert small.entered.wait(timeout=5)
    small.release.set()
    small_thread.join(timeout=10)

    assert large.start <= small.start


def test_oversized_stage_runs_alone(tmp_path, monkeypatch):
    _configure(monkeypatch, tmp_path, slots=2, budget=1000)
    small = _start(_Run("geometry", 100))
    large = _Run("training", 5000)
    thread = threading.Thread(target=large)
    thread.start()
    assert not large.entered.wait(timeout=0.25)

    small.join()
    assert large.entered.wait(timeout=5)
    assert large.start >= small.end
    large.release.set()
    thread.join(timeout=10)


def test_dead_pid_reservation_is_reclaimed(tmp_path, monkeypatch):
    gate = _configure(monkeypatch, tmp_path, slots=1, budget=30000)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = dead.pid
    dead.wait()
    gate.mkdir(parents=True)
    (gate / gpu_gate.LEDGER_FILE).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "next_seq": 1,
                "reservations": [
                    {"token": "dead", "pid": dead_pid, "stage": "training", "mb": 30000, "since": time.time()}
                ],
                "waiters": [],
            }
        ),
        encoding="utf-8",
    )

    started = time.monotonic()
    with gpu_gate.gpu_stage("geometry", 1000):
        pass

    assert time.monotonic() - started < 1.0
    ledger = json.loads((gate / gpu_gate.LEDGER_FILE).read_text(encoding="utf-8"))
    assert ledger["reservations"] == []


def test_stage_estimate_override_and_wait_log(tmp_path, monkeypatch):
    _configure(monkeypatch, tmp_path, slots=1)
    monkeypatch.setenv(f"{gpu_gate.STAGE_VRAM_ENV_PREFIX}TRAINING", "1234")
    holder = _start(_Run("geometry", 5000))
    log_path = tmp_path / "logs" / "training.log"
    observed = {}

    def waiter():
        with gpu_gate.gpu_stage("training", log_path=log_path):
            observed["reservations"] = json.loads(
                (tmp_path / "gate" / gpu_gate.LEDGER_FILE).read_text(encoding="utf-8")
            )["reservations"]

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.2)
    holder.join()
    thread.join(timeout=10)

    assert [(entry["stage"], entry["mb"]) for entry in observed["reservations"]] == [("training", 1234)]
    log = log_path.read_text(encoding="utf-8")
    assert "[gpu-gate] training waited" in log


def test_exception_inside_stage_releases_the_reservation(tmp_path, monkeypatch):
    _configure(monkeypatch, tmp_path, slots=1)

    def run_stage():
        with gpu_gate.gpu_stage("training", 900):
            raise RuntimeError("stage failed")

    with pytest.raises(RuntimeError, match="stage failed"):
        run_stage()

    started = time.monotonic()
    with gpu_gate.gpu_stage("geometry", 900):
        pass
    assert time.monotonic() - started < 1.0


def test_two_processes_never_share_the_gate(tmp_path, monkeypatch):
    gate = _configure(monkeypatch, tmp_path, slots=1, budget=2000)
    env = os.environ | {"PYTHONPATH": str(Path(gpu_gate.__file__).resolve().parents[1])}
    flag = tmp_path / "holder-entered"
    exited = tmp_path / "holder-exited"
    entered = tmp_path / "waiter-entered"

    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_SCRIPT, str(flag), str(exited)],
        env=env,
        cwd=tmp_path,
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", WAIT_SCRIPT, str(flag), str(entered)],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    finally:
        assert holder.wait(timeout=30) == 0

    assert float(entered.read_text(encoding="utf-8")) >= float(exited.read_text(encoding="utf-8")) - 0.05
    assert gate.is_dir()


def test_gate_opens_before_geometry_marks_the_stage_running(tmp_path, monkeypatch):
    source = tmp_path / "input"
    source.mkdir()
    (source / "frame.jpg").touch()
    output = tmp_path / "output"
    observed = []
    monkeypatch.setattr(pipeline, "_environment", lambda root: {})
    monkeypatch.setattr(
        pipeline,
        "preprocess_input",
        lambda path, dest, **kwargs: (dest / "input_manifest.json").write_text('{"settings":{"seed":42}}'),
    )

    @contextmanager
    def fake_gate(stage, vram_mb=None, *, log_path=None):
        state = output / "stages" / f"{stage}.json"
        observed.append((stage, json.loads(state.read_text(encoding="utf-8"))["status"] if state.exists() else None))
        yield

    def fail(*args, **kwargs):
        raise RuntimeError("geometry failed")

    monkeypatch.setattr(pipeline, "gpu_stage", fake_gate)
    monkeypatch.setattr(pipeline, "run_command", fail)

    with pytest.raises(RuntimeError, match="geometry failed"):
        pipeline.run_pipeline("quality", source, "order", output_dir=output)

    assert observed == [("geometry", None)]


def test_restored_checkpoints_never_enter_the_gate(tmp_path, monkeypatch):
    run = tmp_path / "resume"
    (run / "stages").mkdir(parents=True)
    (run / "scene.spz").write_bytes(b"scene")
    for name in ("preprocess", "geometry", "training", "export"):
        (run / "stages" / f"{name}.json").write_text('{"status":"success"}', encoding="utf-8")
    (run / "input_manifest.json").write_text(
        json.dumps({"settings": {"seed": 42}, "counts": {}, "frames": []}), encoding="utf-8"
    )
    (run / "images").mkdir()
    (run / "images" / "000000.jpg").write_bytes(b"image")
    (run / "photometric_selection.json").write_text("{}", encoding="utf-8")
    (run / "sparse" / "0").mkdir(parents=True)
    (run / "sparse" / "0" / "points3D.bin").write_bytes(b"\0" * 9)
    (run / "gsplat").mkdir()
    (run / "gsplat" / "photometric_views.json").write_text("{}", encoding="utf-8")
    (run / "gsplat" / "run.json").write_text("{}", encoding="utf-8")
    for name in ("photometric_split.json", "geometry_frames.json"):
        (run / name).write_text("{}", encoding="utf-8")
    observed = []

    @contextmanager
    def fake_gate(stage, vram_mb=None, *, log_path=None):
        observed.append(stage)
        yield

    monkeypatch.setattr(pipeline, "gpu_stage", fake_gate)
    monkeypatch.setattr(pipeline, "_environment", lambda root: {})
    monkeypatch.setattr(pipeline, "collect_metrics", lambda *args: {"total_seconds": 1.0})
    monkeypatch.setattr(pipeline, "write_report", lambda *args: None)

    pipeline.run_pipeline("balanced", tmp_path / "input", "resume", resume=True, output_dir=run)

    assert observed == []
