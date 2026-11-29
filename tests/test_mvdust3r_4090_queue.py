import json
from pathlib import Path

from scripts import mvdust3r_4090_queue as queue


def readiness(*, vggt: bool = True, mv: bool = False, scenes=("golden-kitchen", "playground")):
    return queue.Readiness(vggt, mv, frozenset(scenes), ())


def write_run(
    run: Path,
    *,
    steps: int,
    views: int,
    psnr: float = 20.0,
    weights_sha: str | None = None,
    wrong_step: bool = False,
    degraded: dict | None = None,
    validation_rate: float | None = 1.0,
) -> Path:
    run.mkdir(parents=True)
    names = [f"{index:06d}.jpg" for index in range(views)]
    validation = names[: max(1, views // 4)]
    train = names[len(validation) :]
    selection = {
        "image_to_source_id": {name: f"src-{name}" for name in names},
        "train_source_ids": [f"src-{name}" for name in train],
        "validation_source_ids": [f"src-{name}" for name in validation],
    }
    manifest = {
        "counts": {"selected": views},
        "frames": [{"file": f"images/{name}", "selected": True} for name in names],
    }
    metrics = {
        "photometric_step": steps - 2 if wrong_step else steps - 1,
        "photometric_split": "val",
        "psnr": psnr,
        "ssim": 0.8,
        "lpips": 0.2,
        "degraded": degraded,
    }
    if validation_rate is not None:
        metrics["validation_registration_rate"] = validation_rate
    if weights_sha is not None:
        metrics["inference_weights_sha256"] = weights_sha
    (run / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (run / "photometric_selection.json").write_text(json.dumps(selection), encoding="utf-8")
    (run / "input_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run


def test_vggt_runs_while_mv_environment_is_not_ready() -> None:
    state = queue.new_state()
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=False), queue.Budget(10 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "gk-smoke"
    assert selection.action.leg == "vggt"
    assert selection.action.views == 12

    queue.set_leg(state, "gk-smoke", 12, "vggt", "complete", run_dir="/runs/gk-smoke")
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=False), queue.Budget(10 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "gk-full"
    assert selection.action.leg == "vggt"
    assert any("gk-smoke" in reason and "MV" in reason for reason in selection.blocked)


def test_mv_leg_starts_only_after_matching_vggt() -> None:
    state = queue.new_state()
    queue.set_leg(state, "gk-smoke", 12, "vggt", "complete", run_dir="/runs/gk-smoke")
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=True), queue.Budget(10 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "gk-smoke"
    assert selection.action.leg == "mv"
    assert selection.action.views == 12


def test_completed_run_is_adopted_after_metric_validation(tmp_path: Path) -> None:
    run = write_run(tmp_path / "runs" / "golden-kitchen-vggt-12-100", steps=100, views=12)
    state = queue.new_state()
    adopted = queue.adopt_completed_runs(tmp_path, state)
    assert str(run) in adopted
    assert queue.leg_status(state, "gk-smoke", 12, "vggt") == "complete"
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=False), queue.Budget(10 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "gk-full"


def test_wrong_step_is_not_skipped_and_directory_is_not_overwritten(tmp_path: Path) -> None:
    base = "golden-kitchen-vggt-12-100"
    run = write_run(tmp_path / "runs" / base, steps=100, views=12, wrong_step=True)
    result = queue.validate_completed_run(run, 100, 12)
    assert not result.ok
    assert "photometric_step" in result.reason
    assert queue.discover_completed_run(tmp_path / "runs", base, lambda path: result) is None
    assert queue.next_run_dir(tmp_path / "runs", base).name == f"{base}-a2"


def test_12_view_oom_falls_back_to_paired_8_view_rerun() -> None:
    state = queue.new_state()
    queue.set_leg(state, "gk-smoke", 12, "vggt", "failed_oom", run_dir="/runs/failed-12")
    assert queue.apply_oom_fallback(state, "gk-smoke", 12, "CUDA out of memory") == "retry_8"
    assert queue.objective_views(state, "gk-smoke") == 8
    assert queue.leg_status(state, "gk-smoke", 8, "vggt") == "pending"
    assert queue.leg_status(state, "gk-smoke", 8, "mv") == "pending"
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=True), queue.Budget(10 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "gk-smoke"
    assert selection.action.leg == "vggt"
    assert selection.action.views == 8
    assert queue.apply_oom_fallback(state, "gk-smoke", 8, "CUDA out of memory") == "stop"
    queue.set_leg(state, "gk-smoke", 8, "vggt", "failed_oom", run_dir="/runs/failed-8")
    assert queue.terminal_oom(state) == ["gk-smoke/vggt/v8"]


def test_budget_limits_long_and_12_view_runs() -> None:
    assert queue.Budget(7 * 3600).zone == "normal"
    assert queue.Budget(5 * 3600).zone == "smoke8"
    assert queue.Budget(3 * 3600).zone == "stop"

    state = queue.new_state()
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=False), queue.Budget(5 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "gk-smoke"
    assert selection.action.views == 8

    queue.set_leg(state, "gk-smoke", 8, "vggt", "complete", run_dir="/runs/gk-smoke-8")
    selection = queue.select_action(queue.OBJECTIVES, state, readiness(mv=False), queue.Budget(5 * 3600))
    assert selection.action is not None
    assert selection.action.objective.objective_id == "pg-smoke"
    assert selection.action.views == 8
    assert any("gk-full" in reason and "12 views" in reason for reason in selection.blocked)

    stopped = queue.select_action(queue.OBJECTIVES, state, readiness(mv=False), queue.Budget(3 * 3600))
    assert stopped.action is None
    assert not stopped.complete
    assert stopped.blocked


def test_deadline_is_absolute_not_reset() -> None:
    assert queue.parse_deadline("1795985838") == 1795985838.0
    assert queue.parse_deadline("2026-11-29T20:57:18Z") == 1795985838.0
    state = queue.new_state()
    queue.bind_deadline(state, 1795985838.0)
    try:
        queue.bind_deadline(state, 1795985838.0 + 3600)
    except queue.QueueError as error:
        assert "refusing to reset" in str(error)
    else:
        raise AssertionError("a later deadline must be rejected")


def test_cuda_oom_detection_ignores_host_oom(tmp_path: Path) -> None:
    cuda = tmp_path / "cuda.log"
    cuda.write_text("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB\n", encoding="utf-8")
    assert queue.detect_oom(cuda)
    host = tmp_path / "host.log"
    host.write_text("Killed: out of memory\n", encoding="utf-8")
    assert not queue.detect_oom(host)


def test_degraded_12_run_is_blocked_and_does_not_rerun_same_spec(tmp_path: Path) -> None:
    run = write_run(
        tmp_path / "runs" / "playground-vggt-12-100",
        steps=100,
        views=12,
        degraded={"reason": "empty_sparse"},
    )
    assert not queue.validate_completed_run(run, 100, 12).ok
    state = queue.new_state()
    blocked = queue.detect_blocked_runs(tmp_path, state)
    assert str(run) in blocked
    assert queue.leg_status(state, "pg-smoke", 12, "vggt") == "blocked_12"
    assert queue.objective_views(state, "pg-smoke") == 8
    assert queue.objective_views(state, "pg-full") == 8
    selection = queue.select_action(
        [queue.OBJECTIVE_BY_ID["pg-smoke"]],
        state,
        readiness(mv=False),
        queue.Budget(10 * 3600),
    )
    assert selection.action is not None
    assert selection.action.leg == "vggt"
    assert selection.action.views == 8


def test_degraded_8_run_is_terminal_and_not_rerun(tmp_path: Path) -> None:
    run = write_run(
        tmp_path / "runs" / "playground-vggt-8-100",
        steps=100,
        views=8,
        degraded={"reason": "empty_sparse"},
    )
    state = queue.new_state()
    state["objectives"] = {"pg-smoke": {"views": 8, "variants": {}}}
    blocked = queue.detect_blocked_runs(tmp_path, state)
    assert str(run) in blocked
    assert queue.leg_status(state, "pg-smoke", 8, "vggt") == "blocked_8"
    assert queue.terminal_blocked_8(state) == ["pg-smoke/vggt/v8"]
    selection = queue.select_action(
        [queue.OBJECTIVE_BY_ID["pg-smoke"]],
        state,
        readiness(mv=False),
        queue.Budget(10 * 3600),
    )
    assert selection.action is None


def test_both_degraded_12_and_8_runs_are_blocked_in_one_scan(tmp_path: Path) -> None:
    run_12 = write_run(
        tmp_path / "runs" / "playground-vggt-12-100",
        steps=100,
        views=12,
        degraded={"reason": "empty_sparse"},
    )
    run_8 = write_run(
        tmp_path / "runs" / "playground-vggt-8-100",
        steps=100,
        views=8,
        degraded={"reason": "empty_sparse"},
    )
    state = queue.new_state()
    blocked = queue.detect_blocked_runs(tmp_path, state)
    assert str(run_12) in blocked
    assert str(run_8) in blocked
    assert queue.leg_status(state, "pg-smoke", 12, "vggt") == "blocked_12"
    assert queue.leg_status(state, "pg-smoke", 8, "vggt") == "blocked_8"
    assert queue.leg_status(state, "pg-full", 8, "vggt") == "blocked_8"
    selection = queue.select_action(
        [queue.OBJECTIVE_BY_ID["pg-smoke"], queue.OBJECTIVE_BY_ID["pg-full"]],
        state,
        readiness(mv=True),
        queue.Budget(10 * 3600),
    )
    assert selection.action is None
    assert selection.complete is False


def test_external_candidates_use_distinct_names_and_pair_mv(tmp_path: Path) -> None:
    for tag in ("depth10", "depth11", "depth15"):
        objective_id = f"pg-{tag}-smoke"
        objective = queue.OBJECTIVE_BY_ID[objective_id]
        assert queue.run_base_name(objective, "vggt", 12) == f"playground-vggt-{tag}-12-100"
        assert queue.run_base_name(objective, "mv", 12) == f"playground-mv-{tag}-12-100"
        run = write_run(
            tmp_path / "runs" / f"playground-vggt-{tag}-12-100",
            steps=100,
            views=12,
        )
        state = queue.new_state()
        adopted = queue.adopt_completed_runs(tmp_path, state)
        assert str(run) in adopted
        assert queue.leg_status(state, objective_id, 12, "vggt") == "complete"
        selection = queue.select_action([objective], state, readiness(mv=True), queue.Budget(10 * 3600))
        assert selection.action is not None
        assert selection.action.leg == "mv"
        assert selection.action.views == 12


def test_low_coverage_blocks_baseline_and_candidates(tmp_path: Path) -> None:
    baseline = write_run(
        tmp_path / "baseline" / "runs" / "playground-vggt-12-100",
        steps=100,
        views=12,
        validation_rate=0.9,
    )
    assert not queue.validate_completed_run(baseline, 100, 12).ok
    state = queue.new_state()
    blocked = queue.detect_blocked_runs(tmp_path / "baseline", state)
    assert str(baseline) in blocked
    assert queue.leg_status(state, "pg-smoke", 12, "vggt") == "blocked_12"
    assert queue.objective_views(state, "pg-smoke") == 8

    for tag in ("depth10", "depth11", "depth15"):
        candidate = write_run(
            tmp_path / f"candidate-{tag}" / "runs" / f"playground-vggt-{tag}-12-100",
            steps=100,
            views=12,
            validation_rate=0.5,
        )
        state = queue.new_state()
        blocked = queue.detect_blocked_runs(tmp_path / f"candidate-{tag}", state)
        assert str(candidate) in blocked
        assert queue.leg_status(state, f"pg-{tag}-smoke", 12, "vggt") == "blocked_12"
        assert queue.objective_views(state, f"pg-{tag}-smoke") == 12


def test_candidate_full_waits_for_same_tag_smoke_completion() -> None:
    for tag in ("depth10", "depth11", "depth15"):
        smoke_id = f"pg-{tag}-smoke"
        full_id = f"pg-{tag}-full"
        full = queue.OBJECTIVE_BY_ID[full_id]
        state = queue.new_state()
        queue.set_leg(state, smoke_id, 12, "vggt", "complete", run_dir=f"/runs/{tag}-smoke")
        queue.set_leg(state, full_id, 12, "vggt", "complete", run_dir=f"/runs/{tag}-full")
        selection = queue.select_action([full], state, readiness(mv=True), queue.Budget(10 * 3600))
        assert selection.action is None
        assert any(f"dependency {smoke_id}" in reason for reason in selection.blocked)
        queue.set_leg(state, smoke_id, 12, "mv", "complete", run_dir=f"/runs/{tag}-smoke-mv")
        selection = queue.select_action([full], state, readiness(mv=True), queue.Budget(10 * 3600))
        assert selection.action is not None
        assert selection.action.leg == "mv"


def test_terminal_block_classification() -> None:
    assert queue.only_terminal_blocks(
        [
            "pg-depth10-smoke: vggt status blocked_12",
            "pg-depth11-smoke: vggt status blocked_12",
            "pg-depth15-smoke: vggt status blocked_12",
            "pg-depth15-full: external VGGT run not available",
        ]
    )
    assert not queue.only_terminal_blocks(["gk-smoke: MV environment not ready"])


def test_mv_run_must_share_vggt_inputs_and_weights(tmp_path: Path) -> None:
    vggt = write_run(tmp_path / "runs" / "golden-kitchen-vggt-12-100", steps=100, views=12)
    mv = write_run(
        tmp_path / "runs" / "golden-kitchen-mv-12-100",
        steps=100,
        views=12,
        weights_sha=queue.MV_WEIGHTS_SHA256,
    )
    manifest = json.loads((mv / "input_manifest.json").read_text(encoding="utf-8"))
    for frame in manifest["frames"]:
        frame["file"] = f"/relocated/images/{Path(frame['file']).name}"
    (mv / "input_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert queue.validate_mv_run(mv, vggt, 100, 12).ok
    mv_low = write_run(
        tmp_path / "runs" / "golden-kitchen-mv-12-100-low",
        steps=100,
        views=12,
        weights_sha=queue.MV_WEIGHTS_SHA256,
        validation_rate=0.9,
    )
    assert not queue.validate_mv_run(mv_low, vggt, 100, 12).ok
    selection = json.loads((mv / "photometric_selection.json").read_text(encoding="utf-8"))
    selection["validation_source_ids"] = selection["validation_source_ids"][:-1]
    (mv / "photometric_selection.json").write_text(json.dumps(selection), encoding="utf-8")
    assert not queue.validate_mv_run(mv, vggt, 100, 12).ok


def test_changed_seed_does_not_reuse_cached_mv_npz(tmp_path: Path) -> None:
    workdir = tmp_path
    views = 2
    expected = ["000000.jpg", "000001.jpg"]
    weights_sha = "weights-sha"
    repo_commit = "repo-commit"

    class FakeInferContext:
        def __init__(self) -> None:
            self.workdir = workdir
            self.attempt = {"job_id": "mv-job"}
            self.infer_calls: list[list[str]] = []

        def run(self, label, argv, cwd, env, *, gpu=False):
            assert label == "mv-infer"
            self.infer_calls.append(list(argv))
            output = Path(argv[argv.index("--output") + 1])
            seed = int(argv[argv.index("--seed") + 1])
            output.write_bytes(b"PK\x03\x04" + f"geometry-{seed}".encode())
            output.with_suffix(".json").write_text(
                json.dumps(
                    {
                        "views": views,
                        "input_sources": expected,
                        "weights_sha256": weights_sha,
                        "repo_commit": repo_commit,
                        "seed": seed,
                    }
                ),
                encoding="utf-8",
            )
            return {"timed_out": False, "returncode": 0, "log": str(output)}

    args = (workdir / "vggt", views, workdir / "images.json", expected, weights_sha, repo_commit)
    first = FakeInferContext()
    path_42 = queue.ensure_npz(first, *args, seed=42, infer_sha256="infer-a")
    assert first.attempt.get("reused_npz") is None
    assert first.infer_calls and path_42.read_bytes().endswith(b"geometry-42")

    second = FakeInferContext()
    path_43 = queue.ensure_npz(second, *args, seed=43, infer_sha256="infer-a")
    assert second.attempt.get("reused_npz") is None
    assert second.infer_calls
    assert path_43 != path_42
    assert path_43.read_bytes().endswith(b"geometry-43")
    assert path_42.read_bytes().endswith(b"geometry-42")


def test_changed_infer_identity_does_not_reuse_cached_mv_npz(tmp_path: Path) -> None:
    workdir = tmp_path
    views = 2
    expected = ["000000.jpg", "000001.jpg"]
    weights_sha = "weights-sha"
    repo_commit = "repo-commit"

    class FakeInferContext:
        def __init__(self) -> None:
            self.workdir = workdir
            self.attempt = {"job_id": "mv-job"}
            self.infer_calls: list[list[str]] = []

        def run(self, label, argv, cwd, env, *, gpu=False):
            assert label == "mv-infer"
            self.infer_calls.append(list(argv))
            output = Path(argv[argv.index("--output") + 1])
            seed = int(argv[argv.index("--seed") + 1])
            output.write_bytes(b"PK\x03\x04" + f"geometry-{seed}".encode())
            output.with_suffix(".json").write_text(
                json.dumps(
                    {
                        "views": views,
                        "input_sources": expected,
                        "weights_sha256": weights_sha,
                        "repo_commit": repo_commit,
                        "seed": seed,
                    }
                ),
                encoding="utf-8",
            )
            return {"timed_out": False, "returncode": 0, "log": str(output)}

    args = (workdir / "vggt", views, workdir / "images.json", expected, weights_sha, repo_commit)
    old_algorithms = FakeInferContext()
    old_path = queue.ensure_npz(old_algorithms, *args, seed=42, infer_sha256="infer-old")
    assert old_algorithms.attempt.get("reused_npz") is None

    new_algorithms = FakeInferContext()
    new_path = queue.ensure_npz(new_algorithms, *args, seed=42, infer_sha256="infer-new")
    assert new_algorithms.attempt.get("reused_npz") is None
    assert new_algorithms.infer_calls
    assert new_path != old_path
    assert new_path.read_bytes().endswith(b"geometry-42")
    assert old_path.read_bytes().endswith(b"geometry-42")


def test_invalid_mv_retries_only_when_algorithm_identity_changes() -> None:
    old_algorithm = {
        "infer": "infer-same",
        "exporter": "exporter-old",
        "experiment": "experiment-same",
    }
    new_algorithm = {
        "infer": "infer-same",
        "exporter": "exporter-new",
        "experiment": "experiment-same",
    }
    state = queue.new_state()
    queue.set_leg(state, "gk-smoke", 12, "mv", "failed")
    queue.append_attempt(
        state,
        "gk-smoke",
        12,
        "mv",
        {
            "status": "failed",
            "algorithm": old_algorithm,
            "validation_invalid": True,
            "error": "MV run is incomplete: validation coverage 0.0 != 1.0",
        },
    )
    queue.recover_state(state, old_algorithm)
    assert queue.leg_status(state, "gk-smoke", 12, "mv") == "failed"
    queue.recover_state(state, new_algorithm)
    assert queue.leg_status(state, "gk-smoke", 12, "mv") == "pending"

    queue.set_leg(state, "gk-smoke", 12, "mv", "failed")
    queue.append_attempt(
        state,
        "gk-smoke",
        12,
        "mv",
        {
            "status": "failed",
            "algorithm": new_algorithm,
            "validation_invalid": True,
            "error": "MV run is incomplete: validation coverage 0.0 != 1.0",
        },
    )
    queue.recover_state(state, new_algorithm)
    assert queue.leg_status(state, "gk-smoke", 12, "mv") == "failed"

    legacy = queue.new_state()
    queue.set_leg(legacy, "gk-smoke", 12, "mv", "failed")
    queue.append_attempt(
        legacy,
        "gk-smoke",
        12,
        "mv",
        {"status": "failed", "error": "MV run is incomplete: validation coverage 0.0 != 1.0"},
    )
    queue.recover_state(legacy, new_algorithm)
    assert queue.leg_status(legacy, "gk-smoke", 12, "mv") == "pending"


def test_blocked_vggt_normalizes_mv_and_prevents_schedule() -> None:
    state = queue.new_state()
    state["objectives"]["gk-smoke"] = {"views": 8}
    queue.set_leg(state, "gk-smoke", 8, "vggt", "blocked_8", error="degraded empty_sparse")
    queue.set_leg(state, "gk-smoke", 8, "mv", "pending")
    notes = queue.recover_state(state)
    assert notes
    mv = queue.leg_record(state, "gk-smoke", 8, "mv")
    assert mv["status"] == "blocked_8"
    assert "no valid geometry baseline" in mv["reason"]
    assert mv["paired_vggt_status"] == "blocked_8"

    objective = queue.OBJECTIVE_BY_ID["gk-smoke"]
    selection = queue.select_action([objective], state, readiness(mv=True), queue.Budget(10 * 3600))
    assert selection.action is None
    assert any("gk-smoke" in reason for reason in selection.blocked)

    ready = queue.new_state()
    ready["objectives"]["gk-smoke"] = {"views": 8}
    queue.set_leg(ready, "gk-smoke", 8, "vggt", "complete", run_dir="/runs/vggt")
    queue.set_leg(ready, "gk-smoke", 8, "mv", "pending")
    selection = queue.select_action([objective], ready, readiness(mv=True), queue.Budget(10 * 3600))
    assert selection.action is not None
    assert selection.action.leg == "mv"
    assert selection.action.views == 8


def test_invalid_mv_run_from_old_algorithm_identity_does_not_block(tmp_path: Path) -> None:
    old_algorithm = {
        "infer": "infer-same",
        "exporter": "exporter-old",
        "experiment": "experiment-same",
    }
    new_algorithm = {
        "infer": "infer-same",
        "exporter": "exporter-new",
        "experiment": "experiment-same",
    }
    run = write_run(
        tmp_path / "runs" / "golden-kitchen-mv-12-100",
        steps=100,
        views=12,
        weights_sha=queue.MV_WEIGHTS_SHA256,
        validation_rate=0.0,
    )
    (run / "mv-provenance.json").write_text(
        json.dumps(
            {
                "infer_sha256": old_algorithm["infer"],
                "exporter_sha256": old_algorithm["exporter"],
                "experiment_sha256": old_algorithm["experiment"],
            }
        ),
        encoding="utf-8",
    )
    state = queue.new_state()
    assert queue.detect_blocked_runs(tmp_path, state, new_algorithm) == []
    assert queue.leg_status(state, "gk-smoke", 12, "mv") == "pending"

    state = queue.new_state()
    blocked = queue.detect_blocked_runs(tmp_path, state, old_algorithm)
    assert str(run) in blocked
    assert queue.leg_status(state, "gk-smoke", 12, "mv") == "blocked_12"
    assert queue.objective_views(state, "gk-smoke") == 8
