"""Plan, run and summarize the A100 large-dataset study.

The study reuses the frozen ETH3D low-res many-view subsets (``delivery_area``,
``playground``, ``terrains``, ``forest``) and drives ``supervise_route_experiments.py
--locked`` under an exclusive lock on ``<delivery>/.gpu.lock``. The A100 host has no
production worker, so the worker-owning path of the supervisor is never used.

Configuration is read from the environment:

  RESCENE_ROOT               staged source checkout (default: cwd)
  RESCENE_DATA_ROOT          data volume (default: /root/autodl-tmp/rescene)
  RESCENE_DELIVERY_ROOT      delivery root for runs/plans/summaries
  RESCENE_EXPERIMENT_ARCHIVE experiment archive
  RESCENE_ARCHIVE_LOCAL=1    allow an archive that is not a shared mount
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

SCENES = ("delivery_area", "playground", "terrains", "forest")
DEV_SCENES = ("delivery_area", "playground")
HOLDOUT_SCENES = ("terrains", "forest")
DATASET = "eth3d-lowres-manyview"
BATCH = "a100-large-v1"
ROUTE_BOUNDS = {"fast": 2400, "balanced": 5400, "quality": 25_000}

# (scene, profile, subset size) for the 14 baseline trials.
BASELINES = (
    ("delivery_area", "fast", 80),
    ("delivery_area", "balanced", 80),
    ("delivery_area", "quality", 160),
    ("delivery_area", "quality", 250),
    ("playground", "fast", 80),
    ("playground", "balanced", 80),
    ("playground", "quality", 160),
    ("playground", "quality", 250),
    ("terrains", "fast", 80),
    ("terrains", "balanced", 80),
    ("terrains", "quality", 250),
    ("forest", "fast", 80),
    ("forest", "balanced", 80),
    ("forest", "quality", 250),
)

QUALITY_OVERRIDES = {"colmap_mvs_iterations": 3}

# Candidate label -> (profile, subset size, scenes, overrides, gate limits).
CANDIDATES = {
    "fast-depth15": {
        "profile": "fast",
        "size": 80,
        "scenes": DEV_SCENES,
        "overrides": {"vggt_depth_confidence": 1.5},
        "psnr": 0.15,
        "seconds_ratio": 0.85,
    },
    "balanced-track64k": {
        "profile": "balanced",
        "size": 80,
        "scenes": DEV_SCENES,
        "overrides": {"vggt_track_observation_limit": 65_536},
        "psnr": 0.20,
        "seconds_ratio": 0.85,
        "ba_ratio": 0.90,
    },
    "quality-global": {
        "profile": "quality",
        "size": 250,
        "scenes": DEV_SCENES,
        "overrides": {"colmap_mapper": "global", "colmap_mvs_iterations": 3},
        "psnr": 0.15,
        "seconds_ratio": 0.90,
        "mapping_ratio": 0.80,
    },
}
SSIM_LIMIT = 0.01
LPIPS_LIMIT = 0.01
REGISTRATION_LIMIT = 0.01
F1_LIMIT = 0.005
GPU_LIMIT_MIB = 37 * 1024  # whole-trial process-tree peak, in MiB


def root() -> Path:
    return Path(os.environ.get("RESCENE_ROOT", Path.cwd())).resolve()


def data_root() -> Path:
    return Path(os.environ.get("RESCENE_DATA_ROOT", "/root/autodl-tmp/rescene"))


def runs_root() -> Path:
    return Path(os.environ.get("RESCENE_DELIVERY_ROOT", data_root() / "delivery-v4"))


def archive_root() -> Path:
    value = os.environ.get("RESCENE_EXPERIMENT_ARCHIVE")
    return Path(value) if value else runs_root() / "archive"


def ready_root() -> Path:
    return data_root() / "eth3d" / "ready"


def reference_root() -> Path:
    return data_root() / "eth3d" / "reference"


def evaluator_path() -> Path:
    return root() / "third_party" / "multi-view-evaluation" / "build" / "ETH3DMultiViewEvaluation"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def environment_lock() -> tuple[str, str]:
    """Return the archive environment-lock path and its digest, requiring it to exist."""
    path = archive_root() / "environment-lock.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing environment lock; run --write-environment-lock first: {path}")
    return str(path), sha256_file(path)


def write_environment_lock() -> None:
    sys.path.insert(0, str(root() / "src"))
    from rescene.pipeline import _environment

    path = archive_root() / "environment-lock.json"
    payload = _environment(root(), rehash=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    digest = sha256_file(path)
    print(
        json.dumps(
            {"environment_lock": str(path), "sha256": digest, "source_tree_sha256": payload["source_tree_sha256"]}
        )
    )


def subset_manifest(scene: str, size: int) -> dict:
    """Return the frozen subset entry for one scene and frame budget."""
    subsets = frozen(scene).get("subsets") or {}
    entry = subsets.get(str(size))
    if not isinstance(entry, dict):
        raise FileNotFoundError(f"{ready_root() / scene} has no frozen {size}-frame subset")
    validation = (entry.get("validation") or {}).get("sources")
    if not isinstance(validation, list) or len(validation) != 8:
        raise ValueError(f"{scene}/{size} must freeze exactly eight validation views")
    return entry


def frozen(scene: str) -> dict:
    path = ready_root() / scene / "frozen.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing frozen subset metadata: {path}")
    return read_json(path)


def baseline_id(scene: str, profile: str, size: int) -> str:
    return f"{scene}-{profile}-baseline-{size}"


def candidate_id(scene: str, label: str, size: int) -> str:
    return f"{scene}-{label}-{size}"


def trial_name(candidate: str, seed: int) -> str:
    return candidate if seed == 42 else f"{candidate}-s{seed}"


def build_spec(
    scene: str,
    profile: str,
    size: int,
    *,
    candidate: str,
    stage: str,
    route: str,
    purpose: str,
    seed: int = 42,
    overrides: dict | None = None,
    matching_db: Path | None = None,
    allow_missing: bool = True,
    keep_artifacts: bool = False,
    baseline: str | None = None,
) -> dict:
    manifest = subset_manifest(scene, size)
    directory = ready_root() / scene / str(size)
    if not directory.is_dir():
        raise FileNotFoundError(f"Missing frozen subset directory: {directory}")
    if len(manifest["validation"]["sources"]) != 8:
        raise ValueError(f"{scene}/{size} must freeze exactly eight validation views")
    lock, lock_sha = environment_lock()
    group = {"batch": BATCH, "route": profile, "stage": stage, "candidate": route, "profile": profile}
    if baseline:
        group["baseline"] = baseline
    spec = {
        "dataset": DATASET,
        "scene": str(directory),
        "scene_id": scene,
        "size": size,
        "profile": profile,
        "frame_limit": size,
        "candidate_id": candidate,
        "selected_sources": manifest["selected_sources"],
        "source_sha256": manifest["source_sha256"],
        "validation": manifest["validation"],
        "seed": seed,
        "group": group,
        "purpose": purpose,
        "overrides": dict(overrides or (QUALITY_OVERRIDES if profile == "quality" else {})),
        "environment_lock": lock,
        "environment_lock_sha256": lock_sha,
        "keep_artifacts": keep_artifacts,
        "allow_missing_validation": allow_missing,
    }
    if matching_db is not None:
        spec["matching_db"] = str(matching_db)
        spec["matching_db_sha256"] = sha256_file(matching_db)
    return spec


def trial_entry(name: str, spec: dict, spec_path: Path, profile: str) -> dict:
    return {
        "name": name,
        "profile": profile,
        "repeat": 1,
        "spec": str(spec_path),
        "expected_write_bytes": 5 * 1024**3,
        "wall_estimate_seconds": {"fast": 600, "balanced": 1200, "quality": 3600}[profile],
    }


def write_plan(stage: str, entries: list[tuple[str, dict, str]]) -> Path:
    directory = runs_root() / "specs" / f"{BATCH}-{stage}"
    plan = []
    for name, spec, profile in entries:
        path = directory / f"{name}.json"
        atomic_json(path, spec)
        plan.append(trial_entry(name, spec, path, profile))
    plan_path = runs_root() / "plans" / f"{stage}.json"
    atomic_json(plan_path, plan)
    print(json.dumps({"plan": str(plan_path), "trials": [trial["name"] for trial in plan]}, indent=2))
    return plan_path


def plan_baselines(seed: int = 42) -> Path:
    entries = []
    for scene, profile, size in BASELINES:
        name = baseline_id(scene, profile, size)
        spec = build_spec(
            scene,
            profile,
            size,
            candidate=name,
            route="quality" if profile == "quality" else profile,
            stage="baseline",
            purpose=f"A100 {size}-frame {profile} baseline",
            seed=seed,
        )
        entries.append((name, spec, profile))
    return write_plan("baselines", entries)


def baseline_run(scene: str, size: int = 250) -> Path:
    return runs_root() / "runs" / baseline_id(scene, "quality", size)


def prepare_matching_db(scene: str, size: int) -> Path:
    """Copy the frozen QUALITY baseline matching database for reuse by a candidate."""
    source = baseline_run(scene, size) / "database.db"
    validation = baseline_run(scene, size) / "trial_validation.json"
    if not source.is_file():
        raise FileNotFoundError(f"Baseline matching database is missing: {source}")
    if Path(str(source) + "-wal").exists():
        raise ValueError(f"Baseline matching database still has a WAL file: {source}")
    if not validation.is_file() or read_json(validation).get("valid") is not True:
        raise ValueError(f"Baseline trial is not valid: {validation}")
    target = archive_root() / "matching" / f"{scene}-{size}.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and sha256_file(target) == sha256_file(source):
        return target
    temporary = target.with_suffix(".db.tmp")
    temporary.write_bytes(source.read_bytes())
    os.replace(temporary, target)
    if sha256_file(target) != sha256_file(source):
        raise ValueError(f"Matching database copy failed verification: {target}")
    return target


def plan_candidates(seed: int = 42) -> Path:
    entries = []
    for route, settings in CANDIDATES.items():
        profile = settings["profile"]
        size = settings["size"]
        for scene in settings["scenes"]:
            name = candidate_id(scene, route, size)
            try:
                matching = prepare_matching_db(scene, size) if route == "quality-global" else None
            except (FileNotFoundError, ValueError) as error:
                print(json.dumps({"candidate": route, "scene": scene, "skipped": str(error)}), flush=True)
                continue
            spec = build_spec(
                scene,
                profile,
                size,
                candidate=name,
                route=route,
                stage="candidate",
                purpose=f"A100 {route} candidate against the {size}-frame {profile} baseline",
                seed=seed,
                overrides=settings["overrides"],
                matching_db=matching,
                baseline=baseline_id(scene, profile, size),
            )
            entries.append((name, spec, profile))
    return write_plan("candidates", entries)


def plan_confirm() -> Path:
    """Plan seeds and holdouts for candidates that pass every screening gate."""
    summary_path = runs_root() / "summary-candidate.json"
    if not summary_path.is_file():
        raise FileNotFoundError(f"Run --summarize --stage candidate first: {summary_path}")
    promotion = read_json(summary_path).get("promotion") or {}
    passing = [route for route, passed in promotion.items() if passed]
    if not passing:
        raise SystemExit("No candidate passed its gates; confirmation runs are not planned")
    entries = []
    for route in sorted(passing):
        settings = CANDIDATES[route]
        profile, size = settings["profile"], settings["size"]
        plan = [(scene, seed, True) for scene in DEV_SCENES for seed in (43, 44)]
        plan += [(scene, 42, False) for scene in HOLDOUT_SCENES]
        for scene, seed, dev in plan:
            name = trial_name(candidate_id(scene, route, size), seed)
            matching = prepare_matching_db(scene, size) if route == "quality-global" else None
            spec = build_spec(
                scene,
                profile,
                size,
                candidate=name,
                route=route,
                stage="confirm",
                purpose=f"A100 {route} confirmation ({'dev' if dev else 'holdout'}) seed {seed}",
                seed=seed,
                overrides=settings["overrides"],
                matching_db=matching,
                allow_missing=False,
                keep_artifacts=True,
                baseline=baseline_id(scene, profile, size),
            )
            entries.append((name, spec, profile))
    return write_plan("confirm", entries)


def check_data() -> None:
    failures = []
    sizes: dict[str, set[int]] = {}
    for scene, _, size in BASELINES:
        sizes.setdefault(scene, set()).add(size)
    for scene, wanted in sorted(sizes.items()):
        for size in sorted(wanted):
            manifest = subset_manifest(scene, size)
            directory = ready_root() / scene / str(size)
            images = sorted(path for path in directory.glob("*.png"))
            if not images:
                failures.append(f"{scene}/{size}: no images in {directory}")
                continue
            actual = {path.name: sha256_file(path) for path in images}
            if actual != manifest["source_sha256"]:
                missing = sorted(set(manifest["source_sha256"]) - set(actual))
                extra = sorted(set(actual) - set(manifest["source_sha256"]))
                changed = sorted(
                    name
                    for name in set(actual) & set(manifest["source_sha256"])
                    if actual[name] != manifest["source_sha256"][name]
                )
                failures.append(f"{scene}/{size}: {len(missing)} missing, {len(extra)} extra, {len(changed)} changed")
                continue
            if len(manifest["selected_sources"]) != len(manifest["source_sha256"]):
                failures.append(f"{scene}/{size}: selected_sources does not cover every source")
            print(json.dumps({"subset": f"{scene}/{size}", "images": len(images), "verified": True}))
    warnings = []
    for scene in SCENES:
        model = reference_root() / scene / "rig_calibration_undistorted"
        for name in ("cameras.txt", "images.txt"):
            if not (model / name).is_file():
                warnings.append(f"{scene}: missing reference {model / name}")
        scan = reference_root() / scene / "rig_scan_eval" / "scan_alignment.mlp"
        if not scan.is_file():
            warnings.append(f"{scene}: missing ground truth {scan}")
        if not frozen(scene).get("selected_source_origins"):
            warnings.append(f"{scene}: frozen.json has no selected_source_origins")
    if not evaluator_path().is_file():
        warnings.append(f"missing official evaluator: {evaluator_path()}")
    for warning in warnings:
        print(json.dumps({"warning": warning}))
    if failures:
        raise SystemExit("Data check failed:\n" + "\n".join(f"  - {item}" for item in failures))
    print(
        json.dumps(
            {
                "data": "ok",
                "reference_complete": not warnings,
                "evaluator": str(evaluator_path()),
            }
        )
    )


def preflight(plans: list[Path]) -> None:
    failures = []
    for plan_path in plans:
        for trial in read_json_dict(plan_path):
            command = [
                sys.executable,
                str(root() / "scripts" / "route_experiments_v3.py"),
                trial["spec"],
                "--preflight",
            ]
            completed = subprocess.run(command, cwd=root(), capture_output=True, text=True, check=False)
            status = "ok" if completed.returncode == 0 else "failed"
            print(json.dumps({"spec": Path(trial["spec"]).name, "status": status}))
            if completed.returncode != 0:
                failures.append({"spec": Path(trial["spec"]).name, "error": completed.stderr.strip()[-2000:]})
    if failures:
        raise SystemExit("Preflight failed:\n" + json.dumps(failures, indent=2))
    print(json.dumps({"preflight": "ok"}))


def read_json_dict(path: Path) -> list[dict]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        value = value.get("trials")
    if not isinstance(value, list):
        raise ValueError(f"Plan must be a list of trials: {path}")
    return value


def run_plan(plan_path: Path, deadline_hours: float) -> int:
    import fcntl

    deadline = int(time.time() + deadline_hours * 3600)
    lock_path = runs_root() / ".gpu.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-u",
        str(root() / "scripts" / "supervise_route_experiments.py"),
        str(plan_path),
        "--locked",
        "--deadline-epoch",
        str(deadline),
    ]
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        print(json.dumps({"command": command, "deadline_epoch": deadline}), flush=True)
        return subprocess.run(command, cwd=root(), env=os.environ.copy(), check=False).returncode


def run_directory(name: str) -> Path:
    return runs_root() / "runs" / name


def plan_trials(stage: str) -> list[dict]:
    """Read one combined plan, or the per-scene plans the orchestrator writes."""
    files = {"baseline": "baselines", "candidate": "candidates", "confirm": "confirm"}
    directory = runs_root() / "plans"
    primary = directory / f"{files[stage]}.json"
    if primary.is_file():
        return read_json_dict(primary)
    trials: list[dict] = []
    seen: set[str] = set()
    for path in sorted(directory.glob(f"*-{files[stage]}.json")):
        for trial in read_json_dict(path):
            name = trial.get("name")
            if name and name not in seen:
                seen.add(name)
                trials.append(trial)
    return trials


def evaluate(stage: str) -> None:
    for trial in plan_trials(stage):
        name = trial["name"]
        run = run_directory(name)
        if not (run / "metrics.json").is_file():
            print(json.dumps({"run": name, "evaluation": "skipped", "reason": "no metrics"}))
            continue
        if not (run / "trial_validation.json").is_file():
            print(json.dumps({"run": name, "evaluation": "skipped", "reason": "not validated"}))
            continue
        profile = read_json(run / "benchmark.json").get("group", {}).get("profile")
        command = [
            sys.executable,
            str(root() / "scripts" / "evaluate_large_study.py"),
            "--run",
            str(run),
            "--reference",
            str(reference_root()),
            "--frozen-root",
            str(ready_root()),
            "--evaluator",
            str(evaluator_path()),
            "--output",
            str(run / "evaluation" / "official.json"),
        ]
        if profile != "quality":
            command.append("--pose-only")
        completed = subprocess.run(command, cwd=root(), capture_output=True, text=True, check=False)
        print(
            json.dumps(
                {
                    "run": name,
                    "status": "ok" if completed.returncode == 0 else "failed",
                    "error": None if completed.returncode == 0 else completed.stderr.strip()[-2000:],
                }
            ),
            flush=True,
        )


def run_record(name: str) -> dict:
    run = run_directory(name)
    record: dict = {"run": name, "run_dir": str(run)}
    for key, relative in (
        ("metrics", "metrics.json"),
        ("validation", "trial_validation.json"),
        ("phases", "colmap-phases.json"),
        ("official", "evaluation/official.json"),
        ("failure", "trial_failure.json"),
    ):
        path = run / relative
        record[key] = read_json(path) if path.is_file() else None
    resources = runs_root() / "resources" / f"{name}.json"
    record["resources"] = read_json(resources) if resources.is_file() else None
    metrics, official = record.get("metrics"), record.get("official")
    if isinstance(metrics, dict) and isinstance(official, dict) and metrics.get("point_fscore") is None:
        score = official.get("point_fscore")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            merged = dict(metrics)
            merged["point_fscore"] = score
            merged.setdefault("point_metric_method", official.get("point_metric_method"))
            record["metrics"] = merged
    return record


def metric(record: dict, key: str):
    metrics = record.get("metrics") or {}
    value = metrics.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _positive_mib(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def resource_peak_mib(record: dict):
    """Whole-trial process-tree peak recorded by the supervisor, in MiB."""
    resources = record.get("resources")
    if not isinstance(resources, dict):
        return None
    peaks = [_positive_mib(resources.get("peak_owned_gpu_mib_sampled"))]
    phases = resources.get("phase_gpu")
    if isinstance(phases, dict):
        for phase in phases.values():
            if isinstance(phase, dict):
                peaks.append(_positive_mib(phase.get("peak_owned_mib")))
    measured = [peak for peak in peaks if peak is not None]
    return max(measured) if measured else None


def peak_mib(record: dict):
    """Whole-trial process-tree peak in MiB, covering geometry and training.

    The supervisor's ``peak_owned_gpu_mib_sampled`` (or the maximum phase
    peak when that scalar is absent) is the only evidence that the whole
    trial stayed under the limit: it samples the trial's owned process tree,
    including VGGT during geometry. ``peak_vram_mb`` covers only the gsplat
    trainer, so it may raise the recorded peak but may never substitute for
    a missing supervisor record.
    """
    measured = resource_peak_mib(record)
    if measured is None:
        return None
    trainer = metric(record, "peak_vram_mb")
    if trainer is not None:
        measured = max(measured, trainer)
    return round(measured)


def geometry_peak_mib(record: dict):
    resources = record.get("resources")
    if not isinstance(resources, dict):
        return None
    phases = resources.get("phase_gpu")
    if not isinstance(phases, dict):
        return None
    phase = phases.get("geometry")
    if not isinstance(phase, dict):
        return None
    peak = _positive_mib(phase.get("peak_owned_mib"))
    return round(peak) if peak is not None else None


def phase_seconds(record: dict, key: str):
    phases = record.get("phases") or {}
    value = phases.get(key)
    return float(value) if isinstance(value, (int, float)) else None


def gate(route: str, base: dict, candidate: dict) -> dict:
    """Compare a candidate with its baseline and report every failed gate.

    The 37 GiB memory gate uses the supervisor's whole-trial process-tree peak,
    not the gsplat trainer-only ``peak_vram_mb``; a missing supervisor peak
    fails closed.
    """
    settings = CANDIDATES[route]
    failures: list[str] = []
    if (candidate.get("validation") or {}).get("valid") is not True:
        return {"passed": False, "failures": ["candidate_unusable"]}
    if (base.get("validation") or {}).get("valid") is not True:
        return {"passed": False, "failures": ["baseline_unusable"]}
    for key, sign, limit in (("psnr", -1, settings["psnr"]), ("ssim", -1, SSIM_LIMIT), ("lpips", 1, LPIPS_LIMIT)):
        base_value, candidate_value = metric(base, key), metric(candidate, key)
        if base_value is None or candidate_value is None:
            failures.append(f"{key}_missing")
        elif sign * (candidate_value - base_value) > limit + 1e-10:
            failures.append(key)
    base_rate, candidate_rate = metric(base, "registration_rate"), metric(candidate, "registration_rate")
    if base_rate is None or candidate_rate is None or candidate_rate < base_rate - REGISTRATION_LIMIT - 1e-10:
        failures.append("registration")
    peak = peak_mib(candidate)
    if peak is None:
        failures.append("gpu_headroom_missing")
    elif peak > GPU_LIMIT_MIB:
        failures.append("gpu_headroom")
    base_seconds, candidate_seconds = metric(base, "total_seconds"), metric(candidate, "total_seconds")
    ratio = (
        1.0
        if (base_seconds, candidate_seconds) == (None, None)
        else (candidate_seconds / base_seconds if base_seconds else None)
    )
    if ratio is None:
        failures.append("total_seconds_missing")
    elif ratio > settings["seconds_ratio"] + 1e-10:
        base_peak, candidate_peak = geometry_peak_mib(base), geometry_peak_mib(candidate)
        if not (
            "ba_ratio" in settings
            and base_peak
            and candidate_peak
            and candidate_peak / base_peak <= settings["ba_ratio"] + 1e-10
        ):
            failures.append("total_seconds")
    if "mapping_ratio" in settings:
        base_mapping, candidate_mapping = (
            phase_seconds(base, "mapping_seconds"),
            phase_seconds(candidate, "mapping_seconds"),
        )
        if base_mapping is None or candidate_mapping is None:
            failures.append("mapping_seconds_missing")
        elif candidate_mapping / base_mapping > settings["mapping_ratio"] + 1e-10:
            failures.append("mapping_seconds")
    base_f1, candidate_f1 = metric(base, "point_fscore"), metric(candidate, "point_fscore")
    notes: list[str] = []
    if base_f1 is not None and candidate_f1 is not None:
        if candidate_f1 < base_f1 - F1_LIMIT - 1e-10:
            failures.append("point_fscore")
    else:
        notes.append("point_fscore unavailable; promotion relies on photometric, registration and timing gates")
    return {
        "passed": not failures,
        "failures": failures,
        "notes": notes,
        "psnr_delta": None
        if metric(candidate, "psnr") is None or metric(base, "psnr") is None
        else round(metric(candidate, "psnr") - metric(base, "psnr"), 4),
        "total_seconds_ratio": None if ratio is None else round(ratio, 4),
    }


def summarize(stage: str) -> None:
    trials = plan_trials(stage)
    records = []
    for trial in trials:
        spec = read_json(Path(trial["spec"]))
        record = run_record(trial["name"])
        record["spec"] = {
            "profile": spec["profile"],
            "candidate_id": spec["candidate_id"],
            "scene_id": spec["scene_id"],
            "size": spec["size"],
            "seed": spec.get("seed"),
            "overrides": spec.get("overrides"),
            "group": spec.get("group"),
        }
        records.append(record)
    summary: dict = {"schema_version": 1, "stage": stage, "batch": BATCH, "environment_lock": None, "runs": []}
    lock = archive_root() / "environment-lock.json"
    if lock.is_file():
        summary["environment_lock"] = {"path": str(lock), "sha256": sha256_file(lock)}
    for record in records:
        summary["runs"].append(
            {
                "run": record["run"],
                "spec": record["spec"],
                "valid": (record.get("validation") or {}).get("valid"),
                "psnr": metric(record, "psnr"),
                "ssim": metric(record, "ssim"),
                "lpips": metric(record, "lpips"),
                "registration_rate": metric(record, "registration_rate"),
                "validation_registration_rate": metric(record, "validation_registration_rate"),
                "total_seconds": metric(record, "total_seconds"),
                "mapping_seconds": phase_seconds(record, "mapping_seconds"),
                "peak_mib": peak_mib(record),
                "point_fscore": metric(record, "point_fscore"),
                "point_metric_method": (record.get("metrics") or {}).get("point_metric_method"),
                "failure": record.get("failure"),
            }
        )
    if stage == "candidate":
        by_name = {}
        for record in records:
            group = record["spec"]["group"]
            by_name[(group.get("candidate"), group["baseline"], group["route"])] = record
        gates = []
        for route, settings in CANDIDATES.items():
            for scene in settings["scenes"]:
                base_id = baseline_id(scene, settings["profile"], settings["size"])
                base = run_record(base_id)
                candidate = by_name.get((route, base_id, settings["profile"]))
                if candidate is None:
                    gates.append({"candidate": route, "scene": scene, "passed": False, "failures": ["not_run"]})
                    continue
                verdict = gate(route, base, candidate)
                gates.append({"candidate": route, "scene": scene, "baseline": base_id, **verdict})
        summary["gates"] = gates
        for route in CANDIDATES:
            rows = [row for row in gates if row["candidate"] == route]
            summary.setdefault("promotion", {})[route] = bool(rows) and all(row["passed"] for row in rows)
    atomic_json(runs_root() / f"summary-{stage}.json", summary)
    (runs_root() / f"summary-{stage}.md").write_text(render_markdown(summary), encoding="utf-8")
    print(render_markdown(summary))


def cell(value, digits: int = 3) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    return f"{value:.{digits}f}"


def render_markdown(summary: dict) -> str:
    lines = [f"# A100 study summary — {summary['stage']}", ""]
    if summary.get("environment_lock"):
        lines += [f"Environment lock SHA-256: `{summary['environment_lock']['sha256']}`", ""]
    lines += [
        "| run | valid | PSNR | SSIM | LPIPS | registered | val registered | total s | mapping s | trial peak MiB | F1 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary["runs"]:
        lines.append(
            "| {run} | {valid} | {psnr} | {ssim} | {lpips} | {reg} | {vreg} | {total} | {mapping} | {peak} | {f1} |".format(
                run=row["run"],
                valid=cell(row["valid"]),
                psnr=cell(row["psnr"]),
                ssim=cell(row["ssim"]),
                lpips=cell(row["lpips"]),
                reg=cell(row["registration_rate"]),
                vreg=cell(row["validation_registration_rate"]),
                total=cell(row["total_seconds"], 1),
                mapping=cell(row["mapping_seconds"], 1),
                peak=cell(row["peak_mib"]),
                f1=cell(row["point_fscore"]),
            )
        )
    failures = [row for row in summary["runs"] if row["valid"] is not True or row["failure"]]
    if failures:
        lines += ["", "## Failures", ""]
        for row in failures:
            lines.append(f"- `{row['run']}`: valid={cell(row['valid'])} failure={json.dumps(row['failure'])}")
    if "gates" in summary:
        lines += [
            "",
            "## Candidate gates",
            "",
            "| candidate | scene | passed | failures | notes | PSNR delta | seconds ratio |",
            "|---|---|---|---|---|---:|---:|",
        ]
        for row in summary["gates"]:
            lines.append(
                "| {c} | {s} | {p} | {f} | {n} | {d} | {r} |".format(
                    c=row["candidate"],
                    s=row["scene"],
                    p=cell(row["passed"]),
                    f=", ".join(row["failures"]) or "—",
                    n=", ".join(row.get("notes") or []) or "—",
                    d=cell(row.get("psnr_delta")),
                    r=cell(row.get("total_seconds_ratio")),
                )
            )
        lines += ["", "## Promotion", ""]
        for route, passed in sorted(summary["promotion"].items()):
            lines.append(f"- `{route}`: {'passes every gate' if passed else 'fails at least one gate'}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-data", action="store_true")
    parser.add_argument("--write-environment-lock", action="store_true")
    parser.add_argument("--plan", choices=("baselines", "candidates", "confirm"))
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    parser.add_argument("--stage", choices=("baseline", "candidate", "confirm"))
    parser.add_argument("--deadline-hours", type=float, default=30.0)
    args = parser.parse_args()
    if args.write_environment_lock:
        write_environment_lock()
        return 0
    if args.check_data:
        check_data()
        return 0
    if args.plan:
        {"baselines": plan_baselines, "candidates": plan_candidates, "confirm": plan_confirm}[args.plan]()
        return 0
    if args.preflight:
        plans = [
            path
            for name in ("baselines", "candidates", "confirm")
            if (path := runs_root() / "plans" / f"{name}.json").is_file()
        ]
        preflight(plans)
        return 0
    if args.run:
        return run_plan(args.run, args.deadline_hours)
    if args.evaluate:
        evaluate(args.stage or "baseline")
        return 0
    if args.summarize:
        summarize(args.stage or "baseline")
        return 0
    parser.error("Choose one action")


if __name__ == "__main__":
    sys.exit(main())
