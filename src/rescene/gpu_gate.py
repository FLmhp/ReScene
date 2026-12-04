"""Cross-process admission control for GPU-heavy reconstruction stages.

A worker may hold several jobs at once; this module is the engine-side half of
that contract. Every process that enters a GPU stage reserves capacity in a
ledger before it starts and removes the reservation when the stage exits. The
ledger lives in a directory shared by all jobs of one worker and is guarded by
an exclusive file lock, so admission is FIFO across processes: a waiter keeps
its queue position until it is admitted, which keeps a stream of small stages
from starving a large one.

Without ``RESCENE_GPU_GATE_DIR`` the gate is a no-op, so CLI and development
runs are unchanged. When enabled:

``RESCENE_GPU_GATE_DIR``
    Directory holding ``ledger.json`` and ``ledger.lock``.
``RESCENE_GPU_GATE_SLOTS``
    Maximum number of stages inside the gate at once (default 1).
``RESCENE_GPU_VRAM_BUDGET_MB``
    Estimated reservation limit in MiB; required with more than one slot.
``RESCENE_GPU_VRAM_MB_<STAGE>``
    Estimate override for one stage name, upper-cased (e.g. TRAINING).

Geometry and training defaults use sampled RTX 5090 peaks with headroom for
the tested scenes, not hard memory limits. An oversized stage can run alone
instead of waiting indefinitely.
"""

from __future__ import annotations

import ctypes
import json
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:  # POSIX workers
    import fcntl
except ImportError:  # pragma: no cover - Windows development hosts
    fcntl = None
try:  # Windows development hosts
    import msvcrt
except ImportError:  # pragma: no cover - POSIX workers
    msvcrt = None


GATE_DIR_ENV = "RESCENE_GPU_GATE_DIR"
GATE_SLOTS_ENV = "RESCENE_GPU_GATE_SLOTS"
GATE_BUDGET_ENV = "RESCENE_GPU_VRAM_BUDGET_MB"
STAGE_VRAM_ENV_PREFIX = "RESCENE_GPU_VRAM_MB_"

LEDGER_FILE = "ledger.json"
LOCK_FILE = "ledger.lock"
POLL_SECONDS = 0.1
LOCK_RETRY_SECONDS = 0.02
WAIT_LOG_SECONDS = 0.1

# FAST geometry reached 19,625 MiB with 38 DSLR frames; two such geometries
# without a budget caused CUDA OOM. Training reached 4,747 MiB. Larger or
# different inputs can exceed these estimates. Dense reuse is uncalibrated.
DEFAULT_STAGE_VRAM_MB = {
    "geometry": 20_480,
    "training": 6_144,
    "dense": 12_288,
}
DEFAULT_UNKNOWN_STAGE_VRAM_MB = 8_192

if os.name == "nt":  # pragma: no cover - exercised on the Windows development host
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _KERNEL32.OpenProcess.restype = ctypes.c_void_p
    _KERNEL32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _KERNEL32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    _KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]
    _SYNCHRONIZE_AND_QUERY = 0x00100000 | 0x00001000
    _STILL_ACTIVE = 259
    _ERROR_ACCESS_DENIED = 5
else:
    _KERNEL32 = None


def _gate_dir() -> Path | None:
    value = os.environ.get(GATE_DIR_ENV, "").strip()
    return Path(value) if value else None


def _env_int(name: str, default: int | None) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def stage_vram_mb(stage: str) -> int:
    """Return the VRAM estimate for one stage, honouring its env override."""
    override = _env_int(f"{STAGE_VRAM_ENV_PREFIX}{stage.upper().replace('-', '_')}", None)
    if override is not None:
        return override
    return DEFAULT_STAGE_VRAM_MB.get(stage, DEFAULT_UNKNOWN_STAGE_VRAM_MB)


def _pid_alive(pid: int) -> bool:
    """Return whether ``pid`` still names a live process, pruning crash leftovers."""
    if pid <= 0:
        return False
    if os.name == "nt":
        # A process object outlives the process while any handle to it is open,
        # so OpenProcess alone cannot tell an exited child from a running one.
        handle = _KERNEL32.OpenProcess(_SYNCHRONIZE_AND_QUERY, 0, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_uint32()
            if not _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            _KERNEL32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _empty_ledger() -> dict[str, Any]:
    return {"schema_version": 1, "next_seq": 0, "reservations": [], "waiters": []}


def _read_ledger(directory: Path) -> dict[str, Any]:
    try:
        ledger = json.loads((directory / LEDGER_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty_ledger()
    if (
        not isinstance(ledger, dict)
        or ledger.get("schema_version") != 1
        or not isinstance(ledger.get("reservations"), list)
        or not isinstance(ledger.get("waiters"), list)
        or not isinstance(ledger.get("next_seq"), int)
    ):
        return _empty_ledger()
    return ledger


def _write_ledger(directory: Path, ledger: dict[str, Any]) -> None:
    staging = directory / f".{LEDGER_FILE}.tmp-{os.getpid()}"
    staging.write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(staging, directory / LEDGER_FILE)


@contextmanager
def _gate_lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / LOCK_FILE
    if fcntl is not None:
        with path.open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return
    if msvcrt is None:  # pragma: no cover - no locking primitive on this platform
        raise RuntimeError("No file locking primitive is available")
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(LOCK_RETRY_SECONDS)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _prune(ledger: dict[str, Any]) -> None:
    for key in ("reservations", "waiters"):
        ledger[key] = [
            entry
            for entry in ledger[key]
            if isinstance(entry, dict) and isinstance(entry.get("pid"), int) and _pid_alive(entry["pid"])
        ]


def _fits(reservations: list[dict[str, Any]], mb: int, slots: int, budget: int | None) -> bool:
    if len(reservations) >= slots:
        return False
    if budget is None or not reservations:
        # An empty gate always admits one stage, even one larger than the budget.
        return True
    return sum(int(entry.get("mb", 0)) for entry in reservations) + mb <= budget


def _acquire(directory: Path, *, token: str, stage: str, mb: int, slots: int, budget: int | None) -> float:
    """Reserve a slot, waiting in FIFO order; return the seconds spent waiting."""
    started = time.monotonic()
    while True:
        with _gate_lock(directory):
            ledger = _read_ledger(directory)
            _prune(ledger)
            waiter = next((entry for entry in ledger["waiters"] if entry.get("token") == token), None)
            if waiter is None:
                ledger["next_seq"] += 1
                waiter = {
                    "token": token,
                    "pid": os.getpid(),
                    "stage": stage,
                    "mb": mb,
                    # Wall clock: monotonic clocks are not comparable across processes.
                    "since": time.time(),
                    "seq": ledger["next_seq"],
                }
                ledger["waiters"].append(waiter)
            earlier = any(entry.get("seq", 0) < waiter["seq"] for entry in ledger["waiters"])
            if not earlier and _fits(ledger["reservations"], mb, slots, budget):
                ledger["waiters"].remove(waiter)
                ledger["reservations"].append({key: waiter[key] for key in ("token", "pid", "stage", "mb", "since")})
                _write_ledger(directory, ledger)
                return time.monotonic() - started
            _write_ledger(directory, ledger)
        time.sleep(POLL_SECONDS)


def _release(directory: Path, token: str) -> None:
    with _gate_lock(directory):
        ledger = _read_ledger(directory)
        ledger["reservations"] = [entry for entry in ledger["reservations"] if entry.get("token") != token]
        ledger["waiters"] = [entry for entry in ledger["waiters"] if entry.get("token") != token]
        _write_ledger(directory, ledger)


def _log_wait(log_path: Path | None, stage: str, mb: int, waited: float) -> None:
    if log_path is None or waited < WAIT_LOG_SECONDS:
        return
    line = f"[gpu-gate] {stage} waited {waited:.1f}s for a GPU slot ({mb} MiB)\n"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(line)
    except OSError:
        # A diagnostic line must never fail the stage it describes.
        pass


@contextmanager
def gpu_stage(stage: str, vram_mb: int | None = None, *, log_path: Path | None = None) -> Iterator[None]:
    """Hold a GPU admission reservation for ``stage`` for the duration of the block.

    Without ``RESCENE_GPU_GATE_DIR`` this is a no-op. ``log_path`` is the stage's
    existing log file, used only to record how long the job had to wait here.
    """
    directory = _gate_dir()
    if directory is None:
        yield
        return
    slots = _env_int(GATE_SLOTS_ENV, 1) or 1
    budget = _env_int(GATE_BUDGET_ENV, None)
    if slots > 1 and budget is None:
        raise ValueError(f"{GATE_BUDGET_ENV} must be a positive integer when {GATE_SLOTS_ENV} exceeds 1")
    mb = stage_vram_mb(stage) if vram_mb is None else vram_mb
    token = uuid.uuid4().hex
    waited = _acquire(directory, token=token, stage=stage, mb=mb, slots=slots, budget=budget)
    try:
        _log_wait(log_path, stage, mb, waited)
        yield
    finally:
        _release(directory, token)
