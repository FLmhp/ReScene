from __future__ import annotations

import errno
import gzip
import hashlib
import json
import mimetypes
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import traceback
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread

import imageio_ffmpeg
import oss2
from oss2.credentials import Credentials, CredentialsProvider
from PIL import Image

from rescene.job import read_input_error, worker_fast_geometry_backend
from rescene.metrics import final_ply_path
from rescene.preprocess import (
    IMAGE_SUFFIXES,
    VIDEO_SUFFIXES,
    InvalidInputManifest,
    relocate_selected_images,
    video_input_args,
)
from rescene_worker.logs import LogShipper

DEFAULT_DRAIN_FILE = "/root/autodl-tmp/rescene/state/drain"
PROC_ROOT = Path("/proc")

# Set by SIGTERM; attempts observe it through check_lease and unwind normally.
_shutdown = Event()


def _env_int(name: str, default: int, maximum: int | None = None) -> int:
    value = max(1, int(os.environ.get(name, str(default))))
    return min(value, maximum) if maximum is not None else value


def _read_gpu_budget(stage_slots: int) -> int | None:
    name = "RESCENE_WORKER_GPU_VRAM_BUDGET_MB"
    raw = os.environ.get(name, "").strip()
    if not raw and stage_slots == 1:
        return None
    try:
        budget = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be a positive integer (required for multiple GPU stage slots)") from error
    if budget <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return budget


@dataclass(frozen=True)
class WorkerConfig:
    api_url: str
    worker_id: str
    token: str
    work_root: Path
    poll_seconds: int = 5
    slots: int = 1
    gpu_stage_slots: int = 1
    gpu_vram_budget_mb: int | None = None


def load_config() -> WorkerConfig:
    worker_fast_geometry_backend()
    gpu_stage_slots = _env_int("RESCENE_WORKER_GPU_STAGE_SLOTS", 1)
    gpu_vram_budget_mb = _read_gpu_budget(gpu_stage_slots)
    token_file = Path(os.environ["RESCENE_WORKER_TOKEN_FILE"])
    return WorkerConfig(
        api_url=os.environ["RESCENE_API_URL"].rstrip("/"),
        worker_id=os.environ.get("RESCENE_WORKER_ID", "autodl-5090"),
        token=token_file.read_text(encoding="utf-8").strip(),
        work_root=Path(os.environ.get("RESCENE_WORK_ROOT", "/root/autodl-tmp/rescene/jobs")).resolve(),
        poll_seconds=int(os.environ.get("RESCENE_WORKER_POLL_SECONDS", "5")),
        slots=_env_int("RESCENE_WORKER_SLOTS", 1, maximum=8),
        gpu_stage_slots=gpu_stage_slots,
        gpu_vram_budget_mb=gpu_vram_budget_mb,
    )


def gate_environment(config: WorkerConfig, gate_dir: Path) -> dict[str, str]:
    """Environment that lets every engine child share this worker's GPU gate."""
    environment = {
        "RESCENE_GPU_GATE_DIR": str(gate_dir),
        "RESCENE_GPU_GATE_SLOTS": str(config.gpu_stage_slots),
    }
    if config.gpu_vram_budget_mb is not None:
        environment["RESCENE_GPU_VRAM_BUDGET_MB"] = str(config.gpu_vram_budget_mb)
    return environment


class Api:
    def __init__(self, config: WorkerConfig, attempt: int | None = None) -> None:
        self.config = config
        self.attempt = attempt
        self.gpu = gpu_name()

    def post(self, path: str, payload: dict | None = None) -> dict:
        headers = {
            "Authorization": f"Bearer {self.config.token}",
            "Content-Type": "application/json",
            "X-Worker-Id": self.config.worker_id,
            "X-GPU-Name": self.gpu,
        }
        if self.attempt is not None:
            headers["X-Lease-Attempt"] = str(self.attempt)
        request = urllib.request.Request(
            f"{self.config.api_url}{path}",
            data=json.dumps(payload or {}).encode(),
            headers=headers,
            method="POST",
        )
        heartbeat = path.endswith("/heartbeat")
        attempts = 1 if heartbeat or path == "/v1/worker/lease" else 3
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(request, timeout=8 if heartbeat else 25) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as error:
                if error.code < 500 or attempt == attempts - 1:
                    raise
            except (OSError, json.JSONDecodeError) as error:
                if attempt == attempts - 1:
                    raise RuntimeError(f"Worker API request failed: {error}") from error
            time.sleep(2**attempt)
        raise AssertionError("Worker API retry loop exhausted")


_last_gpu_probe_warning: float | None = None
_gpu_probe_lock = Lock()
_engine_pids: set[int] = set()
_engine_pids_lock = Lock()


def warn_gpu_probe(message: str) -> None:
    global _last_gpu_probe_warning
    with _gpu_probe_lock:
        now = time.monotonic()
        if _last_gpu_probe_warning is not None and now - _last_gpu_probe_warning < 60:
            return
        _last_gpu_probe_warning = now
    print(f"worker GPU probe: {message}", file=sys.stderr, flush=True)


def gpu_name() -> str:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        warn_gpu_probe("device name timed out")
        return "unknown"
    return result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else "unknown"


@contextmanager
def track_engine_process(pid: int) -> Iterator[None]:
    """Expose an engine process group as ours to the foreign-compute probe."""
    with _engine_pids_lock:
        _engine_pids.add(pid)
    try:
        yield
    finally:
        with _engine_pids_lock:
            _engine_pids.discard(pid)


def own_engine_pids() -> set[int]:
    with _engine_pids_lock:
        return set(_engine_pids)


def _proc_stat(pid: int) -> tuple[int, int] | None:
    """Return (parent pid, process group) for a live process, if readable."""
    try:
        fields = (PROC_ROOT / str(pid) / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return int(fields[1]), int(fields[2])
    except (OSError, IndexError, ValueError):
        return None


def _pid_is_own(pid: int, engine_pids: set[int]) -> bool:
    """Whether a compute pid is an engine process or one of its descendants."""
    for _ in range(64):
        if pid in engine_pids:
            return True
        stat = _proc_stat(pid)
        if stat is None:
            return False
        parent, group = stat
        if group in engine_pids:
            return True
        if parent <= 1 or parent == pid:
            return False
        pid = parent
    return False


def gpu_has_compute_process() -> bool:
    """Whether a compute process outside this worker's attempts is using the GPU."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        warn_gpu_probe("compute process query timed out; skipping lease")
        return True
    if result.returncode != 0:
        warn_gpu_probe("compute process query failed; skipping lease")
        return True
    compute_pids: set[int] = set()
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            compute_pids.add(int(line))
        except ValueError:
            # Unknown output cannot be proven to belong to us.
            return True
    if not compute_pids:
        return False
    engine_pids = own_engine_pids()
    return any(not _pid_is_own(pid, engine_pids) for pid in compute_pids)


def try_lock(lock) -> bool:
    import fcntl

    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def unlock_file(lock) -> None:
    import fcntl

    fcntl.flock(lock, fcntl.LOCK_UN)


class GpuLock:
    """Hold RESCENE_ROOT/.gpu.lock exclusively while any attempt is active.

    External benchmark and reconstruction launchers take the same exclusive
    lock, so a shared lock is not enough. Concurrent attempts reuse one open
    file description and the last attempt releases it.
    """

    def __init__(self, root: Path) -> None:
        self.path = root / ".gpu.lock"
        self._mutex = Lock()
        self._file = None
        self._holders = 0

    def acquire(self) -> int | None:
        with self._mutex:
            if self._file is not None:
                self._holders += 1
                return self._file.fileno()
            lock = self.path.open("a", encoding="utf-8")
            try:
                if not try_lock(lock):
                    lock.close()
                    return None
            except BaseException:
                lock.close()
                raise
            self._file = lock
            self._holders = 1
            return lock.fileno()

    def release(self) -> None:
        with self._mutex:
            if self._holders == 0 or self._file is None:
                raise RuntimeError("GPU lock released without an active attempt")
            self._holders -= 1
            if self._holders:
                return
            lock, self._file = self._file, None
            try:
                unlock_file(lock)
            finally:
                lock.close()


class JobCredentials(CredentialsProvider):
    """Refresh the attempt-scoped STS credentials when OSS signs a request."""

    def __init__(self, api: Api, endpoint: str, initial: dict) -> None:
        self.api = api
        self.endpoint = endpoint
        self.grant = initial

    def get_credentials(self) -> Credentials:
        """Return a credential with enough time for the next OSS operation."""
        expires = datetime.fromisoformat(self.grant["expiration"])
        if (expires - datetime.now(UTC)).total_seconds() < 120:
            self.grant = self.api.post(f"{self.endpoint}/credentials")
        return Credentials(self.grant["access_key_id"], self.grant["access_key_secret"], self.grant["security_token"])


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class IncompleteCheckpoint(ValueError):
    """An archive lacks usable files required by the current engine."""


class UnsafeCheckpoint(RuntimeError):
    """An archive contains a member that could escape the job directory."""


class CheckpointTransferError(RuntimeError):
    """A checkpoint download failed without proving the archive is corrupt."""


class AssetTransferError(RuntimeError):
    """Downloaded bytes do not match the declared size/hash; retry the transfer."""


class AssetProbeError(RuntimeError):
    """The probe itself timed out or could not run; the media may still be valid."""


# Disk, permission, and quota failures are local infrastructure problems; retrying
# the same archive cannot fix them, so they never trigger a clean restart.
_UNCLEAN_OS_ERRORS = {errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EPERM, errno.EROFS}


def is_corrupt_checkpoint(error: BaseException) -> bool:
    """Whether a restore failure means the archive itself is unusable."""
    if isinstance(error, (IncompleteCheckpoint, UnsafeCheckpoint, tarfile.TarError, gzip.BadGzipFile, EOFError)):
        return True
    if isinstance(error, OSError):
        return error.errno not in _UNCLEAN_OS_ERRORS
    return False


def restore_archive(bucket: oss2.Bucket, key: str, job_dir: Path) -> None:
    archive = job_dir.parent / f"{job_dir.name}.resume.tar.gz"
    try:
        try:
            bucket.get_object_to_file(key, str(archive))
        except OSError as error:
            if error.errno in _UNCLEAN_OS_ERRORS:
                raise
            raise CheckpointTransferError(f"Checkpoint download failed: {key}") from error
        with tarfile.open(archive, "r:gz") as source:
            root = job_dir.resolve()
            for member in source.getmembers():
                if member.issym() or member.islnk() or member.isdev():
                    raise UnsafeCheckpoint(f"Unsafe archive member type: {member.name}")
                target = (job_dir / member.name).resolve()
                if target != root and root not in target.parents:
                    raise UnsafeCheckpoint(f"Unsafe archive member: {member.name}")
            source.extractall(job_dir)
    except BaseException:
        with suppress(OSError):
            archive.unlink(missing_ok=True)
        raise
    archive.unlink(missing_ok=True)
    if not (job_dir / "photometric_selection.json").is_file():
        raise IncompleteCheckpoint("Checkpoint has no photometric selection")
    if checkpoint_stage(key) in {"training", "export"} and not all(
        (job_dir / path).is_file() for path in ("photometric_split.json", "geometry_frames.json")
    ):
        raise IncompleteCheckpoint("Checkpoint has no training provenance")
    try:
        relocate_selected_images(job_dir)
    except FileNotFoundError as error:
        raise IncompleteCheckpoint("Checkpoint has no input manifest or selected image") from error
    except InvalidInputManifest as error:
        raise IncompleteCheckpoint("Checkpoint has an invalid input manifest") from error


# Resume consumes the fused cloud (and the optional mesh); the stereo, image,
# and sparse work trees are reproducible from the sparse model.
DENSE_CHECKPOINT_FILES = ("dense/fused.ply", "dense/meshed-poisson.ply")


def archive_stage(
    bucket: oss2.Bucket,
    job_dir: Path,
    output_prefix: str,
    stage: str,
    *,
    include_outputs: bool = True,
    key_name: str | None = None,
) -> str:
    archive = job_dir.parent / f"{job_dir.name}-{stage}.tar.gz"
    stage_files = {
        "preprocess": ("images", "input_manifest.json", "photometric_selection.json"),
        "geometry": ("sparse", "degradation.json", *DENSE_CHECKPOINT_FILES),
        "training": ("gsplat", "photometric_split.json", "geometry_frames.json"),
    }
    if stage not in stage_files:
        raise ValueError(f"Unsupported checkpoint stage: {stage}")
    included = {"config.json", "benchmark.json", "environment.json"}
    completed = []
    for name, paths in stage_files.items():
        included.update(paths)
        completed.append(name)
        if name == stage:
            break
    skipped = set() if include_outputs else {"gsplat"} if stage == "training" else set()
    with tarfile.open(archive, "w:gz", compresslevel=1) as target:
        for name in sorted(included - skipped):
            path = job_dir / name
            if path.exists():
                target.add(path, arcname=name)
        for name in completed:
            target.add(job_dir / "stages" / f"{name}.json", arcname=f"stages/{name}.json")
    key = f"{output_prefix}checkpoints/{key_name or stage}.tar.gz"
    try:
        oss2.resumable_upload(bucket, key, str(archive), multipart_threshold=64 * 1024**2, num_threads=1)
    finally:
        archive.unlink(missing_ok=True)
    return key


def stage_progress(stage: str, status: str) -> float:
    values = {"preprocess": 0.2, "geometry": 0.5, "training": 0.9, "export": 0.98}
    value = values.get(stage, 0.0)
    return value if status == "success" else max(0.0, value - 0.1)


CHECKPOINT_STAGES = ("preprocess", "geometry", "training", "export")


def checkpoint_stage(key: str) -> str | None:
    """Return the pipeline stage a checkpoint key carries, if it is ours."""
    name = str(key).rsplit("/", 1)[-1]
    if not name.endswith(".tar.gz"):
        return None
    stage = name[: -len(".tar.gz")].split("-", 1)[0]
    return stage if stage in CHECKPOINT_STAGES else None


def is_resumed_stage(job: dict, stage: str) -> bool:
    key = str(job.get("resume_artifact_key") or "")
    resumed = checkpoint_stage(key)
    if resumed is None:
        return False
    if CHECKPOINT_STAGES.index(resumed) > CHECKPOINT_STAGES.index(stage):
        return True
    # A degraded training checkpoint lacks the gsplat tree, so the successful
    # retry must upload a complete checkpoint and refresh the API stage row.
    return resumed == stage and key.endswith(f"/checkpoints/{stage}.tar.gz")


class JobCancelled(RuntimeError):
    """The user requested cancellation of this attempt."""


class LeaseLost(RuntimeError):
    """The Worker can no longer confirm ownership of this attempt."""


class InvalidInput(ValueError):
    """The downloaded assets cannot be used for reconstruction."""


@contextmanager
def lease_watch(api: Api, endpoint: str) -> Iterator[tuple[Event, Event]]:
    """Keep the lease alive while downloads, archives or uploads are running."""
    stop, cancelled, lost = Event(), Event(), Event()

    def heartbeat() -> None:
        last_contact = time.monotonic()
        while not stop.is_set():
            try:
                response = api.post(f"{endpoint}/heartbeat", {"progress": 0.0})
                last_contact = time.monotonic()
                if response.get("cancel_requested"):
                    cancelled.set()
            except (OSError, RuntimeError) as error:
                if getattr(error, "code", None) == 409 or time.monotonic() - last_contact >= 65:
                    lost.set()
                    return
            stop.wait(10)

    thread = Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield cancelled, lost
    finally:
        stop.set()
        thread.join(timeout=10)


def check_lease(events: tuple[Event, Event]) -> None:
    """Stop before publishing on cancellation, lease loss or worker shutdown."""
    if _shutdown.is_set():
        raise SystemExit
    cancelled, lost = events
    if lost.is_set():
        raise LeaseLost("Worker lease lost")
    if cancelled.is_set():
        raise JobCancelled("Cancelled by user")


def terminate_job_group(process: subprocess.Popen) -> None:
    """Terminate only the process group created for this job."""
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def degradation_for_stage(job_dir: Path, stage: str) -> dict | None:
    path = job_dir / "degradation.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) and value.get("stage") == stage else None


def monitor_job(
    api: Api,
    endpoint: str,
    job: dict,
    process: subprocess.Popen,
    job_dir: Path,
    bucket: oss2.Bucket,
    events: tuple[Event, Event],
) -> None:
    """Report stages and terminate the engine when ownership ends."""
    sent: dict[str, float] = {}
    while True:
        check_lease(events)
        finished = process.poll() is not None
        for stage in ("preprocess", "geometry", "training", "export"):
            state_path = job_dir / "stages" / f"{stage}.json"
            if not state_path.is_file():
                continue
            state = json.loads(state_path.read_text(encoding="utf-8"))
            modified = state_path.stat().st_mtime
            if state.get("status") == "success" and is_resumed_stage(job, stage):
                sent[stage] = modified
                continue
            if sent.get(stage) == modified:
                continue
            resume_key = None
            status = state.get("status")
            if status == "success" and stage != "export":
                resume_key = archive_stage(bucket, job_dir, job["output_prefix"], stage)
            elif status == "success" and stage == "export" and not finished:
                continue
            elif status == "failed" and stage == "training" and degradation_for_stage(job_dir, stage) is not None:
                # Persist the degradation decision even though training failed: the
                # next attempt must resume with the recorded fallback instead of
                # repeating the configuration that already ran out of memory. The
                # partial gsplat tree is excluded so the retry starts clean.
                resume_key = archive_stage(
                    bucket, job_dir, job["output_prefix"], stage, include_outputs=False, key_name=f"{stage}-degraded"
                )
            check_lease(events)
            message = state.get("error")
            if message is not None:
                message = str(message)[:2000]
            try:
                api.post(
                    f"{endpoint}/stage",
                    {
                        "stage": stage,
                        "status": state.get("status", "running"),
                        "progress": stage_progress(stage, str(state.get("status"))),
                        "message": message,
                        "metrics": {"duration_seconds": state.get("duration_seconds")},
                        "resume_artifact_key": resume_key,
                    },
                )
            except (urllib.error.HTTPError, OSError, RuntimeError) as error:
                print(
                    f"{job['job_id']} stage report failed: {type(error).__name__}",
                    file=sys.stderr,
                    flush=True,
                )
                events[0].wait(2)
                continue
            sent[stage] = modified
        if finished:
            return
        events[0].wait(2)


def artifacts(job_dir: Path, bucket: oss2.Bucket, output_prefix: str, check: Callable[[], None]) -> list[dict]:
    candidates: list[tuple[str, Path]] = []
    for kind, name in (("spz", "scene.spz"), ("metrics", "metrics.json"), ("report", "report.md")):
        path = job_dir / name
        if path.is_file():
            candidates.append((kind, path))
    candidates.append(("ply", final_ply_path(job_dir)))
    if len(candidates) != 4:
        raise RuntimeError("Job completed without all required deliverable artifacts")
    for kind, name in (("dense", "fused.ply"), ("mesh", "meshed-poisson.ply")):
        path = job_dir / "dense" / name
        if path.is_file() and path.stat().st_size:
            candidates.append((kind, path))
    result = []
    for kind, path in candidates:
        check()
        key = f"{output_prefix}artifacts/{kind}/{path.name}"
        oss2.resumable_upload(bucket, key, str(path), multipart_threshold=64 * 1024**2, num_threads=1)
        result.append(
            {
                "kind": kind,
                "object_key": key,
                "sha256": sha256_file(path),
                "size": path.stat().st_size,
                "content_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            }
        )
    manifest = job_dir / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "artifacts": result}, indent=2), encoding="utf-8")
    key = f"{output_prefix}artifacts/manifest/manifest.json"
    check()
    bucket.put_object_from_file(key, str(manifest), headers={"Content-Type": "application/json"})
    result.append(
        {
            "kind": "manifest",
            "object_key": key,
            "size": manifest.stat().st_size,
            "sha256": sha256_file(manifest),
            "content_type": "application/json",
        }
    )
    return result


def safe_cleanup(job_dir: Path, work_root: Path) -> None:
    resolved = job_dir.resolve()
    root = work_root.resolve()
    if resolved == root or root not in resolved.parents:
        raise RuntimeError(f"Refusing to clean unsafe path: {resolved}")
    shutil.rmtree(resolved)


def validate_asset(path: Path, size: int, sha256: str | None) -> Path:
    """Verify the downloaded bytes and check that the input can be decoded."""
    if path.stat().st_size != size or (sha256 and sha256_file(path) != sha256):
        raise AssetTransferError(f"Asset integrity check failed: {path.name}")
    try:
        if path.suffix in IMAGE_SUFFIXES:
            with Image.open(path) as image:
                expected = "PNG" if path.suffix == ".png" else "JPEG"
                # Camera and HDR output often wraps the JPEG bitstream in an MPO container.
                # Preprocessing re-encodes the first frame, so the container itself is fine.
                actual = "JPEG" if image.format == "MPO" else image.format
                if actual not in {"PNG", "JPEG"} or image.width * image.height > 64_000_000:
                    raise InvalidInput(f"Unexpected image format or dimensions: {path.name}")
                image.load()
            # WeChat can give the unmodified PNG bytes a temporary .jpg name.
            if actual != expected:
                path = path.rename(path.with_suffix(".png" if actual == "PNG" else ".jpg"))
        else:
            try:
                result = subprocess.run(
                    [
                        imageio_ffmpeg.get_ffmpeg_exe(),
                        "-nostdin",
                        "-v",
                        "error",
                        "-xerror",
                        *video_input_args(path),
                        "-map",
                        "0:v:0",
                        "-frames:v",
                        "1",
                        "-f",
                        "framehash",
                        "-",
                    ],
                    capture_output=True,
                    check=True,
                    timeout=45,
                )
            except (subprocess.TimeoutExpired, OSError) as error:
                raise AssetProbeError(f"Cannot probe asset: {path.name}") from error
            if not any(line and not line.startswith(b"#") for line in result.stdout.splitlines()):
                raise InvalidInput(f"No decodable video frame: {path.name}")
    except (OSError, ValueError, Image.DecompressionBombError, subprocess.SubprocessError) as error:
        raise InvalidInput(f"Cannot decode asset: {path.name}") from error
    return path


def download_inputs(
    bucket: oss2.Bucket,
    assets: list[dict],
    input_dir: Path,
    events: tuple[Event, Event],
) -> Path:
    """Download one video or a collision-free, deterministic set of images."""
    ordered = sorted(assets, key=lambda item: (item["filename"], item["id"]))
    suffixes = [Path(item["filename"]).suffix.lower() for item in ordered]
    is_video = len(suffixes) == 1 and suffixes[0] in VIDEO_SUFFIXES
    if not ordered or (not is_video and any(suffix not in IMAGE_SUFFIXES for suffix in suffixes)):
        raise InvalidInput("Select a set of images or one video")
    if sum(item["size"] for item in assets) + 8 * 1024**3 > shutil.disk_usage(input_dir).free:
        raise RuntimeError("Insufficient free space for job input and reconstruction")
    for index, (item, suffix) in enumerate(zip(ordered, suffixes, strict=True)):
        check_lease(events)
        path = input_dir / f"{index:06d}{suffix}"
        bucket.get_object_to_file(item["object_key"], str(path))
        path = validate_asset(path, item["size"], item.get("sha256"))
    return path if is_video else input_dir


def execute_attempt(
    api: Api,
    endpoint: str,
    job: dict,
    job_dir: Path,
    events: tuple[Event, Event],
    lock_fd: int,
    *,
    gate_env: dict[str, str] | None = None,
) -> None:
    """Restore inputs and stages, run the engine, then publish validated artifacts."""
    input_dir = job_dir / "input"
    output_dir = job_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    grant = job["oss"]
    auth = oss2.ProviderAuth(JobCredentials(api, endpoint, grant))
    bucket = oss2.Bucket(auth, grant["endpoint"], grant["bucket"], connect_timeout=20)
    input_path = download_inputs(bucket, job["assets"], input_dir, events)
    resume_key = job.get("resume_artifact_key")
    if resume_key:
        try:
            restore_archive(bucket, resume_key, output_dir)
        except (
            oss2.exceptions.NoSuchKey,
            IncompleteCheckpoint,
            UnsafeCheckpoint,
            tarfile.TarError,
            gzip.BadGzipFile,
            OSError,
            EOFError,
        ) as error:
            if not isinstance(error, oss2.exceptions.NoSuchKey) and not is_corrupt_checkpoint(error):
                raise
            print(f"{job['job_id']} checkpoint unavailable ({type(error).__name__}); restarting", flush=True)
            safe_cleanup(output_dir, job_dir)
            output_dir.mkdir()
            job = {**job, "resume_artifact_key": None}
            resume_key = None
    check_lease(events)
    spec = job_dir / "job.json"
    spec.write_text(
        json.dumps(
            {
                "job_id": job["job_id"],
                "profile": job["profile"],
                "input_path": str(input_path),
                "resume": bool(resume_key),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    log_path = job_dir / "worker.log"
    command = [sys.executable, "-m", "rescene", "run-job", "--job-spec", str(spec), "--output", str(output_dir)]
    environment = {**os.environ, **gate_env} if gate_env else None
    with log_path.open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=(lock_fd,),
            env=environment,
        )
        with track_engine_process(process.pid):
            shipper = LogShipper(
                api,
                endpoint,
                job["attempt"],
                lambda: [log_path, *sorted((output_dir / "logs").glob("*.log"))],
            )
            shipper.start()
            try:
                monitor_job(api, endpoint, job, process, output_dir, bucket, events)
            except BaseException:
                terminate_job_group(process)
                raise
            finally:
                shipper.stop()
    for stage_log in (log_path, *(output_dir / "logs").glob("*.log")):
        with suppress(oss2.exceptions.OssError, OSError):
            if stage_log.stat().st_size:
                bucket.put_object_from_file(f"{job['output_prefix']}logs/{stage_log.name}", str(stage_log))
    if process.returncode != 0:
        invalid = read_input_error(output_dir)
        if invalid:
            api.post(
                f"{endpoint}/fail",
                {"error_code": "INVALID_INPUT", "error_message": invalid, "retryable": False},
            )
            return
        api.post(
            f"{endpoint}/fail",
            {"error_code": "ENGINE_FAILED", "error_message": "Engine failed", "retryable": False},
        )
        return
    metrics_path = output_dir / "metrics.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.exists() else {}
    published = artifacts(output_dir, bucket, job["output_prefix"], lambda: check_lease(events))
    check_lease(events)
    api.post(f"{endpoint}/complete", {"artifacts": published, "quality_score": metrics.get("psnr")})


def execute(config: WorkerConfig, job: dict, lock_fd: int, *, gate_env: dict[str, str] | None = None) -> None:
    """Execute one fenced attempt and remove only that attempt's work files."""
    job_id = str(job["job_id"])
    attempt = int(job["attempt"])
    job_dir = (config.work_root / job_id / f"attempt-{attempt}").resolve()
    if job_dir.parent.parent != config.work_root:
        raise RuntimeError("Invalid job directory")
    job_dir.mkdir(parents=True, exist_ok=False)
    endpoint = f"/v1/worker/jobs/{job_id}"
    api = Api(config, attempt)
    try:
        with lease_watch(api, endpoint) as events:
            try:
                execute_attempt(api, endpoint, job, job_dir, events, lock_fd, gate_env=gate_env)
            except LeaseLost:
                raise
            except Exception as error:
                if events[0].is_set():
                    code = "CANCELLED"
                elif isinstance(error, InvalidInput):
                    code = "INVALID_INPUT"
                elif isinstance(
                    error,
                    (
                        AssetTransferError,
                        AssetProbeError,
                        OSError,
                        RuntimeError,
                        oss2.exceptions.OssError,
                        tarfile.TarError,
                    ),
                ):
                    code = "INFRASTRUCTURE_ERROR"
                else:
                    code = "ENGINE_FAILED"
                print(f"{job_id} attempt {attempt}: {code} ({type(error).__name__})", flush=True)
                if not events[1].is_set():
                    api.post(
                        f"{endpoint}/fail",
                        {
                            "error_code": code,
                            "error_message": str(error)[:4000] if code == "INVALID_INPUT" else code,
                            "retryable": code == "INFRASTRUCTURE_ERROR",
                        },
                    )
    finally:
        safe_cleanup(job_dir, config.work_root)


def execute_slot(
    config: WorkerConfig,
    job: dict,
    lock_fd: int,
    gate_env: dict[str, str],
    gpu_lock: GpuLock,
    finished: Queue[int],
    token: int,
) -> None:
    """Run one attempt on its own thread without letting a failure stop the worker."""
    job_id = str(job.get("job_id"))
    attempt = job.get("attempt")
    try:
        execute(config, job, lock_fd, gate_env=gate_env)
    except SystemExit:
        pass
    except BaseException as error:  # noqa: BLE001 - a slot failure must not stop the worker
        print(f"worker error: {type(error).__name__} (job {job_id} attempt {attempt})", file=sys.stderr, flush=True)
        traceback.print_exc()
    finally:
        gpu_lock.release()
        finished.put(token)


def run_forever() -> None:
    config = load_config()
    config.work_root.mkdir(parents=True, exist_ok=True)
    drain_file = Path(os.environ.get("RESCENE_DRAIN_FILE", DEFAULT_DRAIN_FILE))
    gate_dir = (drain_file.parent / "gpu-gate").resolve()
    gate_dir.mkdir(parents=True, exist_ok=True)
    gate_env = gate_environment(config, gate_dir)
    api = Api(config)
    gpu_lock = GpuLock(Path(os.environ.get("RESCENE_ROOT", str(Path.cwd()))))
    finished: Queue[int] = Queue()
    attempts: dict[int, Thread] = {}
    completed: set[int] = set()
    token = 0
    idle_note = ""
    while not _shutdown.is_set():
        while True:
            try:
                completed.add(finished.get_nowait())
            except Empty:
                break
        for attempt_token, thread in list(attempts.items()):
            if attempt_token in completed or not thread.is_alive():
                thread.join()
                completed.discard(attempt_token)
                del attempts[attempt_token]
        try:
            if drain_file.exists():
                if idle_note != "drain":
                    print("worker idle: drain file present", file=sys.stderr, flush=True)
                    idle_note = "drain"
                time.sleep(config.poll_seconds)
                continue
            if len(attempts) >= config.slots:
                idle_note = ""
                with suppress(Empty):
                    completed.add(finished.get(timeout=config.poll_seconds))
                continue
            lock_fd = gpu_lock.acquire()
            if lock_fd is None:
                if idle_note != "lock":
                    print("worker idle: GPU lock is held by another process", file=sys.stderr, flush=True)
                    idle_note = "lock"
                time.sleep(config.poll_seconds)
                continue
            leased = False
            try:
                if gpu_has_compute_process():
                    if idle_note != "compute":
                        print("worker idle: GPU compute process detected", file=sys.stderr, flush=True)
                        idle_note = "compute"
                else:
                    idle_note = ""
                    job = api.post("/v1/worker/lease").get("job")
                    if job:
                        thread = Thread(
                            target=execute_slot,
                            args=(config, job, lock_fd, gate_env, gpu_lock, finished, token),
                            name=f"attempt-{job.get('job_id')}",
                            daemon=True,
                        )
                        thread.start()
                        leased = True
                        attempts[token] = thread
                        token += 1
            finally:
                if not leased:
                    gpu_lock.release()
            if not leased:
                time.sleep(config.poll_seconds)
        except Exception as error:  # noqa: BLE001 - the only worker must never die
            traceback.print_exc()
            print(f"worker error: {type(error).__name__}", file=sys.stderr, flush=True)
            time.sleep(max(10, config.poll_seconds))
    for thread in attempts.values():
        thread.join()


def run() -> None:
    signal.signal(signal.SIGTERM, lambda *_: _shutdown.set())
    run_forever()


if __name__ == "__main__":
    run()
