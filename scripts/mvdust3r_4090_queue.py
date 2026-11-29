"""Sequential VGGT / MV-DUSt3R+ queue for the isolated 4090 host.

The queue is deliberately boring: one GPU child at a time, one lock
(`D/.gpu.lock`), one fixed absolute deadline, and an append-only record of every
command, exit status and input hash. It waits for the bootstrap, VGGT checkpoint
and MV environment markers, but never waits for an A100 marker.

Work is split into objectives. An objective is one scene and one training budget
(100-step smoke or 7000-step comparison) with two legs: VGGT and MV-DUSt3R+.
The VGGT leg always runs first. When the MV environment is not ready the queue
moves on to other VGGT objectives instead of idling. A 12-view CUDA OOM switches
the objective to an 8-view paired rerun in fresh directories; an 8-view OOM is
terminal.

Run names are stable and shared with any manually launched trial:
`runs/<scene>-<backend>-<views>-<steps>`. The first queued trial is therefore
`runs/golden-kitchen-vggt-12-100`. Existing directories are never overwritten:
an incomplete directory is left as evidence and the next attempt gets `-a2`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_WORKDIR = Path("/root/autodl-tmp/rescene-mv4090")
# 30 h campaign budget anchored at the earliest A100 launcher start.
DEFAULT_DEADLINE_EPOCH = 1_795_985_838.0
SMOKE_STEPS = 100
FULL_STEPS = 7000
PREFERRED_VIEWS = 12
FALLBACK_VIEWS = 8
MIN_12_VIEW_SECONDS = 6 * 60 * 60
MIN_RUN_SECONDS = 4 * 60 * 60
DEFAULT_POLL_SECONDS = 60.0
DEFAULT_READY_TIMEOUT_SECONDS = 30 * 60.0
DEFAULT_GPU_FREE_TIMEOUT_SECONDS = 10 * 60.0
DEFAULT_SEED = 42

MV_WEIGHTS_SHA256 = "418118dc4c01d18c7420dff6e911b4a4b874dbd244b99f1f5cbd0005f96de97b"
MV_WEIGHTS_BYTES = 7_938_711_245
MV_REPO_COMMIT = "5322fcf3acfaad695d4aba1a44563c3a1c8f8979"

IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})
OOM_MARKERS = (
    b"cuda out of memory",
    b"cuda error: out of memory",
    b"torch.cuda.outofmemoryerror",
    b"cublas_status_alloc_failed",
    b"cudnn_status_alloc_failed",
    b"cuda_error_out_of_memory",
)
TRACKED_ENV = (
    "RESCENE_ROOT",
    "PYTHONPATH",
    "TORCH_HOME",
    "LD_LIBRARY_PATH",
    "CUDA_VISIBLE_DEVICES",
    "OMP_NUM_THREADS",
)
TERMINAL_LEG_FAILURES = frozenset({"failed", "failed_oom", "deadline", "blocked_12", "blocked_8"})

EXIT_COMPLETE = 0
EXIT_UNEXPECTED = 1
EXIT_BLOCKED = 3
EXIT_DEADLINE = 4
EXIT_FAILURE = 5
EXIT_OOM_8 = 6
EXIT_GPU_BUSY = 7


class QueueError(RuntimeError):
    """A visible, non-retryable queue failure."""


class EnvironmentBlocked(QueueError):
    """A prerequisite is missing or has an unexpected hash/commit."""


class GpuBusyError(QueueError):
    """A foreign GPU compute process did not release the device in time."""


class DeadlineReached(QueueError):
    """The fixed absolute deadline would be crossed."""


@dataclass(frozen=True)
class SceneSpec:
    name: str
    input_rel: Path
    expected_images: int


SCENES = {
    "golden-kitchen": SceneSpec("golden-kitchen", Path("data/golden-kitchen/images"), 25),
    "playground": SceneSpec("playground", Path("data/playground/80"), 80),
}


@dataclass(frozen=True)
class Objective:
    objective_id: str
    scene: str
    steps: int
    order: int
    smoke: bool
    tag: str = ""
    external_vggt: bool = False
    depends_on: str | None = None


OBJECTIVES = (
    Objective("gk-smoke", "golden-kitchen", SMOKE_STEPS, 10, True),
    Objective("gk-full", "golden-kitchen", FULL_STEPS, 20, False),
    Objective(
        "pg-depth11-smoke",
        "playground",
        SMOKE_STEPS,
        23,
        True,
        tag="depth11",
        external_vggt=True,
    ),
    Objective(
        "pg-depth15-smoke",
        "playground",
        SMOKE_STEPS,
        25,
        True,
        tag="depth15",
        external_vggt=True,
    ),
    # depth10 is a low-confidence boundary diagnostic, never a default baseline.
    Objective(
        "pg-depth10-smoke",
        "playground",
        SMOKE_STEPS,
        27,
        True,
        tag="depth10",
        external_vggt=True,
    ),
    Objective("pg-smoke", "playground", SMOKE_STEPS, 30, True),
    Objective("pg-full", "playground", FULL_STEPS, 40, False),
    Objective(
        "pg-depth15-full",
        "playground",
        FULL_STEPS,
        45,
        False,
        tag="depth15",
        external_vggt=True,
        depends_on="pg-depth15-smoke",
    ),
    Objective(
        "pg-depth11-full",
        "playground",
        FULL_STEPS,
        47,
        False,
        tag="depth11",
        external_vggt=True,
        depends_on="pg-depth11-smoke",
    ),
    Objective(
        "pg-depth10-full",
        "playground",
        FULL_STEPS,
        49,
        False,
        tag="depth10",
        external_vggt=True,
        depends_on="pg-depth10-smoke",
    ),
)
OBJECTIVE_BY_ID = {objective.objective_id: objective for objective in OBJECTIVES}


@dataclass(frozen=True)
class Budget:
    remaining_seconds: float

    @property
    def zone(self) -> str:
        if self.remaining_seconds < MIN_RUN_SECONDS:
            return "stop"
        if self.remaining_seconds < MIN_12_VIEW_SECONDS:
            return "smoke8"
        return "normal"


@dataclass(frozen=True)
class Action:
    objective: Objective
    leg: str
    views: int


@dataclass(frozen=True)
class Selection:
    action: Action | None
    complete: bool
    blocked: tuple[str, ...]


@dataclass(frozen=True)
class Readiness:
    vggt_ready: bool
    mv_ready: bool
    ready_scenes: frozenset[str]
    missing: tuple[str, ...]


@dataclass(frozen=True)
class Validation:
    ok: bool
    reason: str = ""
    metrics: Mapping[str, Any] | None = None
    metrics_sha256: str | None = None
    manifest_sha256: str | None = None
    selection_sha256: str | None = None


@dataclass(frozen=True)
class JobResult:
    status: str
    views: int
    reason: str = ""
    failure_dir: str | None = None


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def parse_deadline(value: str) -> float:
    """Parse an epoch or ISO-8601 deadline; naive ISO values are UTC."""
    text = str(value).strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def work_paths(workdir: Path) -> dict[str, Path]:
    rescene = workdir / "rescene"
    return {
        "rescene": rescene,
        "training_python": rescene / ".venv" / "bin" / "python",
        "experiment": rescene / "scripts" / "mvdust3r_experiment.py",
        "infer": rescene / "scripts" / "mvdust3r_infer.py",
        "exporter": rescene / "scripts" / "export_experimental_geometry.py",
        "torch_home": rescene / ".cache" / "torch",
        "mv_python": workdir / "env" / "bin" / "python",
        "mv_repo": workdir / "upstream",
        "weights": workdir / "models" / "MVDp_s2.pth",
        "system_libs": workdir / "system-libs" / "usr" / "lib" / "x86_64-linux-gnu",
        "runs": workdir / "runs",
        "queue": workdir / "queue",
        "lock": workdir / ".gpu.lock",
    }


MV_IDENTITY_SCRIPTS = ("infer", "exporter", "experiment")


def current_mv_identity(workdir: Path) -> dict[str, str | None]:
    """Return the current geometry/training algorithm identity."""
    paths = work_paths(workdir)
    return {name: sha256_file(paths[name]) if paths[name].is_file() else None for name in MV_IDENTITY_SCRIPTS}


def scene_input_dir(workdir: Path, scene: str) -> Path:
    return workdir / SCENES[scene].input_rel


def image_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        (path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES),
        key=lambda path: path.relative_to(root).as_posix(),
    )


def check_readiness(workdir: Path) -> Readiness:
    paths = work_paths(workdir)
    missing: list[str] = []
    if not (workdir / "rescene-bootstrap-ready").is_file():
        missing.append("rescene-bootstrap-ready")
    if not paths["training_python"].is_file():
        missing.append(str(paths["training_python"]))
    if not paths["experiment"].is_file():
        missing.append(str(paths["experiment"]))
    vggt_ready = not missing
    if not (workdir / "vggt-checkpoint-ready").is_file():
        missing.append("vggt-checkpoint-ready")
        vggt_ready = False

    mv_missing: list[str] = []
    if not (workdir / "mv-env-ready").is_file():
        mv_missing.append("mv-env-ready")
    if not paths["mv_python"].is_file():
        mv_missing.append(str(paths["mv_python"]))
    if not paths["mv_repo"].is_dir():
        mv_missing.append(str(paths["mv_repo"]))
    if not paths["infer"].is_file():
        mv_missing.append(str(paths["infer"]))
    if not paths["weights"].is_file():
        mv_missing.append(str(paths["weights"]))
    mv_ready = vggt_ready and not mv_missing
    missing.extend(mv_missing)

    ready_scenes: set[str] = set()
    for name, scene in SCENES.items():
        root = scene_input_dir(workdir, name)
        count = len(image_files(root))
        if count >= scene.expected_images:
            ready_scenes.add(name)
        else:
            missing.append(f"{name} images ({count}/{scene.expected_images}): {root}")
    return Readiness(vggt_ready, mv_ready, frozenset(ready_scenes), tuple(missing))


def objective_views(state: Mapping[str, Any], objective_id: str) -> int:
    entry = (state.get("objectives") or {}).get(objective_id) or {}
    views = entry.get("views", PREFERRED_VIEWS)
    if views not in (PREFERRED_VIEWS, FALLBACK_VIEWS):
        raise ValueError(f"invalid views for {objective_id}: {views}")
    return int(views)


def leg_record(state: Mapping[str, Any], objective_id: str, views: int, leg: str) -> Mapping[str, Any]:
    entry = (state.get("objectives") or {}).get(objective_id) or {}
    variant = (entry.get("variants") or {}).get(str(views)) or {}
    record = variant.get(leg) or {}
    return record if isinstance(record, dict) else {}


def leg_status(state: Mapping[str, Any], objective_id: str, views: int, leg: str) -> str:
    return str(leg_record(state, objective_id, views, leg).get("status", "pending"))


def leg_store(state: dict[str, Any], objective_id: str, views: int, leg: str) -> dict[str, Any]:
    objectives = state.setdefault("objectives", {})
    entry = objectives.setdefault(objective_id, {})
    entry.setdefault("views", PREFERRED_VIEWS)
    variants = entry.setdefault("variants", {})
    variant = variants.setdefault(str(views), {})
    record = variant.setdefault(leg, {})
    record.setdefault("status", "pending")
    return record


def set_leg(
    state: dict[str, Any], objective_id: str, views: int, leg: str, status: str, **fields: Any
) -> dict[str, Any]:
    record = leg_store(state, objective_id, views, leg)
    record["status"] = status
    record["updated_at"] = iso_now()
    for key, value in fields.items():
        record[key] = value
    return record


def objective_complete(state: Mapping[str, Any], objective: Objective) -> bool:
    views = objective_views(state, objective.objective_id)
    return (
        leg_status(state, objective.objective_id, views, "vggt") == "complete"
        and leg_status(state, objective.objective_id, views, "mv") == "complete"
    )


def effective_views(objective: Objective, state: Mapping[str, Any], budget: Budget) -> int:
    if objective_views(state, objective.objective_id) == FALLBACK_VIEWS:
        return FALLBACK_VIEWS
    if budget.zone == "smoke8" and objective.smoke:
        return FALLBACK_VIEWS
    return PREFERRED_VIEWS


def views_blocked_reason(objective: Objective, views: int, budget: Budget) -> str | None:
    if budget.zone == "stop":
        return "remaining budget is below 4 h"
    if views == PREFERRED_VIEWS and budget.zone == "smoke8":
        return "12 views require at least 6 h remaining"
    if budget.zone == "smoke8" and not objective.smoke:
        return "only 8-view smoke runs are allowed with 4-6 h remaining"
    return None


def select_action(
    objectives: Sequence[Objective],
    state: Mapping[str, Any],
    readiness: Readiness,
    budget: Budget,
) -> Selection:
    """Return the highest-priority runnable leg, or the reason nothing can run."""
    if budget.zone == "stop":
        return Selection(None, False, ("remaining budget is below 4 h",))
    blocked: list[str] = []
    complete = True
    for objective in sorted(objectives, key=lambda item: item.order):
        if objective_complete(state, objective):
            continue
        complete = False
        if objective.depends_on:
            dependency = OBJECTIVE_BY_ID.get(objective.depends_on)
            if dependency is None or not objective_complete(state, dependency):
                blocked.append(f"{objective.objective_id}: dependency {objective.depends_on} incomplete")
                continue
        if objective.scene not in readiness.ready_scenes:
            blocked.append(f"{objective.objective_id}: scene input not ready")
            continue
        views = effective_views(objective, state, budget)
        reason = views_blocked_reason(objective, views, budget)
        if reason is not None:
            blocked.append(f"{objective.objective_id}: {reason}")
            continue
        vggt = leg_status(state, objective.objective_id, views, "vggt")
        if vggt != "complete":
            if vggt in TERMINAL_LEG_FAILURES:
                blocked.append(f"{objective.objective_id}: vggt status {vggt}")
                continue
            if objective.external_vggt:
                blocked.append(f"{objective.objective_id}: external VGGT run not available")
                continue
            if not readiness.vggt_ready:
                blocked.append(f"{objective.objective_id}: VGGT environment not ready")
                continue
            return Selection(Action(objective, "vggt", views), False, tuple(blocked))
        mv = leg_status(state, objective.objective_id, views, "mv")
        if mv == "complete":
            continue
        if mv in TERMINAL_LEG_FAILURES:
            blocked.append(f"{objective.objective_id}: mv status {mv}")
            continue
        if not readiness.mv_ready:
            blocked.append(f"{objective.objective_id}: MV environment not ready")
            continue
        return Selection(Action(objective, "mv", views), False, tuple(blocked))
    return Selection(None, complete, tuple(blocked))


def new_state() -> dict[str, Any]:
    now = iso_now()
    return {
        "version": 1,
        "created_at": now,
        "updated_at": now,
        "deadline_epoch": None,
        "objectives": {},
        "inputs": {},
        "resources": {},
    }


def bind_deadline(state: dict[str, Any], deadline_epoch: float) -> None:
    previous = state.get("deadline_epoch")
    if previous is not None and abs(float(previous) - deadline_epoch) > 1.0:
        raise QueueError(f"refusing to reset the campaign deadline: state has {previous}, requested {deadline_epoch}")
    state["deadline_epoch"] = deadline_epoch


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return new_state()
    value = read_json(path)
    if not isinstance(value, dict):
        raise QueueError(f"invalid queue state: {path}")
    return value


def save_state(path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = iso_now()
    atomic_json(path, state)


def append_attempt(state: dict[str, Any], objective_id: str, views: int, leg: str, attempt: dict[str, Any]) -> None:
    record = leg_store(state, objective_id, views, leg)
    attempts = record.setdefault("attempts", [])
    if not isinstance(attempts, list):
        raise QueueError(f"attempt history for {objective_id}/{views}/{leg} is not a list")
    attempts.append(attempt)


def apply_oom_fallback(state: dict[str, Any], objective_id: str, failed_views: int, detail: str) -> str:
    """Switch an objective from 12 to 8 views; an 8-view OOM is terminal."""
    if failed_views == FALLBACK_VIEWS:
        return "stop"
    if failed_views != PREFERRED_VIEWS:
        raise ValueError(f"cannot fall back from {failed_views} views")
    return _switch_to_fallback_views(state, objective_id, "cuda_oom", detail)


def apply_coverage_fallback(state: dict[str, Any], objective_id: str, detail: str) -> str:
    """Switch a 12-view objective to the paired 8-view rerun after invalid validation."""
    if objective_views(state, objective_id) == FALLBACK_VIEWS:
        return "already_8"
    return _switch_to_fallback_views(state, objective_id, "invalid_12_view_validation", detail)


def _switch_to_fallback_views(state: dict[str, Any], objective_id: str, reason: str, detail: str) -> str:
    entry = state.setdefault("objectives", {}).setdefault(objective_id, {})
    entry["views"] = FALLBACK_VIEWS
    entry["fallback"] = {
        "from_views": PREFERRED_VIEWS,
        "to_views": FALLBACK_VIEWS,
        "reason": reason,
        "detail": detail,
        "at": iso_now(),
    }
    variant = entry.setdefault("variants", {}).setdefault(str(FALLBACK_VIEWS), {})
    for leg in ("vggt", "mv"):
        variant.setdefault(leg, {"status": "pending"})
    return "retry_8"


def propagate_scene_12_block(state: dict[str, Any], scene: str, detail: str, tag: str = "") -> list[str]:
    """Block 12-view planning for a scene whose default 12-view validation is invalid."""
    notes: list[str] = []
    for objective in OBJECTIVES:
        if objective.tag != tag or objective.external_vggt:
            continue
        if objective.scene != scene or objective_views(state, objective.objective_id) != PREFERRED_VIEWS:
            continue
        if leg_status(state, objective.objective_id, PREFERRED_VIEWS, "vggt") == "complete":
            continue
        _switch_to_fallback_views(state, objective.objective_id, "scene_12_view_invalid", detail)
        notes.append(objective.objective_id)
    return notes


def propagate_scene_8_block(
    state: dict[str, Any],
    scene: str,
    detail: str,
    exclude_id: str | None = None,
    tag: str = "",
) -> list[str]:
    """Block other 8-view objectives in a scene after an invalid 8-view smoke."""
    notes: list[str] = []
    for objective in OBJECTIVES:
        if objective.tag != tag or objective.external_vggt:
            continue
        if objective.scene != scene or objective.objective_id == exclude_id:
            continue
        if objective_views(state, objective.objective_id) != FALLBACK_VIEWS:
            continue
        changed = False
        for leg in ("vggt", "mv"):
            if leg_status(state, objective.objective_id, FALLBACK_VIEWS, leg) == "complete":
                continue
            set_leg(
                state,
                objective.objective_id,
                FALLBACK_VIEWS,
                leg,
                "blocked_8",
                error=f"scene 8-view validation invalid: {detail}",
                blocked_at=iso_now(),
            )
            changed = True
        if changed:
            notes.append(objective.objective_id)
    return notes


def normalize_orphan_mv_legs(state: dict[str, Any]) -> list[str]:
    """Block MV when its paired VGGT has no usable geometry baseline."""
    notes: list[str] = []
    for objective in OBJECTIVES:
        entry = (state.get("objectives") or {}).get(objective.objective_id) or {}
        variants = entry.get("variants") or {}
        if not isinstance(variants, dict):
            continue
        for views_text, variant in variants.items():
            if not isinstance(variant, dict):
                continue
            try:
                views = int(views_text)
            except (TypeError, ValueError):
                continue
            vggt = variant.get("vggt") or {}
            mv = variant.get("mv") or {}
            if not isinstance(vggt, dict) or not isinstance(mv, dict):
                continue
            vggt_status = vggt.get("status")
            mv_status = mv.get("status")
            if vggt_status not in TERMINAL_LEG_FAILURES:
                continue
            if mv_status in {"complete", "blocked_12", "blocked_8"}:
                continue
            status = "blocked_8" if views == FALLBACK_VIEWS else "blocked_12"
            reason = f"paired VGGT status {vggt_status}; no valid geometry baseline"
            record = variant.setdefault("mv", {})
            record["status"] = status
            record["reason"] = reason
            record["error"] = reason
            record["paired_vggt_status"] = vggt_status
            record["normalized_at"] = iso_now()
            notes.append(f"{objective.objective_id}/{views}/mv: {mv_status or 'missing'} -> {status}")
    return notes


def recover_state(state: dict[str, Any], algorithm: Mapping[str, str | None] | None = None) -> list[str]:
    """Make crashes retriable; allow one new MV attempt only when its code changed."""
    notes: list[str] = []
    for objective in OBJECTIVES:
        entry = (state.get("objectives") or {}).get(objective.objective_id) or {}
        views = int(entry.get("views", PREFERRED_VIEWS))
        variant = (entry.get("variants") or {}).get(str(views)) or {}
        for leg, record in variant.items():
            status = record.get("status")
            attempts = record.get("attempts")
            last_attempt = (
                attempts[-1] if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict) else {}
            )
            previous_algorithm = last_attempt.get("algorithm") or record.get("algorithm")
            validation_invalid = bool(last_attempt.get("validation_invalid")) or (
                "MV run is incomplete" in str(last_attempt.get("error", ""))
            )
            if status in {"running", "failed"}:
                if leg == "mv" and algorithm is not None and previous_algorithm == algorithm and validation_invalid:
                    continue
                if leg == "mv" and algorithm is not None and previous_algorithm != algorithm:
                    record["algorithm"] = dict(algorithm)
                    record["recovered_algorithm_from"] = previous_algorithm
                record["status"] = "pending"
                record["recovered_from"] = status
                record["recovered_at"] = iso_now()
                notes.append(f"{objective.objective_id}/{views}/{leg}: {status} -> pending")
            if status == "blocked_12" and leg == "mv" and algorithm is not None and previous_algorithm != algorithm:
                record["status"] = "pending"
                record["algorithm"] = dict(algorithm)
                record["recovered_from"] = "blocked_12"
                record["recovered_at"] = iso_now()
                notes.append(f"{objective.objective_id}/{views}/mv: blocked_12 -> pending (new algorithm identity)")
        failed_oom = [leg for leg in ("vggt", "mv") if (variant.get(leg) or {}).get("status") == "failed_oom"]
        if views == PREFERRED_VIEWS and failed_oom and not objective.external_vggt:
            apply_oom_fallback(state, objective.objective_id, PREFERRED_VIEWS, "recovered from state")
            notes.append(f"{objective.objective_id}: recovered 12-view OOM -> 8 views")
        blocked = [leg for leg in ("vggt", "mv") if (variant.get(leg) or {}).get("status") == "blocked_12"]
        if views == PREFERRED_VIEWS and blocked and not objective.external_vggt:
            apply_coverage_fallback(
                state, objective.objective_id, PREFERRED_VIEWS, "recovered blocked 12-view validation"
            )
            propagate_scene_12_block(state, objective.scene, "recovered blocked 12-view validation")
            notes.append(f"{objective.objective_id}: recovered 12-view block -> 8 views")
    notes.extend(normalize_orphan_mv_legs(state))
    return notes


def run_base_name(objective: Objective, backend: str, views: int) -> str:
    parts = [objective.scene, backend]
    if objective.tag:
        parts.append(objective.tag)
    parts.extend((str(views), str(objective.steps)))
    return "-".join(parts)


def existing_run_dirs(runs_root: Path, base_name: str) -> list[Path]:
    candidates: list[Path] = []
    first = runs_root / base_name
    if first.is_dir():
        candidates.append(first)
    for index in range(2, 101):
        candidate = runs_root / f"{base_name}-a{index}"
        if candidate.is_dir():
            candidates.append(candidate)
    return candidates


def next_run_dir(runs_root: Path, base_name: str) -> Path:
    first = runs_root / base_name
    if not first.exists():
        return first
    for index in range(2, 101):
        candidate = runs_root / f"{base_name}-a{index}"
        if not candidate.exists():
            return candidate
    raise QueueError(f"no free attempt directory for {base_name}")


def validate_completed_run(run_dir: Path, steps: int, views: int) -> Validation:
    """Validate metrics, coverage and the frozen train/validation selection."""
    if not run_dir.is_dir():
        return Validation(False, "run directory is missing")
    metrics_path = run_dir / "metrics.json"
    selection_path = run_dir / "photometric_selection.json"
    manifest_path = run_dir / "input_manifest.json"
    try:
        metrics = read_json(metrics_path)
        selection = read_json(selection_path)
        manifest = read_json(manifest_path)
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError) as error:
        return Validation(False, f"cannot read run metadata: {error}")
    if not isinstance(metrics, dict) or not isinstance(selection, dict) or not isinstance(manifest, dict):
        return Validation(False, "run metadata is not a JSON object")
    step = metrics.get("photometric_step")
    if isinstance(step, bool) or step != steps - 1:
        return Validation(False, f"photometric_step {step!r} != {steps - 1}")
    if metrics.get("photometric_split") != "val":
        return Validation(False, "photometric_split is not val")
    if metrics.get("degraded") is not None:
        return Validation(False, "run is degraded")
    coverage = metrics.get("validation_registration_rate")
    if (
        isinstance(coverage, bool)
        or not isinstance(coverage, (int, float))
        or not math.isfinite(coverage)
        or coverage != 1.0
    ):
        return Validation(False, f"validation coverage {coverage!r} != 1.0")
    for key in ("psnr", "ssim", "lpips"):
        value = metrics.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return Validation(False, f"metric {key} is missing or non-finite")
    mapping = selection.get("image_to_source_id")
    if not isinstance(mapping, dict) or len(mapping) != views:
        return Validation(
            False, f"selection has {len(mapping) if isinstance(mapping, dict) else 'invalid'} images, expected {views}"
        )
    train = selection.get("train_source_ids")
    validation = selection.get("validation_source_ids")
    if not isinstance(train, list) or not isinstance(validation, list) or not train or not validation:
        return Validation(False, "train/validation split is missing or empty")
    if set(train) & set(validation):
        return Validation(False, "train and validation splits overlap")
    counts = manifest.get("counts")
    selected = counts.get("selected") if isinstance(counts, dict) else None
    if isinstance(selected, bool) or selected != views:
        return Validation(False, f"manifest selected {selected!r} != {views}")
    return Validation(
        True,
        metrics=metrics,
        metrics_sha256=sha256_file(metrics_path),
        manifest_sha256=sha256_file(manifest_path),
        selection_sha256=sha256_file(selection_path),
    )


def manifest_identity(manifest: Mapping[str, Any]) -> str:
    """Hash selected-frame provenance while ignoring relocated absolute paths."""
    frames = manifest.get("frames")
    selected = []
    if isinstance(frames, list):
        for frame in frames:
            if not isinstance(frame, dict) or not frame.get("selected"):
                continue
            selected.append(
                {
                    "file": Path(str(frame.get("file", ""))).name,
                    "source_id": frame.get("source_id"),
                    "source_sha256": frame.get("source_sha256"),
                    "validation": bool(frame.get("validation")),
                }
            )
    payload = {"counts": manifest.get("counts"), "selected": selected}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_mv_run(run_dir: Path, vggt_run: Path, steps: int, views: int) -> Validation:
    base = validate_completed_run(run_dir, steps, views)
    if not base.ok:
        return base
    try:
        selection_sha = sha256_file(run_dir / "photometric_selection.json")
        vggt_selection_sha = sha256_file(vggt_run / "photometric_selection.json")
        mv_manifest = read_json(run_dir / "input_manifest.json")
        vggt_manifest = read_json(vggt_run / "input_manifest.json")
    except (OSError, ValueError) as error:
        return Validation(False, f"cannot hash paired metadata: {error}")
    if selection_sha != vggt_selection_sha:
        return Validation(False, "MV run does not share the VGGT photometric split")
    if not isinstance(mv_manifest, dict) or not isinstance(vggt_manifest, dict):
        return Validation(False, "paired input manifest is not a JSON object")
    if manifest_identity(mv_manifest) != manifest_identity(vggt_manifest):
        return Validation(False, "MV run does not share the VGGT selected frames")
    metrics = base.metrics or {}
    weights = metrics.get("inference_weights_sha256")
    if weights != MV_WEIGHTS_SHA256:
        return Validation(False, f"MV weights sha256 {weights!r} != {MV_WEIGHTS_SHA256}")
    return base


def validate_report(run_dir: Path, steps: int, views: int) -> tuple[bool, str]:
    path = run_dir / "comparison.json"
    try:
        payload = read_json(path)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return False, f"comparison.json is missing or invalid: {error}"
    if not isinstance(payload, dict) or payload.get("steps") != steps or payload.get("views") != views:
        return False, "comparison.json views/steps do not match the job"
    rows = payload.get("rows")
    if not isinstance(rows, list) or len(rows) != 2:
        return False, "comparison.json must contain two rows"
    legs = {row.get("leg") for row in rows if isinstance(row, dict)}
    if legs != {"vggt", "mv"}:
        return False, f"comparison.json legs are {legs!r}"
    return True, ""


def discover_completed_run(
    runs_root: Path,
    base_name: str,
    validator: Any,
) -> tuple[Path, Validation] | None:
    for candidate in existing_run_dirs(runs_root, base_name):
        result = validator(candidate)
        if result.ok:
            return candidate, result
    return None


def adopt_completed_runs(workdir: Path, state: dict[str, Any]) -> list[str]:
    """Adopt pre-existing, fully validated trials so a manual first run is not repeated."""
    runs_root = work_paths(workdir)["runs"]
    adopted: list[str] = []
    for objective in OBJECTIVES:
        for views in (PREFERRED_VIEWS, FALLBACK_VIEWS):
            if leg_status(state, objective.objective_id, views, "vggt") != "complete":
                found = discover_completed_run(
                    runs_root,
                    run_base_name(objective, "vggt", views),
                    lambda path, obj=objective, count=views: validate_completed_run(
                        path,
                        obj.steps,
                        count,
                    ),
                )
                if found is not None:
                    path, result = found
                    set_leg(
                        state,
                        objective.objective_id,
                        views,
                        "vggt",
                        "complete",
                        run_dir=str(path),
                        adopted=True,
                        completed_at=iso_now(),
                        metrics=metrics_summary(result.metrics or {}),
                        metrics_sha256=result.metrics_sha256,
                        manifest_sha256=result.manifest_sha256,
                        selection_sha256=result.selection_sha256,
                    )
                    adopted.append(str(path))
            vggt = leg_record(state, objective.objective_id, views, "vggt")
            if vggt.get("status") != "complete" or leg_status(state, objective.objective_id, views, "mv") == "complete":
                continue
            vggt_run = Path(str(vggt["run_dir"]))
            found = discover_completed_run(
                runs_root,
                run_base_name(objective, "mv", views),
                lambda path, obj=objective, count=views, pair=vggt_run: validate_mv_run(path, pair, obj.steps, count),
            )
            if found is not None:
                path, result = found
                set_leg(
                    state,
                    objective.objective_id,
                    views,
                    "mv",
                    "complete",
                    run_dir=str(path),
                    adopted=True,
                    completed_at=iso_now(),
                    metrics=metrics_summary(result.metrics or {}),
                    metrics_sha256=result.metrics_sha256,
                    manifest_sha256=result.manifest_sha256,
                    selection_sha256=result.selection_sha256,
                )
                adopted.append(str(path))
    return adopted


def metrics_summary(metrics: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "photometric_step",
        "psnr",
        "ssim",
        "lpips",
        "peak_vram_mb",
        "registration_rate",
        "total_seconds",
        "gaussian_count",
        "inference_weights_sha256",
        "degraded",
    )
    return {key: metrics.get(key) for key in keys if key in metrics}


def invalid_completed_metrics(run_dir: Path, steps: int, views: int) -> dict[str, Any] | None:
    """Return metrics only for a completed run that degraded or missed full coverage."""
    if not run_dir.is_dir():
        return None
    try:
        metrics = read_json(run_dir / "metrics.json")
    except (OSError, ValueError):
        return None
    if not isinstance(metrics, dict):
        return None
    step = metrics.get("photometric_step")
    if isinstance(step, bool) or step != steps - 1:
        return None
    degraded = metrics.get("degraded") is not None
    coverage = metrics.get("validation_registration_rate")
    coverage_bad = (
        isinstance(coverage, bool)
        or not isinstance(coverage, (int, float))
        or not math.isfinite(coverage)
        or coverage != 1.0
    )
    if not degraded and not coverage_bad:
        return None
    selection_path = run_dir / "photometric_selection.json"
    if selection_path.is_file():
        try:
            selection = read_json(selection_path)
        except (OSError, ValueError):
            return None
        mapping = selection.get("image_to_source_id") if isinstance(selection, dict) else None
        if not isinstance(mapping, dict) or len(mapping) != views:
            return None
    return metrics


def mv_provenance_identity(run_dir: Path) -> dict[str, str | None] | None:
    try:
        payload = read_json(run_dir / "mv-provenance.json")
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return {name: payload.get(f"{name}_sha256") for name in MV_IDENTITY_SCRIPTS}


def _scan_invalid_runs(
    runs_root: Path,
    queue_root: Path,
    state: dict[str, Any],
    algorithm: Mapping[str, str | None] | None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for objective in OBJECTIVES:
        views = objective_views(state, objective.objective_id)
        if views not in (PREFERRED_VIEWS, FALLBACK_VIEWS):
            continue
        for leg in ("vggt", "mv"):
            status = leg_status(state, objective.objective_id, views, leg)
            if status == "complete" or status in TERMINAL_LEG_FAILURES:
                continue
            for path in existing_run_dirs(runs_root, run_base_name(objective, leg, views)):
                if leg == "mv" and (algorithm is None or mv_provenance_identity(path) != algorithm):
                    continue
                metrics = invalid_completed_metrics(path, objective.steps, views)
                if metrics is None:
                    continue
                blocked_status = "blocked_12" if views == PREFERRED_VIEWS else "blocked_8"
                coverage = metrics.get("validation_registration_rate")
                detail = f"degraded={metrics.get('degraded')!r} validation_registration_rate={coverage!r}"
                set_leg(
                    state,
                    objective.objective_id,
                    views,
                    leg,
                    blocked_status,
                    run_dir=str(path),
                    error=detail,
                    blocked_at=iso_now(),
                    metrics=metrics_summary(metrics),
                    **({"algorithm": dict(algorithm)} if leg == "mv" and algorithm else {}),
                )
                record = {
                    "run_dir": str(path),
                    "objective_id": objective.objective_id,
                    "scene": objective.scene,
                    "leg": leg,
                    "views": views,
                    "steps": objective.steps,
                    "degraded": metrics.get("degraded"),
                    "validation_registration_rate": coverage,
                    "recorded_at": iso_now(),
                    **({"algorithm": dict(algorithm)} if leg == "mv" and algorithm else {}),
                }
                atomic_json(queue_root / "blocked" / f"{path.name}.json", record)
                records.append(record)
                break
    return records


def detect_blocked_runs(
    workdir: Path,
    state: dict[str, Any],
    algorithm: Mapping[str, str | None] | None = None,
) -> list[str]:
    """Mark current-algorithm runs blocked; old geometry is preserved for a new identity."""
    if algorithm is None:
        algorithm = current_mv_identity(workdir)
    runs_root = work_paths(workdir)["runs"]
    queue_root = work_paths(workdir)["queue"]
    found: list[str] = []
    # Two passes: a blocked 12-view objective becomes an 8-view objective, and an
    # already existing 8-view result must be rejected before selection can rerun it.
    for _ in range(2):
        records = _scan_invalid_runs(runs_root, queue_root, state, algorithm)
        if not records:
            break
        for record in records:
            objective = OBJECTIVE_BY_ID[str(record["objective_id"])]
            if objective.external_vggt:
                continue
            detail = (
                f"{record['run_dir']}: degraded={record['degraded']!r} "
                f"validation_registration_rate={record.get('validation_registration_rate')!r}"
            )
            if record["views"] == PREFERRED_VIEWS:
                apply_coverage_fallback(state, str(record["objective_id"]), detail)
                propagate_scene_12_block(state, str(record["scene"]), detail, tag=objective.tag)
            else:
                propagate_scene_8_block(
                    state,
                    str(record["scene"]),
                    detail,
                    exclude_id=str(record["objective_id"]),
                    tag=objective.tag,
                )
        found.extend(str(record["run_dir"]) for record in records)
    return found


def terminal_blocked_8(state: Mapping[str, Any]) -> list[str]:
    terminal: list[str] = []
    for objective in OBJECTIVES:
        if objective_views(state, objective.objective_id) != FALLBACK_VIEWS:
            continue
        for leg in ("vggt", "mv"):
            if leg_status(state, objective.objective_id, FALLBACK_VIEWS, leg) == "blocked_8":
                terminal.append(f"{objective.objective_id}/{leg}/v{FALLBACK_VIEWS}")
    return terminal


def snapshot_scene_inputs(root: Path) -> dict[str, Any]:
    files = image_files(root)
    rows = []
    for path in files:
        relative = path.relative_to(root).as_posix()
        rows.append({"file": relative, "bytes": path.stat().st_size, "sha256": sha256_file(path)})
    digest = hashlib.sha256()
    for row in rows:
        digest.update(f"{row['sha256']}  {row['file']}\n".encode())
    return {"root": str(root), "count": len(rows), "aggregate_sha256": digest.hexdigest(), "files": rows}


def refresh_input_snapshots(workdir: Path, state: dict[str, Any], queue_root: Path) -> None:
    inputs = state.setdefault("inputs", {})
    for name, scene in SCENES.items():
        root = scene_input_dir(workdir, name)
        if len(image_files(root)) < scene.expected_images:
            inputs[name] = {"status": "missing", "root": str(root), "updated_at": iso_now()}
            continue
        snapshot = snapshot_scene_inputs(root)
        previous = inputs.get(name) or {}
        old = previous.get("aggregate_sha256")
        if old and old != snapshot["aggregate_sha256"]:
            raise QueueError(f"frozen input changed for {name}: {old} -> {snapshot['aggregate_sha256']}")
        path = queue_root / "inputs" / f"{name}.json"
        atomic_json(path, snapshot)
        inputs[name] = {
            "status": "ready",
            "root": str(root),
            "count": snapshot["count"],
            "aggregate_sha256": snapshot["aggregate_sha256"],
            "snapshot": str(path),
            "updated_at": iso_now(),
        }


def file_stamp(path: Path, hash_limit: int = 16 << 20) -> dict[str, Any]:
    if not path.is_file():
        return {"path": str(path), "exists": False}
    stat = path.stat()
    stamp: dict[str, Any] = {
        "path": str(path),
        "exists": True,
        "bytes": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }
    if stat.st_size <= hash_limit:
        stamp["sha256"] = sha256_file(path)
    return stamp


def git_head(repo: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = result.stdout.strip()
    return commit or None


def gpu_snapshot() -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,name,memory.total,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {"error": f"{type(error).__name__}: {error}"}
    return {"gpus": [line.strip() for line in result.stdout.splitlines() if line.strip()]}


def snapshot_resources(workdir: Path) -> dict[str, Any]:
    paths = work_paths(workdir)
    result: dict[str, Any] = {
        "captured_at": iso_now(),
        "markers": {
            name: file_stamp(workdir / name)
            for name in ("rescene-bootstrap-ready", "vggt-checkpoint-ready", "mv-env-ready")
        },
        "training_python": file_stamp(paths["training_python"]),
        "mv_python": file_stamp(paths["mv_python"]),
        "scripts": {name: file_stamp(paths[name]) for name in ("experiment", "infer", "exporter")},
        "queue_script": file_stamp(Path(__file__).resolve()),
        "rescene_files": {
            name: file_stamp(paths["rescene"] / name)
            for name in ("pyproject.toml", "uv.lock", "environment-lock.json", "VERSION")
        },
        "mv_repo": str(paths["mv_repo"]),
        "mv_repo_commit": git_head(paths["mv_repo"]) if paths["mv_repo"].is_dir() else None,
        "weights": file_stamp(paths["weights"]),
        "venvs": {
            "training": file_stamp(paths["rescene"] / ".venv" / "pyvenv.cfg"),
            "mv": file_stamp(workdir / "env" / "pyvenv.cfg"),
        },
        "system_libs": {
            "path": str(paths["system_libs"]),
            "libSM.so.6": file_stamp(paths["system_libs"] / "libSM.so.6"),
        },
        "gpu": gpu_snapshot(),
    }
    return result


def training_env(workdir: Path) -> dict[str, str]:
    paths = work_paths(workdir)
    env = os.environ.copy()
    env["RESCENE_ROOT"] = str(paths["rescene"])
    env["PYTHONPATH"] = str(paths["rescene"] / "src")
    env["TORCH_HOME"] = str(paths["torch_home"])
    parts = [
        str(paths["system_libs"]),
        str(paths["rescene"] / ".venv" / "lib" / "python3.11" / "site-packages" / "nvidia" / "cuda_runtime" / "lib"),
    ]
    original = env.get("LD_LIBRARY_PATH", "")
    if original:
        parts.append(original)
    env["LD_LIBRARY_PATH"] = ":".join(part for part in parts if part)
    return env


def mv_env(workdir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.setdefault("CUDA_VISIBLE_DEVICES", "0")
    original = env.get("LD_LIBRARY_PATH", "")
    system_libs = str(work_paths(workdir)["system_libs"])
    env["LD_LIBRARY_PATH"] = system_libs + (f":{original}" if original else "")
    return env


def tracked_environment(env: Mapping[str, str]) -> dict[str, str | None]:
    return {key: env.get(key) for key in TRACKED_ENV}


class CudaOom(QueueError):
    """A real CUDA OOM observed in a child log."""


def detect_oom(log_path: Path) -> bool:
    """Scan a child log in chunks; generic host OOM must not trigger fallback."""
    if not log_path.is_file():
        return False
    tail = b""
    with log_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            data = (tail + chunk).lower()
            if any(marker in data for marker in OOM_MARKERS):
                return True
            tail = data[-256:]
    return False


def tail_text(path: Path, limit: int = 20000) -> str:
    if not path.is_file():
        return ""
    size = path.stat().st_size
    with path.open("rb") as stream:
        if size > limit:
            stream.seek(size - limit)
        return stream.read().decode("utf-8", errors="replace")


def gpu_compute_pids() -> list[int]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise EnvironmentBlocked(f"cannot query GPU compute processes: {error}") from error
    pids: set[int] = set()
    for line in result.stdout.splitlines():
        token = line.strip().split(",")[0].strip()
        if token.isdigit():
            pids.add(int(token))
    return sorted(pids)


def wait_for_gpu_free(
    deadline_epoch: float,
    timeout_seconds: float,
    poll_seconds: float,
) -> dict[str, Any]:
    """Wait for a device with no compute processes; never signals a foreign PID."""
    started = time.monotonic()
    seen: set[int] = set()
    while True:
        pids = gpu_compute_pids()
        if not pids:
            return {
                "waited_seconds": round(time.monotonic() - started, 3),
                "foreign_pids": sorted(seen),
            }
        seen.update(pids)
        if time.time() >= deadline_epoch:
            raise DeadlineReached(f"GPU busy with PIDs {pids} at the fixed deadline")
        if time.monotonic() - started >= timeout_seconds:
            raise GpuBusyError(f"GPU still busy with foreign compute PIDs {pids}")
        time.sleep(max(0.5, min(poll_seconds, timeout_seconds)))


def terminate_process_group(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except ProcessLookupError:
            return
    else:
        process.terminate()
    try:
        process.wait(timeout=30)
        return
    except subprocess.TimeoutExpired:
        pass
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except ProcessLookupError:
            return
    else:
        process.kill()


def execute_command(
    deadline_epoch: float,
    attempt_dir: Path,
    index: int,
    label: str,
    argv: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one child with a hard deadline, process-group cleanup and a durable record."""
    log_dir = attempt_dir / "logs"
    command_dir = attempt_dir / "commands"
    log_dir.mkdir(parents=True, exist_ok=True)
    command_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{index:02d}-{label}.log"
    record_path = command_dir / f"{index:02d}-{label}.json"
    if log_path.exists() or record_path.exists():
        raise QueueError(f"command log already exists: {log_path}")
    started = time.time()
    record: dict[str, Any] = {
        "label": label,
        "argv": [str(item) for item in argv],
        "cwd": str(cwd),
        "environment": tracked_environment(env),
        "started_at": iso_now(),
        "log": str(log_path),
        "record": str(record_path),
        "timed_out": False,
        "returncode": None,
    }
    if extra:
        record.update(extra)
    atomic_json(record_path, record)

    timed_out = False
    returncode = -1
    remaining = deadline_epoch - time.time()
    if remaining <= 0:
        timed_out = True
        returncode = -9
        log_path.write_text("deadline reached before launch\n", encoding="utf-8")
    else:
        with log_path.open("wb") as log:
            log.write((json.dumps({"argv": record["argv"], "cwd": str(cwd)}, sort_keys=True) + "\n").encode())
            log.flush()
            popen_kwargs: dict[str, Any] = {}
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True
            try:
                process = subprocess.Popen(
                    [str(item) for item in argv],
                    cwd=str(cwd),
                    env=dict(env),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    **popen_kwargs,
                )
            except OSError as error:
                log.write(f"spawn failed: {type(error).__name__}: {error}\n".encode())
                returncode = 127
            else:
                try:
                    returncode = process.wait(timeout=max(1.0, remaining))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    terminate_process_group(process)
                    returncode = process.returncode if process.returncode is not None else -9
                finally:
                    if process.poll() is None:
                        terminate_process_group(process)
            log.write(f"\nexit_code={returncode} timed_out={timed_out}\n".encode())
    ended = time.time()
    record.update(
        {
            "ended_at": iso_now(),
            "duration_seconds": round(ended - started, 3),
            "returncode": returncode,
            "timed_out": timed_out,
            "log_bytes": log_path.stat().st_size if log_path.is_file() else 0,
            "deadline_remaining_seconds": round(remaining, 3),
        }
    )
    atomic_json(record_path, record)
    return record


def acquire_lock(lock_path: Path, deadline_epoch: float, poll_seconds: float) -> Any:
    """Blocking-with-deadline flock. The queue and manual trials share D/.gpu.lock."""
    if os.name != "posix":
        raise QueueError("the queue requires POSIX flock")
    import fcntl

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.time() >= deadline_epoch:
                handle.close()
                raise DeadlineReached(f"timed out waiting for queue lock {lock_path}") from None
            time.sleep(max(0.5, min(poll_seconds, 30.0)))
            continue
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"pid": os.getpid(), "acquired_at": iso_now()}) + "\n")
        handle.flush()
        return handle


def release_lock(handle: Any) -> None:
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 101):
        candidate = path.with_name(f"{path.stem}-a{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise QueueError(f"no free path for {path}")


def unique_dir(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 101):
        candidate = path.with_name(f"{path.name}-a{index}")
        if not candidate.exists():
            return candidate
    raise QueueError(f"no free directory for {path}")


def log_event(queue_root: Path, message: str, **fields: Any) -> None:
    payload = {"at": iso_now(), "message": message, **fields}
    line = json.dumps(payload, sort_keys=True)
    print(line, flush=True)
    try:
        queue_root.mkdir(parents=True, exist_ok=True)
        with (queue_root / "queue.log").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except OSError:
        pass


@dataclass
class ExecutionContext:
    workdir: Path
    state: dict[str, Any]
    attempt_dir: Path
    attempt: dict[str, Any]
    deadline_epoch: float
    poll_seconds: float
    gpu_free_timeout: float

    def run(
        self,
        label: str,
        argv: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        *,
        gpu: bool = False,
    ) -> dict[str, Any]:
        index = len(self.attempt.setdefault("commands", [])) + 1
        extra: dict[str, Any] = {}
        if gpu:
            extra["gpu"] = wait_for_gpu_free(self.deadline_epoch, self.gpu_free_timeout, self.poll_seconds)
        record = execute_command(self.deadline_epoch, self.attempt_dir, index, label, argv, cwd, env, extra)
        self.attempt["commands"].append(record)
        atomic_json(self.attempt_dir / "attempt.json", self.attempt)
        return record


def start_attempt(
    workdir: Path,
    state: dict[str, Any],
    objective: Objective,
    views: int,
    leg: str,
    base_name: str,
) -> tuple[Path, dict[str, Any]]:
    queue_root = work_paths(workdir)["queue"]
    record = leg_store(state, objective.objective_id, views, leg)
    attempts = record.setdefault("attempts", [])
    number = len(attempts) + 1 if isinstance(attempts, list) else 1
    attempt_dir = unique_dir(queue_root / "attempts" / f"{base_name}-a{number}")
    (attempt_dir / "logs").mkdir(parents=True, exist_ok=True)
    (attempt_dir / "commands").mkdir(parents=True, exist_ok=True)
    attempt: dict[str, Any] = {
        "job_id": base_name,
        "objective_id": objective.objective_id,
        "scene": objective.scene,
        "candidate": objective.tag or "baseline",
        "backend": leg,
        "views": views,
        "steps": objective.steps,
        "attempt": number,
        "attempt_dir": str(attempt_dir),
        "started_at": iso_now(),
        "status": "running",
        "commands": [],
    }
    atomic_json(attempt_dir / "attempt.json", attempt)
    return attempt_dir, attempt


def finalize_attempt(attempt_dir: Path, attempt: dict[str, Any]) -> None:
    attempt["ended_at"] = attempt.get("ended_at") or iso_now()
    atomic_json(attempt_dir / "attempt.json", attempt)


def write_failure(
    workdir: Path,
    attempt_dir: Path,
    attempt: dict[str, Any],
    reason: str,
    oom: bool,
) -> str:
    queue_root = work_paths(workdir)["queue"]
    directory = unique_dir(queue_root / "failures" / attempt_dir.name)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = None
    commands = attempt.get("commands") or []
    if commands:
        log_path = Path(str(commands[-1].get("log", "")))
    payload = {
        **attempt,
        "reason": reason,
        "oom": oom,
        "log_tail": tail_text(log_path) if log_path else "",
        "recorded_at": iso_now(),
    }
    atomic_json(directory / "failure.json", payload)
    return str(directory)


def fail_job(
    workdir: Path,
    state: dict[str, Any],
    objective: Objective,
    views: int,
    leg: str,
    attempt_dir: Path,
    attempt: dict[str, Any],
    status: str,
    reason: str,
    *,
    oom: bool = False,
) -> JobResult:
    attempt["status"] = status
    attempt["error"] = reason
    attempt["oom"] = oom
    attempt["ended_at"] = iso_now()
    failure_dir = write_failure(workdir, attempt_dir, attempt, reason, oom)
    attempt["failure_dir"] = failure_dir
    finalize_attempt(attempt_dir, attempt)
    append_attempt(state, objective.objective_id, views, leg, attempt)
    set_leg(
        state,
        objective.objective_id,
        views,
        leg,
        status,
        run_dir=attempt.get("run_dir"),
        error=reason,
        failure_dir=failure_dir,
        last_attempt=attempt.get("attempt"),
    )
    return JobResult(status, views, reason, failure_dir)


def complete_job(
    state: dict[str, Any],
    objective: Objective,
    views: int,
    leg: str,
    attempt_dir: Path,
    attempt: dict[str, Any],
    validation: Validation,
    **extra: Any,
) -> JobResult:
    attempt["status"] = "success"
    attempt["ended_at"] = iso_now()
    finalize_attempt(attempt_dir, attempt)
    append_attempt(state, objective.objective_id, views, leg, attempt)
    set_leg(
        state,
        objective.objective_id,
        views,
        leg,
        "complete",
        run_dir=attempt.get("run_dir"),
        completed_at=iso_now(),
        metrics=metrics_summary(validation.metrics or {}),
        metrics_sha256=validation.metrics_sha256,
        manifest_sha256=validation.manifest_sha256,
        selection_sha256=validation.selection_sha256,
        last_attempt=attempt.get("attempt"),
        **extra,
    )
    return JobResult("success", views, "completed")


def verify_mv_environment(workdir: Path, state: dict[str, Any]) -> dict[str, Any]:
    paths = work_paths(workdir)
    weights = paths["weights"]
    if not weights.is_file():
        raise EnvironmentBlocked(f"MV weights are missing: {weights}")
    stat = weights.stat()
    resources = state.setdefault("resources", {})
    cached = resources.get("verified_weights") or {}
    if (
        cached.get("bytes") == stat.st_size
        and cached.get("mtime_ns") == stat.st_mtime_ns
        and cached.get("sha256") == MV_WEIGHTS_SHA256
    ):
        verified = cached
    else:
        log_event(paths["queue"], "hashing_mv_weights", path=str(weights), bytes=stat.st_size)
        digest = sha256_file(weights)
        verified = {
            "path": str(weights),
            "bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": digest,
            "verified_at": iso_now(),
        }
        if stat.st_size != MV_WEIGHTS_BYTES or digest != MV_WEIGHTS_SHA256:
            raise EnvironmentBlocked(
                f"MV weights mismatch: bytes={stat.st_size} sha256={digest}, expected {MV_WEIGHTS_BYTES}/{MV_WEIGHTS_SHA256}"
            )
        resources["verified_weights"] = verified
    repo = paths["mv_repo"]
    if not (repo / "croco").is_dir():
        raise EnvironmentBlocked(f"MV repo has no croco submodule: {repo}")
    commit = git_head(repo)
    if commit != MV_REPO_COMMIT:
        raise EnvironmentBlocked(f"MV repo commit {commit!r} != {MV_REPO_COMMIT}")
    resources["verified_repo"] = {"path": str(repo), "commit": commit, "verified_at": iso_now()}
    return {"weights": verified, "repo": {"path": str(repo), "commit": commit}}


def selection_names(vggt_run: Path, views: int) -> list[str]:
    selection = read_json(vggt_run / "photometric_selection.json")
    mapping = selection.get("image_to_source_id") if isinstance(selection, dict) else None
    if not isinstance(mapping, dict):
        raise QueueError(f"invalid photometric selection: {vggt_run}")
    names = list(mapping)[:views]
    if len(names) != views:
        raise QueueError(f"{vggt_run} has {len(names)} selected images, {views} requested")
    return names


def valid_image_list(path: Path, expected: Sequence[str]) -> bool:
    try:
        payload = read_json(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    images = payload.get("images") if isinstance(payload, dict) else None
    return images == list(expected)


def ensure_image_list(
    ctx: ExecutionContext,
    vggt_run: Path,
    views: int,
    expected: Sequence[str],
) -> Path:
    job_dir = work_paths(ctx.workdir)["queue"] / "jobs" / str(ctx.attempt["job_id"])
    job_dir.mkdir(parents=True, exist_ok=True)
    path = job_dir / f"image-list-v{views}.json"
    if path.exists():
        if valid_image_list(path, expected):
            ctx.attempt["image_list"] = str(path)
            return path
        path = unique_path(path)
    paths = work_paths(ctx.workdir)
    command = [
        str(paths["training_python"]),
        str(paths["experiment"]),
        "--vggt-run",
        str(vggt_run),
        "--views",
        str(views),
        "--image-list",
        str(path),
    ]
    record = ctx.run("image-list", command, paths["rescene"], training_env(ctx.workdir))
    if record["timed_out"]:
        raise DeadlineReached("deadline while writing the MV image list")
    if record["returncode"] != 0:
        raise QueueError(f"image-list command failed with {record['returncode']}")
    if not valid_image_list(path, expected):
        raise QueueError(f"image-list command wrote an unexpected selection: {path}")
    return path


def valid_npz(path: Path, views: int, expected: Sequence[str], weights_sha: str, repo_commit: str) -> bool:
    if not path.is_file():
        return False
    try:
        with path.open("rb") as stream:
            if stream.read(4) != b"PK\x03\x04":
                return False
        meta = read_json(path.with_suffix(".json"))
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return (
        isinstance(meta, dict)
        and meta.get("views") == views
        and meta.get("input_sources") == list(expected)
        and meta.get("weights_sha256") == weights_sha
        and meta.get("repo_commit") == repo_commit
    )


def ensure_npz(
    ctx: ExecutionContext,
    vggt_run: Path,
    views: int,
    image_list: Path,
    expected: Sequence[str],
    weights_sha: str,
    repo_commit: str,
    seed: int,
    infer_sha256: str,
) -> Path:
    job_dir = work_paths(ctx.workdir)["queue"] / "jobs" / str(ctx.attempt["job_id"])
    job_dir.mkdir(parents=True, exist_ok=True)
    path = job_dir / f"sparse-input-v{views}-seed{seed}-infer{infer_sha256}.npz"
    if path.exists():
        if valid_npz(path, views, expected, weights_sha, repo_commit):
            ctx.attempt["reused_npz"] = str(path)
            return path
        path = unique_path(path)
    paths = work_paths(ctx.workdir)
    command = [
        str(paths["mv_python"]),
        str(paths["infer"]),
        "--scene-dir",
        str(vggt_run),
        "--image-list",
        str(image_list),
        "--weights",
        str(paths["weights"]),
        "--repo",
        str(paths["mv_repo"]),
        "--output",
        str(path),
        "--views",
        str(views),
        "--seed",
        str(seed),
    ]
    record = ctx.run("mv-infer", command, paths["mv_repo"], mv_env(ctx.workdir), gpu=True)
    if record["timed_out"]:
        raise DeadlineReached("deadline during MV inference")
    if record["returncode"] != 0:
        if detect_oom(Path(str(record["log"]))):
            raise CudaOom("CUDA OOM during MV inference")
        raise QueueError(f"MV inference failed with {record['returncode']}")
    if not valid_npz(path, views, expected, weights_sha, repo_commit):
        raise QueueError(f"MV inference wrote an invalid NPZ or metadata: {path}")
    return path


def write_mv_provenance(
    run_dir: Path,
    paths: Mapping[str, Path],
    algorithm: Mapping[str, str | None],
    seed: int,
    views: int,
    npz: Path,
) -> Path:
    """Record which geometry/training scripts produced the geometry for this run."""
    path = run_dir / "mv-provenance.json"
    atomic_json(
        path,
        {
            "infer_script": str(paths["infer"]),
            "exporter_script": str(paths["exporter"]),
            "experiment_script": str(paths["experiment"]),
            "algorithm": dict(algorithm),
            "infer_sha256": algorithm["infer"],
            "exporter_sha256": algorithm["exporter"],
            "experiment_sha256": algorithm["experiment"],
            "seed": seed,
            "views": views,
            "npz": str(npz),
            "created_at": iso_now(),
        },
    )
    return path


def unexpected_failure(
    workdir: Path,
    state: dict[str, Any],
    objective: Objective,
    views: int,
    leg: str,
    attempt_dir: Path,
    attempt: dict[str, Any],
    error: Exception,
) -> None:
    if attempt.get("status") in {"success", "failed", "failed_oom", "deadline", "blocked_12", "blocked_8"}:
        return
    reason = f"{type(error).__name__}: {error}"
    attempt["status"] = "failed"
    attempt["error"] = reason
    attempt["ended_at"] = iso_now()
    failure_dir = write_failure(workdir, attempt_dir, attempt, reason, False)
    attempt["failure_dir"] = failure_dir
    finalize_attempt(attempt_dir, attempt)
    append_attempt(state, objective.objective_id, views, leg, attempt)
    set_leg(
        state,
        objective.objective_id,
        views,
        leg,
        "failed",
        run_dir=attempt.get("run_dir"),
        error=reason,
        failure_dir=failure_dir,
    )


def run_vggt_job(
    workdir: Path,
    state: dict[str, Any],
    objective: Objective,
    views: int,
    deadline_epoch: float,
    poll_seconds: float,
    gpu_free_timeout: float,
    seed: int,
) -> JobResult:
    paths = work_paths(workdir)
    base_name = run_base_name(objective, "vggt", views)
    found = discover_completed_run(
        paths["runs"],
        base_name,
        lambda path: validate_completed_run(path, objective.steps, views),
    )
    if found is not None:
        path, validation = found
        set_leg(
            state,
            objective.objective_id,
            views,
            "vggt",
            "complete",
            run_dir=str(path),
            adopted=True,
            completed_at=iso_now(),
            metrics=metrics_summary(validation.metrics or {}),
            metrics_sha256=validation.metrics_sha256,
            manifest_sha256=validation.manifest_sha256,
            selection_sha256=validation.selection_sha256,
        )
        return JobResult("success", views, "already complete")
    run_dir = next_run_dir(paths["runs"], base_name)
    attempt_dir, attempt = start_attempt(workdir, state, objective, views, "vggt", base_name)
    attempt["run_dir"] = str(run_dir)
    attempt["inputs"] = (state.get("inputs") or {}).get(objective.scene) or {}
    env = training_env(workdir)
    attempt["environment"] = {
        **tracked_environment(env),
        "training_python": str(paths["training_python"]),
    }
    ctx = ExecutionContext(workdir, state, attempt_dir, attempt, deadline_epoch, poll_seconds, gpu_free_timeout)
    command = [
        str(paths["training_python"]),
        str(paths["experiment"]),
        "--vggt",
        "--scene",
        str(scene_input_dir(workdir, objective.scene)),
        "--scene-id",
        objective.scene,
        "--output",
        str(run_dir),
        "--views",
        str(views),
        "--steps",
        str(objective.steps),
        "--seed",
        str(seed),
    ]
    try:
        record = ctx.run("vggt", command, paths["rescene"], env, gpu=True)
        oom = detect_oom(Path(str(record["log"])))
        attempt["oom_detected"] = oom
        if record["timed_out"]:
            return fail_job(
                workdir, state, objective, views, "vggt", attempt_dir, attempt, "deadline", "deadline during VGGT"
            )
        if record["returncode"] != 0:
            status = "failed_oom" if oom else "failed"
            return fail_job(
                workdir,
                state,
                objective,
                views,
                "vggt",
                attempt_dir,
                attempt,
                status,
                f"VGGT exited {record['returncode']}",
                oom=oom,
            )
        validation = validate_completed_run(run_dir, objective.steps, views)
        if not validation.ok:
            status = "failed"
            if validation.reason == "run is degraded":
                status = "blocked_12" if views == PREFERRED_VIEWS else "blocked_8"
            return fail_job(
                workdir,
                state,
                objective,
                views,
                "vggt",
                attempt_dir,
                attempt,
                status,
                f"VGGT run is incomplete: {validation.reason}",
            )
        return complete_job(state, objective, views, "vggt", attempt_dir, attempt, validation)
    except DeadlineReached as error:
        return fail_job(workdir, state, objective, views, "vggt", attempt_dir, attempt, "deadline", str(error))
    except Exception as error:
        unexpected_failure(workdir, state, objective, views, "vggt", attempt_dir, attempt, error)
        raise
    finally:
        finalize_attempt(attempt_dir, attempt)


def run_mv_job(
    workdir: Path,
    state: dict[str, Any],
    objective: Objective,
    views: int,
    deadline_epoch: float,
    poll_seconds: float,
    gpu_free_timeout: float,
    seed: int,
) -> JobResult:
    paths = work_paths(workdir)
    algorithm = current_mv_identity(workdir)
    missing_scripts = [name for name, digest in algorithm.items() if digest is None]
    if missing_scripts:
        raise EnvironmentBlocked(f"MV algorithm scripts are missing: {', '.join(missing_scripts)}")
    infer_script = paths["infer"]
    infer_sha256 = algorithm["infer"]
    vggt = leg_record(state, objective.objective_id, views, "vggt")
    vggt_status = str(vggt.get("status", "pending"))
    if vggt_status != "complete":
        status = "blocked_8" if views == FALLBACK_VIEWS else "blocked_12"
        reason = f"paired VGGT status {vggt_status}; no valid geometry baseline"
        set_leg(
            state,
            objective.objective_id,
            views,
            "mv",
            status,
            reason=reason,
            error=reason,
            paired_vggt_status=vggt_status,
            blocked_at=iso_now(),
        )
        raise QueueError(reason)
    vggt_run = Path(str(vggt["run_dir"]))
    expected = selection_names(vggt_run, views)
    base_name = run_base_name(objective, "mv", views)
    found = discover_completed_run(
        paths["runs"],
        base_name,
        lambda path: validate_mv_run(path, vggt_run, objective.steps, views),
    )
    if found is not None:
        path, validation = found
        report_ok, report_reason = validate_report(path, objective.steps, views)
        if report_ok:
            set_leg(
                state,
                objective.objective_id,
                views,
                "mv",
                "complete",
                run_dir=str(path),
                adopted=True,
                completed_at=iso_now(),
                metrics=metrics_summary(validation.metrics or {}),
                metrics_sha256=validation.metrics_sha256,
                manifest_sha256=validation.manifest_sha256,
                selection_sha256=validation.selection_sha256,
                report=str(path / "comparison.json"),
            )
            return JobResult("success", views, "already complete")
    attempt_dir, attempt = start_attempt(workdir, state, objective, views, "mv", base_name)
    attempt["vggt_run"] = str(vggt_run)
    attempt["seed"] = seed
    attempt["infer"] = str(infer_script)
    attempt["algorithm"] = dict(algorithm)
    attempt["infer_sha256"] = infer_sha256
    attempt["exporter_sha256"] = algorithm["exporter"]
    attempt["experiment_sha256"] = algorithm["experiment"]
    if found is not None:
        attempt["run_dir"] = str(found[0])
    attempt["inputs"] = (state.get("inputs") or {}).get(objective.scene) or {}
    attempt["environment"] = {"training_python": str(paths["training_python"]), "mv_python": str(paths["mv_python"])}
    ctx = ExecutionContext(workdir, state, attempt_dir, attempt, deadline_epoch, poll_seconds, gpu_free_timeout)
    try:
        environment = verify_mv_environment(workdir, state)
        attempt["weights"] = environment["weights"]
        attempt["repo"] = environment["repo"]
        attempt["environment"].update(
            {
                **tracked_environment(training_env(workdir)),
                "mv_repo": environment["repo"]["path"],
                "mv_repo_commit": environment["repo"]["commit"],
                "weights": environment["weights"]["path"],
                "weights_sha256": environment["weights"]["sha256"],
                "infer": str(infer_script),
                "infer_sha256": infer_sha256,
                "exporter_sha256": algorithm["exporter"],
                "experiment_sha256": algorithm["experiment"],
            }
        )
        validation: Validation | None = None
        mv_run: Path
        if found is None:
            image_list = ensure_image_list(ctx, vggt_run, views, expected)
            npz = ensure_npz(
                ctx,
                vggt_run,
                views,
                image_list,
                expected,
                environment["weights"]["sha256"],
                environment["repo"]["commit"],
                seed,
                infer_sha256,
            )
            mv_run = next_run_dir(paths["runs"], base_name)
            if mv_run.exists():
                raise QueueError(f"MV destination already exists: {mv_run}")
            attempt["run_dir"] = str(mv_run)
            attempt["npz"] = str(npz)
            command = [
                str(paths["training_python"]),
                str(paths["experiment"]),
                "--mv",
                "--vggt-run",
                str(vggt_run),
                "--npz",
                str(npz),
                "--output",
                str(mv_run),
                "--scene-id",
                objective.scene,
                "--views",
                str(views),
                "--steps",
                str(objective.steps),
                "--seed",
                str(seed),
            ]
            record = ctx.run("mv-train", command, paths["rescene"], training_env(workdir), gpu=True)
            attempt["oom_detected"] = detect_oom(Path(str(record["log"])))
            if record["timed_out"]:
                return fail_job(
                    workdir,
                    state,
                    objective,
                    views,
                    "mv",
                    attempt_dir,
                    attempt,
                    "deadline",
                    "deadline during MV training",
                )
            if record["returncode"] != 0:
                if attempt["oom_detected"]:
                    return fail_job(
                        workdir,
                        state,
                        objective,
                        views,
                        "mv",
                        attempt_dir,
                        attempt,
                        "failed_oom",
                        f"MV training exited {record['returncode']}",
                        oom=True,
                    )
                return fail_job(
                    workdir,
                    state,
                    objective,
                    views,
                    "mv",
                    attempt_dir,
                    attempt,
                    "failed",
                    f"MV training exited {record['returncode']}",
                )
            provenance = write_mv_provenance(
                mv_run,
                paths,
                algorithm,
                seed,
                views,
                npz,
            )
            attempt["provenance"] = str(provenance)
            validation = validate_mv_run(mv_run, vggt_run, objective.steps, views)
        else:
            mv_run, validation = found
            attempt["run_dir"] = str(mv_run)
        if validation is None or not validation.ok:
            reason = validation.reason if validation else "MV validation did not run"
            attempt["validation_invalid"] = True
            status = "failed"
            if validation is not None and validation.reason == "run is degraded":
                status = "blocked_12" if views == PREFERRED_VIEWS else "blocked_8"
            return fail_job(
                workdir,
                state,
                objective,
                views,
                "mv",
                attempt_dir,
                attempt,
                status,
                f"MV run is incomplete: {reason}",
            )
        report_ok, report_reason = validate_report(mv_run, objective.steps, views)
        if not report_ok:
            command = [
                str(paths["training_python"]),
                str(paths["experiment"]),
                "--report",
                "--vggt-run",
                str(vggt_run),
                "--output",
                str(mv_run),
                "--steps",
                str(objective.steps),
            ]
            record = ctx.run("report", command, paths["rescene"], training_env(workdir))
            if record["timed_out"]:
                return fail_job(
                    workdir,
                    state,
                    objective,
                    views,
                    "mv",
                    attempt_dir,
                    attempt,
                    "deadline",
                    "deadline during MV report",
                )
            if record["returncode"] != 0:
                return fail_job(
                    workdir,
                    state,
                    objective,
                    views,
                    "mv",
                    attempt_dir,
                    attempt,
                    "failed",
                    f"MV report exited {record['returncode']}",
                )
            report_ok, report_reason = validate_report(mv_run, objective.steps, views)
            if not report_ok:
                attempt["validation_invalid"] = True
                return fail_job(
                    workdir,
                    state,
                    objective,
                    views,
                    "mv",
                    attempt_dir,
                    attempt,
                    "failed",
                    f"MV report is invalid: {report_reason}",
                )
        return complete_job(
            state,
            objective,
            views,
            "mv",
            attempt_dir,
            attempt,
            validation,
            report=str(mv_run / "comparison.json"),
        )
    except CudaOom as error:
        return fail_job(
            workdir,
            state,
            objective,
            views,
            "mv",
            attempt_dir,
            attempt,
            "failed_oom",
            str(error),
            oom=True,
        )
    except DeadlineReached as error:
        return fail_job(workdir, state, objective, views, "mv", attempt_dir, attempt, "deadline", str(error))
    except Exception as error:
        unexpected_failure(workdir, state, objective, views, "mv", attempt_dir, attempt, error)
        raise
    finally:
        finalize_attempt(attempt_dir, attempt)


def state_summary(state: Mapping[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for objective in OBJECTIVES:
        views = objective_views(state, objective.objective_id)
        vggt = leg_record(state, objective.objective_id, views, "vggt")
        mv = leg_record(state, objective.objective_id, views, "mv")
        summary[objective.objective_id] = {
            "views": views,
            "steps": objective.steps,
            "candidate": objective.tag or "baseline",
            "vggt": vggt.get("status", "pending"),
            "mv": mv.get("status", "pending"),
            "vggt_run": vggt.get("run_dir"),
            "mv_run": mv.get("run_dir"),
        }
    return summary


def show_status(workdir: Path, deadline_epoch: float) -> int:
    state = load_state(work_paths(workdir)["queue"] / "state.json")
    readiness = check_readiness(workdir)
    budget = Budget(deadline_epoch - time.time())
    selection = select_action(OBJECTIVES, state, readiness, budget)
    payload = {
        "workdir": str(workdir),
        "deadline_epoch": deadline_epoch,
        "remaining_seconds": round(budget.remaining_seconds, 1),
        "zone": budget.zone,
        "readiness": {
            "vggt_ready": readiness.vggt_ready,
            "mv_ready": readiness.mv_ready,
            "ready_scenes": sorted(readiness.ready_scenes),
            "missing": list(readiness.missing),
        },
        "objectives": state_summary(state),
        "next_action": (
            {
                "objective": selection.action.objective.objective_id,
                "leg": selection.action.leg,
                "views": selection.action.views,
            }
            if selection.action
            else None
        ),
        "blocked": list(selection.blocked),
        "complete": selection.complete,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return EXIT_COMPLETE


def terminal_oom(state: Mapping[str, Any]) -> list[str]:
    """Return legs whose fallback 8-view attempt already OOMed."""
    terminal: list[str] = []
    for objective in OBJECTIVES:
        if objective_views(state, objective.objective_id) != FALLBACK_VIEWS:
            continue
        for leg in ("vggt", "mv"):
            if leg_status(state, objective.objective_id, FALLBACK_VIEWS, leg) == "failed_oom":
                terminal.append(f"{objective.objective_id}/{leg}/v{FALLBACK_VIEWS}")
    return terminal


def only_terminal_blocks(blocked: Sequence[str]) -> bool:
    return bool(blocked) and all(
        "status " in reason or "external VGGT run not available" in reason or "dependency " in reason
        for reason in blocked
    )


def run_loop(
    workdir: Path,
    state: dict[str, Any],
    state_path: Path,
    deadline_epoch: float,
    poll_seconds: float,
    ready_timeout_seconds: float,
    gpu_free_timeout: float,
    seed: int,
) -> int:
    queue_root = work_paths(workdir)["queue"]
    idle_since: float | None = None
    while True:
        budget = Budget(deadline_epoch - time.time())
        if budget.zone == "stop":
            log_event(queue_root, "stop_deadline", remaining_seconds=round(budget.remaining_seconds, 1))
            save_state(state_path, state)
            return EXIT_DEADLINE
        blocked_runs = detect_blocked_runs(workdir, state)
        if blocked_runs:
            log_event(queue_root, "blocked_invalid_runs", runs=blocked_runs)
            save_state(state_path, state)
        terminal = terminal_oom(state)
        if terminal:
            log_event(queue_root, "stop_oom_at_fallback_views", legs=terminal)
            save_state(state_path, state)
            return EXIT_OOM_8
        readiness = check_readiness(workdir)
        selection = select_action(OBJECTIVES, state, readiness, budget)
        if selection.action is None:
            if selection.complete:
                log_event(queue_root, "all_objectives_complete")
                save_state(state_path, state)
                return EXIT_COMPLETE
            if only_terminal_blocks(selection.blocked):
                log_event(queue_root, "blocked_terminal_objectives", blocked=list(selection.blocked))
                save_state(state_path, state)
                return EXIT_BLOCKED
            now = time.monotonic()
            if idle_since is None:
                idle_since = now
            waited = now - idle_since
            if waited >= ready_timeout_seconds:
                log_event(
                    queue_root,
                    "blocked_no_ready_work",
                    waited_seconds=round(waited, 1),
                    blocked=list(selection.blocked),
                    readiness=readiness.missing,
                )
                save_state(state_path, state)
                return EXIT_BLOCKED
            log_event(
                queue_root,
                "waiting_for_ready_work",
                slept_seconds=round(min(poll_seconds, ready_timeout_seconds - waited), 1),
                blocked=list(selection.blocked),
            )
            time.sleep(max(0.5, min(poll_seconds, ready_timeout_seconds - waited, deadline_epoch - time.time())))
            continue
        idle_since = None
        action = selection.action
        set_leg(state, action.objective.objective_id, action.views, action.leg, "running", started_at=iso_now())
        save_state(state_path, state)
        log_event(
            queue_root,
            "job_start",
            objective=action.objective.objective_id,
            leg=action.leg,
            views=action.views,
            steps=action.objective.steps,
            remaining_seconds=round(budget.remaining_seconds, 1),
        )
        try:
            if action.leg == "vggt":
                result = run_vggt_job(
                    workdir,
                    state,
                    action.objective,
                    action.views,
                    deadline_epoch,
                    poll_seconds,
                    gpu_free_timeout,
                    seed,
                )
            else:
                result = run_mv_job(
                    workdir,
                    state,
                    action.objective,
                    action.views,
                    deadline_epoch,
                    poll_seconds,
                    gpu_free_timeout,
                    seed,
                )
        except GpuBusyError as error:
            log_event(queue_root, "stop_gpu_busy", error=str(error))
            save_state(state_path, state)
            return EXIT_GPU_BUSY
        except DeadlineReached as error:
            log_event(queue_root, "stop_deadline", error=str(error))
            save_state(state_path, state)
            return EXIT_DEADLINE
        except EnvironmentBlocked as error:
            log_event(queue_root, "stop_environment", error=str(error))
            save_state(state_path, state)
            return EXIT_FAILURE
        except QueueError as error:
            log_event(queue_root, "stop_failure", error=str(error))
            save_state(state_path, state)
            return EXIT_FAILURE
        except Exception as error:
            log_event(
                queue_root,
                "stop_unexpected",
                error=f"{type(error).__name__}: {error}",
                traceback=traceback.format_exc(),
            )
            save_state(state_path, state)
            return EXIT_UNEXPECTED
        save_state(state_path, state)
        if result.status == "success":
            log_event(
                queue_root,
                "job_complete",
                objective=action.objective.objective_id,
                leg=action.leg,
                views=action.views,
                detail=result.reason,
            )
            continue
        if result.status == "blocked_12":
            if action.objective.external_vggt:
                save_state(state_path, state)
                log_event(
                    queue_root,
                    "external_candidate_blocked",
                    objective=action.objective.objective_id,
                    leg=action.leg,
                    detail=result.reason,
                )
                continue
            if action.views != PREFERRED_VIEWS:
                log_event(queue_root, "stop_job_failure", detail=result.reason)
                return EXIT_FAILURE
            decision = apply_coverage_fallback(state, action.objective.objective_id, result.reason)
            propagated = propagate_scene_12_block(
                state,
                action.objective.scene,
                result.reason,
                tag=action.objective.tag,
            )
            save_state(state_path, state)
            if decision not in {"retry_8", "already_8"}:
                log_event(queue_root, "stop_invalid_12_no_fallback", detail=result.reason)
                return EXIT_FAILURE
            log_event(
                queue_root,
                "invalid_12_fallback_8",
                objective=action.objective.objective_id,
                leg=action.leg,
                failure=result.failure_dir,
                propagated=propagated,
            )
            continue
        if result.status == "blocked_8":
            if action.objective.external_vggt:
                save_state(state_path, state)
                log_event(
                    queue_root,
                    "external_candidate_blocked",
                    objective=action.objective.objective_id,
                    leg=action.leg,
                    detail=result.reason,
                )
                continue
            propagated = propagate_scene_8_block(
                state,
                action.objective.scene,
                result.reason,
                exclude_id=action.objective.objective_id,
                tag=action.objective.tag,
            )
            save_state(state_path, state)
            log_event(
                queue_root,
                "invalid_8_blocked",
                objective=action.objective.objective_id,
                leg=action.leg,
                detail=result.reason,
                propagated=propagated,
                failure=result.failure_dir,
            )
            continue
        if result.status == "deadline":
            log_event(queue_root, "stop_deadline", detail=result.reason)
            return EXIT_DEADLINE
        if result.status == "failed_oom":
            if action.objective.external_vggt:
                save_state(state_path, state)
                log_event(
                    queue_root,
                    "external_candidate_blocked",
                    objective=action.objective.objective_id,
                    leg=action.leg,
                    views=action.views,
                    detail=result.reason,
                )
                continue
            if action.views == FALLBACK_VIEWS:
                log_event(
                    queue_root,
                    "stop_oom_at_fallback_views",
                    objective=action.objective.objective_id,
                    leg=action.leg,
                    views=action.views,
                    failure=result.failure_dir,
                )
                return EXIT_OOM_8
            decision = apply_oom_fallback(
                state,
                action.objective.objective_id,
                action.views,
                result.reason,
            )
            save_state(state_path, state)
            if decision != "retry_8":
                log_event(queue_root, "stop_oom_no_fallback", detail=result.reason)
                return EXIT_OOM_8
            log_event(
                queue_root,
                "oom_fallback_8",
                objective=action.objective.objective_id,
                leg=action.leg,
                failure=result.failure_dir,
            )
            continue
        log_event(
            queue_root,
            "stop_job_failure",
            objective=action.objective.objective_id,
            leg=action.leg,
            views=action.views,
            detail=result.reason,
            failure=result.failure_dir,
        )
        return EXIT_FAILURE


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    parser.add_argument("--deadline", default=str(DEFAULT_DEADLINE_EPOCH))
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--ready-timeout-seconds", type=float, default=DEFAULT_READY_TIMEOUT_SECONDS)
    parser.add_argument("--gpu-free-timeout-seconds", type=float, default=DEFAULT_GPU_FREE_TIMEOUT_SECONDS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--normalize-state", action="store_true")
    args = parser.parse_args(argv)
    try:
        deadline_epoch = parse_deadline(args.deadline)
    except ValueError as error:
        print(json.dumps({"message": "invalid_deadline", "error": str(error)}))
        return EXIT_DEADLINE
    workdir = args.workdir.resolve()
    paths = work_paths(workdir)
    queue_root = paths["queue"]
    queue_root.mkdir(parents=True, exist_ok=True)
    if args.status:
        return show_status(workdir, deadline_epoch)
    if args.normalize_state:
        state_path = queue_root / "state.json"
        state = load_state(state_path)
        notes = normalize_orphan_mv_legs(state)
        save_state(state_path, state)
        log_event(queue_root, "state_normalized", notes=notes, state=str(state_path))
        print(json.dumps({"normalized": notes}, indent=2))
        return 0
    if time.time() >= deadline_epoch:
        log_event(queue_root, "stop_deadline_before_start", deadline_epoch=deadline_epoch)
        return EXIT_DEADLINE
    lock_handle: Any = None
    try:
        algorithm = current_mv_identity(workdir)
        log_event(
            queue_root,
            "queue_starting",
            workdir=str(workdir),
            deadline_epoch=deadline_epoch,
            algorithm=algorithm,
        )
        log_event(queue_root, "waiting_for_lock", lock=str(paths["lock"]))
        lock_handle = acquire_lock(paths["lock"], deadline_epoch, args.poll_seconds)
        log_event(queue_root, "lock_acquired", lock=str(paths["lock"]))
        state_path = queue_root / "state.json"
        state = load_state(state_path)
        bind_deadline(state, deadline_epoch)
        notes = recover_state(state, algorithm)
        if notes:
            log_event(queue_root, "state_recovered", notes=notes)
        refresh_input_snapshots(workdir, state, queue_root)
        previous = state.get("resources") or {}
        resources = snapshot_resources(workdir)
        for key in ("verified_weights", "verified_repo"):
            if key in previous:
                resources[key] = previous[key]
        state["resources"] = resources
        adopted = adopt_completed_runs(workdir, state)
        blocked_runs = detect_blocked_runs(workdir, state, algorithm)
        save_state(state_path, state)
        if adopted:
            log_event(queue_root, "adopted_completed_runs", runs=adopted)
        if blocked_runs:
            log_event(queue_root, "blocked_invalid_runs", runs=blocked_runs)
        log_event(
            queue_root,
            "queue_ready",
            objectives=state_summary(state),
            readiness=check_readiness(workdir).missing,
        )
        return run_loop(
            workdir,
            state,
            state_path,
            deadline_epoch,
            args.poll_seconds,
            args.ready_timeout_seconds,
            args.gpu_free_timeout_seconds,
            args.seed,
        )
    except DeadlineReached as error:
        log_event(queue_root, "stop_deadline", error=str(error))
        return EXIT_DEADLINE
    except GpuBusyError as error:
        log_event(queue_root, "stop_gpu_busy", error=str(error))
        return EXIT_GPU_BUSY
    except QueueError as error:
        log_event(queue_root, "stop_failure", error=str(error), traceback=traceback.format_exc())
        return EXIT_FAILURE
    except Exception as error:
        log_event(
            queue_root,
            "stop_unexpected",
            error=f"{type(error).__name__}: {error}",
            traceback=traceback.format_exc(),
        )
        return EXIT_UNEXPECTED
    finally:
        if lock_handle is not None:
            release_lock(lock_handle)


if __name__ == "__main__":
    sys.exit(main())
