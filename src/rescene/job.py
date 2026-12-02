"""Stable file-based entry point used by remote workers."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import suppress
from pathlib import Path

from rescene.backends import InvalidInputError
from rescene.config import ProfileConfig, fast_geometry_config
from rescene.pipeline import run_pipeline
from rescene.preprocess import classify_input

INPUT_ERROR_FILE = "input-error.json"

FAST_GEOMETRY_ROUTES: dict[str, str] = {
    "vggt": "fast-vggt-v1",
    "colmap": "fast-colmap-sparse-v1",
}


def _write_input_error(output_dir: Path, message: str) -> None:
    """Record an invalid-input verdict where the Worker can read it."""
    with suppress(OSError):
        (output_dir / INPUT_ERROR_FILE).write_text(
            json.dumps({"error_code": "INVALID_INPUT", "message": message}, ensure_ascii=False),
            encoding="utf-8",
        )


def read_input_error(output_dir: Path) -> str | None:
    """Return the engine's invalid-input message, or None when it failed otherwise."""
    try:
        payload = json.loads((output_dir / INPUT_ERROR_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("error_code") != "INVALID_INPUT":
        return None
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        return None
    return message.strip()[:4000]


def _canary_job_ids(value: str) -> frozenset[str]:
    """Validate the protected canary list and return its job IDs."""
    identifiers = value.removeprefix("canary:").split(",")
    try:
        canonical = [str(uuid.UUID(identifier)) for identifier in identifiers]
    except ValueError as error:
        raise ValueError(
            "RESCENE_FAST_GEOMETRY_ROLLOUT canary IDs must be canonical lowercase hyphenated UUIDs"
        ) from error
    if canonical != identifiers:
        raise ValueError("RESCENE_FAST_GEOMETRY_ROLLOUT canary IDs must be canonical lowercase hyphenated UUIDs")
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("RESCENE_FAST_GEOMETRY_ROLLOUT canary IDs must not repeat")
    return frozenset(identifiers)


def worker_fast_geometry_backend(job_id: str | None = None) -> str:
    """Resolve the FAST geometry backend from the protected Worker rollout setting."""
    value = os.environ.get("RESCENE_FAST_GEOMETRY_ROLLOUT")
    if value is None or value == "vggt":
        return "vggt"
    if value == "colmap":
        return "colmap"
    if not value.startswith("canary:"):
        raise ValueError(f"Unsupported RESCENE_FAST_GEOMETRY_ROLLOUT value: {value!r}")
    canaries = _canary_job_ids(value)
    return "colmap" if job_id is not None and job_id in canaries else "vggt"


def _resumed_fast_backend(output_dir: Path) -> str:
    """Read the route a checkpoint recorded before the pipeline replaces its config."""
    try:
        recorded = json.loads((output_dir / "config.json").read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError("Cannot resume FAST job: checkpoint has no config.json") from error
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("Cannot resume FAST job: checkpoint config.json is unreadable") from error
    if not isinstance(recorded, dict):
        raise ValueError("Cannot resume FAST job: checkpoint config.json is invalid")
    backend = recorded.get("geometry_backend")
    if (
        recorded.get("name") != "fast"
        or not isinstance(backend, str)
        or backend not in ("vggt", "colmap")
        or recorded.get("dense_reconstruction") is not False
    ):
        raise ValueError("Cannot resume FAST job: checkpoint config.json is incompatible with the sparse route")
    return backend


def run_job_spec(spec_path: Path, output_dir: Path, *, force_resume: bool = False) -> Path:
    """Run an image directory or a video from a Worker job spec."""
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    required = {"job_id", "profile"}
    missing = sorted(required - spec.keys())
    if not (spec.get("input_path") or spec.get("input_dir")):
        missing.append("input_path")
    if missing:
        raise ValueError(f"Missing job fields: {', '.join(missing)}")
    job_id = str(spec["job_id"])
    profile = str(spec["profile"])
    input_path = Path(str(spec.get("input_path") or spec["input_dir"])).resolve()
    if profile not in {"fast", "balanced", "quality"}:
        raise ValueError(f"Unsupported profile: {profile}")
    classify_input(input_path)
    resume = force_resume or bool(spec.get("resume", False))
    output_dir = output_dir.resolve()
    config_override: ProfileConfig | None = None
    metadata: dict[str, object] = {"job_id": job_id, "source": "worker"}
    if profile == "fast":
        backend = _resumed_fast_backend(output_dir) if resume else worker_fast_geometry_backend(job_id)
        config_override = fast_geometry_config(backend)
        metadata["geometry_route"] = FAST_GEOMETRY_ROUTES[backend]
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        return run_pipeline(
            profile,
            input_path,
            job_id,
            resume=resume,
            config_override=config_override,
            output_dir=output_dir,
            metadata=metadata,
        )
    except InvalidInputError as error:
        _write_input_error(output_dir, str(error))
        raise
