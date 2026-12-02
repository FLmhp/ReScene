import json
from pathlib import Path

import pytest

from rescene.backends import InvalidInputError
from rescene.config import fast_geometry_config, profile_config
from rescene.job import FAST_GEOMETRY_ROUTES, read_input_error, run_job_spec, worker_fast_geometry_backend


def test_run_job_rejects_missing_fields(tmp_path):
    spec = tmp_path / "job.json"
    spec.write_text(json.dumps({"job_id": "one"}), encoding="utf-8")
    with pytest.raises(ValueError, match="Missing job fields"):
        run_job_spec(spec, tmp_path / "output")


def test_run_job_rejects_unknown_profile(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    spec = tmp_path / "job.json"
    spec.write_text(
        json.dumps({"job_id": "one", "profile": "turbo", "input_dir": str(images)}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unsupported profile"):
        run_job_spec(spec, tmp_path / "output")


def test_run_job_passes_single_video_to_pipeline(tmp_path, monkeypatch):
    video = tmp_path / "clip.mp4"
    video.touch()
    spec = tmp_path / "job.json"
    spec.write_text(json.dumps({"job_id": "one", "profile": "quality", "input_path": str(video)}))
    monkeypatch.setattr("rescene.job.run_pipeline", lambda _profile, path, _run_id, **_options: path)
    assert run_job_spec(spec, tmp_path / "output") == video


CANARY_JOB = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_JOB = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _fast_spec(tmp_path, job_id=CANARY_JOB, *, resume=False, **extra):
    video = tmp_path / "clip.mp4"
    video.touch()
    spec = tmp_path / "job.json"
    spec.write_text(
        json.dumps({"job_id": job_id, "profile": "fast", "input_path": str(video), "resume": resume, **extra}),
        encoding="utf-8",
    )
    return spec


def _capture_pipeline(monkeypatch):
    calls = []

    def run(profile, input_path, run_id, **options):
        calls.append((profile, run_id, options))
        return Path(input_path)

    monkeypatch.setattr("rescene.job.run_pipeline", run)
    return calls


def test_fast_geometry_config_switches_only_the_geometry_backend():
    baseline = fast_geometry_config("vggt")
    candidate = fast_geometry_config("colmap")

    assert baseline == profile_config("fast")
    assert candidate.name.value == "fast"
    assert candidate.geometry_backend == "colmap"
    assert candidate.use_bundle_adjustment is True
    assert candidate.dense_reconstruction is False
    assert (candidate.max_frames, candidate.preprocess_max_side, candidate.gsplat_steps) == (80, 1600, 7000)
    with pytest.raises(ValueError, match="backend"):
        fast_geometry_config("mv")


def test_worker_fast_geometry_backend_reads_only_the_protected_setting(monkeypatch):
    monkeypatch.delenv("RESCENE_FAST_GEOMETRY_ROLLOUT", raising=False)
    assert worker_fast_geometry_backend() == "vggt"
    assert worker_fast_geometry_backend(CANARY_JOB) == "vggt"

    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "vggt")
    assert worker_fast_geometry_backend(CANARY_JOB) == "vggt"

    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "colmap")
    assert worker_fast_geometry_backend(CANARY_JOB) == "colmap"
    assert worker_fast_geometry_backend() == "colmap"

    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", f"canary:{CANARY_JOB},{OTHER_JOB}")
    assert worker_fast_geometry_backend(CANARY_JOB) == "colmap"
    assert worker_fast_geometry_backend(OTHER_JOB) == "colmap"
    assert worker_fast_geometry_backend("33333333-3333-4333-8333-333333333333") == "vggt"
    assert worker_fast_geometry_backend() == "vggt"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "COLMAP",
        " colmap",
        "rollout",
        CANARY_JOB,
        "canary:",
        "canary:not-a-uuid",
        f"canary:{CANARY_JOB},",
        f"canary:{CANARY_JOB},{CANARY_JOB}",
        f"canary:{CANARY_JOB.upper()}",
        f"canary: {CANARY_JOB}",
        f"canary:{CANARY_JOB}, {OTHER_JOB}",
        "canary:11111111111141118111111111111111",
    ],
)
def test_worker_fast_geometry_backend_rejects_invalid_settings(monkeypatch, value):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", value)
    with pytest.raises(ValueError):
        worker_fast_geometry_backend(CANARY_JOB)


def test_fast_job_uses_the_canary_route_for_an_exact_match(tmp_path, monkeypatch):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", f"canary:{CANARY_JOB}")
    calls = _capture_pipeline(monkeypatch)

    run_job_spec(_fast_spec(tmp_path), tmp_path / "output")

    assert len(calls) == 1
    profile, run_id, options = calls[0]
    assert (profile, run_id) == ("fast", CANARY_JOB)
    assert options["resume"] is False
    assert options["config_override"].geometry_backend == "colmap"
    assert options["metadata"] == {
        "job_id": CANARY_JOB,
        "source": "worker",
        "geometry_route": "fast-colmap-sparse-v1",
    }


def test_fast_job_ignores_backend_fields_in_the_job_json(tmp_path, monkeypatch):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", f"canary:{CANARY_JOB}")
    calls = _capture_pipeline(monkeypatch)
    spec = _fast_spec(tmp_path, job_id=OTHER_JOB, geometry_backend="colmap", fast_geometry_backend="colmap")

    run_job_spec(spec, tmp_path / "output")

    options = calls[0][2]
    assert options["config_override"].geometry_backend == "vggt"
    assert options["metadata"]["geometry_route"] == "fast-vggt-v1"


@pytest.mark.parametrize(("recorded", "rollout"), [("vggt", "colmap"), ("colmap", "vggt")])
def test_resume_uses_the_checkpoint_route_over_the_current_switch(tmp_path, monkeypatch, recorded, rollout):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", rollout)
    output = tmp_path / "output"
    output.mkdir()
    config = fast_geometry_config(recorded)
    (output / "config.json").write_text(json.dumps(config.to_dict()), encoding="utf-8")
    calls = _capture_pipeline(monkeypatch)

    run_job_spec(_fast_spec(tmp_path, resume=True), output)

    options = calls[0][2]
    assert options["resume"] is True
    assert options["config_override"] == config
    assert options["metadata"]["geometry_route"] == FAST_GEOMETRY_ROUTES[recorded]


def test_force_resume_also_uses_the_checkpoint_route(tmp_path, monkeypatch):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "colmap")
    output = tmp_path / "output"
    output.mkdir()
    config = fast_geometry_config("vggt")
    (output / "config.json").write_text(json.dumps(config.to_dict()), encoding="utf-8")
    calls = _capture_pipeline(monkeypatch)

    run_job_spec(_fast_spec(tmp_path, resume=False), output, force_resume=True)

    options = calls[0][2]
    assert options["resume"] is True
    assert options["config_override"] == config
    assert options["metadata"]["geometry_route"] == "fast-vggt-v1"


@pytest.mark.parametrize(
    "content",
    [
        None,
        "{",
        "[]",
        json.dumps({"name": "balanced", "geometry_backend": "vggt", "dense_reconstruction": False}),
        json.dumps({"name": "fast", "geometry_backend": "vggt"}),
        json.dumps({"name": "fast", "geometry_backend": "mv", "dense_reconstruction": False}),
        json.dumps({"name": "fast", "geometry_backend": "colmap", "dense_reconstruction": True}),
    ],
)
def test_resume_rejects_missing_or_incompatible_checkpoint_config(tmp_path, monkeypatch, content):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "colmap")
    output = tmp_path / "output"
    output.mkdir()
    path = output / "config.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    before = path.read_bytes() if path.exists() else None
    calls = _capture_pipeline(monkeypatch)

    with pytest.raises(ValueError, match="resume"):
        run_job_spec(_fast_spec(tmp_path, resume=True), output)

    assert calls == []
    assert (path.read_bytes() if path.exists() else None) == before


def test_non_fast_resume_keeps_the_legacy_profile_route(tmp_path, monkeypatch):
    monkeypatch.setenv("RESCENE_FAST_GEOMETRY_ROLLOUT", "colmap")
    calls = _capture_pipeline(monkeypatch)
    video = tmp_path / "clip.mp4"
    video.touch()
    spec = tmp_path / "job.json"
    spec.write_text(
        json.dumps({"job_id": "one", "profile": "balanced", "input_path": str(video), "resume": True}),
        encoding="utf-8",
    )

    run_job_spec(spec, tmp_path / "output")

    options = calls[0][2]
    assert options["resume"] is True
    assert options["config_override"] is None
    assert "geometry_route" not in options["metadata"]


def test_run_job_marks_invalid_input_for_the_worker(tmp_path, monkeypatch):
    message = "Input media cannot be reconstructed: VGGT keypoint extraction failed on 2 selected frame(s)"

    def explode(*_args, **_options):
        raise InvalidInputError(message)

    monkeypatch.setattr("rescene.job.run_pipeline", explode)
    with pytest.raises(InvalidInputError, match="2 selected frame"):
        run_job_spec(_fast_spec(tmp_path), tmp_path / "output")

    assert read_input_error(tmp_path / "output") == message


def test_run_job_does_not_mark_engine_failures_as_invalid_input(tmp_path, monkeypatch):
    def explode(*_args, **_options):
        raise RuntimeError("command failed (1)")

    monkeypatch.setattr("rescene.job.run_pipeline", explode)
    with pytest.raises(RuntimeError, match="command failed"):
        run_job_spec(_fast_spec(tmp_path), tmp_path / "output")

    assert read_input_error(tmp_path / "output") is None


def test_read_input_error_ignores_unreadable_markers(tmp_path, monkeypatch):
    output = tmp_path / "output"
    output.mkdir()
    assert read_input_error(output) is None
    (output / "input-error.json").write_text("{not json", encoding="utf-8")
    assert read_input_error(output) is None
    (output / "input-error.json").write_text(
        json.dumps({"error_code": "ENGINE_FAILED", "message": "x"}), encoding="utf-8"
    )
    assert read_input_error(output) is None
    (output / "input-error.json").write_text(
        json.dumps({"error_code": "INVALID_INPUT", "message": "  "}), encoding="utf-8"
    )
    assert read_input_error(output) is None
