"""Per-worker lease capacity: default single-slot behavior and opt-in parallel slots."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from rescene_api import main
from rescene_api.db import Base, SessionLocal
from rescene_api.main import app
from rescene_api.models import Asset, JobStage, Project, ReconstructionJob, User, now
from rescene_api.storage import TemporaryCredentials

GRANT = TemporaryCredentials("ak", "sk", "token", "2099-01-01T00:00:00Z")
ARTIFACT_KINDS = ("spz", "ply", "metrics", "report")


def _worker(worker_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {main.settings().worker_token}",
        "X-Worker-Id": worker_id,
    }


def _seed_jobs(client: TestClient, count: int) -> list[str]:
    created = client.post(
        "/v1/auth/register",
        json={"email": f"{uuid4()}@example.com", "password": "correct-horse"},
    )
    headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
    project_id = client.post("/v1/projects", headers=headers, json={"name": "并行队列"}).json()["id"]
    job_ids: list[str] = []
    with SessionLocal() as db:
        asset = Asset(
            project_id=project_id,
            object_key=f"photo-{uuid4()}",
            filename="photo.jpg",
            size=10,
            content_type="image/jpeg",
            status="READY",
            sha256="a" * 64,
        )
        db.add(asset)
        db.flush()
        for _ in range(count):
            job = ReconstructionJob(project_id=project_id, profile="balanced", status="QUEUED")
            db.add(job)
            db.flush()
            db.add(JobStage(job_id=job.id, stage="queued", status="success", message=json.dumps([asset.id])))
            job_ids.append(job.id)
        db.commit()
    return job_ids


def _completion(leased: dict[str, object]) -> dict[str, object]:
    prefix = f"{leased['output_prefix']}artifacts/"
    return {
        "artifacts": [
            {
                "kind": kind,
                "object_key": f"{prefix}{kind}/result",
                "sha256": "a" * 64,
                "size": 10,
                "content_type": "application/octet-stream",
            }
            for kind in ARTIFACT_KINDS
        ]
    }


def _lease(client: TestClient, worker_id: str) -> dict[str, object] | None:
    response = client.post("/v1/worker/lease", headers=_worker(worker_id))
    assert response.status_code == 200
    return response.json()["job"]


def test_worker_max_active_jobs_defaults_to_one_and_rejects_out_of_range(monkeypatch) -> None:
    monkeypatch.delenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", raising=False)
    main.settings.cache_clear()
    assert main.settings().worker_max_active_jobs == 1

    monkeypatch.setenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", "8")
    main.settings.cache_clear()
    assert main.settings().worker_max_active_jobs == 8

    for invalid in ("0", "9"):
        monkeypatch.setenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", invalid)
        main.settings.cache_clear()
        with pytest.raises(ValueError, match="RESCENE_WORKER_MAX_ACTIVE_JOBS"):
            main.settings()

    monkeypatch.setenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", "many")
    main.settings.cache_clear()
    with pytest.raises(ValueError):
        main.settings()


def test_default_cap_allows_one_active_job_per_worker(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: GRANT))
    main.settings.cache_clear()
    with TestClient(app) as client:
        job_ids = _seed_jobs(client, 2)

        first = _lease(client, "cap-worker")
        assert first is not None and first["job_id"] in job_ids
        assert _lease(client, "cap-worker") is None

        # Capacity is per worker: another worker counts only its own leases.
        other = _lease(client, "other-worker")
        assert other is not None and other["job_id"] != first["job_id"]


def test_cap_two_allows_two_active_jobs_and_refuses_the_third(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    monkeypatch.setenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", "2")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: GRANT))
    main.settings.cache_clear()
    with TestClient(app) as client:
        _seed_jobs(client, 3)

        first = _lease(client, "cap-worker")
        second = _lease(client, "cap-worker")
        assert first is not None and second is not None
        assert first["job_id"] != second["job_id"]
        assert _lease(client, "cap-worker") is None


def test_completion_and_failure_release_capacity(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    monkeypatch.setenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", "2")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: GRANT))
    main.settings.cache_clear()
    with TestClient(app) as client:
        _seed_jobs(client, 4)
        worker = _worker("cap-worker")

        first = _lease(client, "cap-worker")
        second = _lease(client, "cap-worker")
        assert first is not None and second is not None
        assert _lease(client, "cap-worker") is None

        completed = client.post(
            f"/v1/worker/jobs/{first['job_id']}/complete",
            headers={**worker, "X-Lease-Attempt": str(first["attempt"])},
            json=_completion(first),
        )
        assert completed.status_code == 200
        third = _lease(client, "cap-worker")
        assert third is not None and third["job_id"] not in {first["job_id"], second["job_id"]}

        failed = client.post(
            f"/v1/worker/jobs/{second['job_id']}/fail",
            headers={**worker, "X-Lease-Attempt": str(second["attempt"])},
            json={"error_code": "E_FINAL", "error_message": "final", "retryable": False},
        )
        assert failed.json()["status"] == "FAILED"
        fourth = _lease(client, "cap-worker")
        assert fourth is not None and fourth["job_id"] not in {first["job_id"], second["job_id"], third["job_id"]}
        assert _lease(client, "cap-worker") is None


def test_expired_lease_releases_capacity(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: GRANT))
    main.settings.cache_clear()
    with TestClient(app) as client:
        _seed_jobs(client, 2)
        first = _lease(client, "cap-worker")
        assert first is not None
        assert _lease(client, "cap-worker") is None

        with SessionLocal.begin() as db:
            db.get(ReconstructionJob, first["job_id"]).lease_expires_at = now() - timedelta(seconds=1)

        recovered = _lease(client, "cap-worker")
        assert recovered is not None and recovered["job_id"] == first["job_id"]
        assert recovered["attempt"] == first["attempt"] + 1


@pytest.mark.parametrize(("cap", "job_count"), [(1, 2), (2, 3)])
def test_concurrent_lease_calls_cannot_overshoot_cap(monkeypatch, tmp_path, cap: int, job_count: int) -> None:
    monkeypatch.setenv("RESCENE_WORKER_MAX_ACTIVE_JOBS", str(cap))
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: GRANT))
    main.settings.cache_clear()

    # SQLite in-memory shares one connection across threads, so the race needs a
    # file database where BEGIN IMMEDIATE actually serializes writers.
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'lease.db'}",
        connect_args={"timeout": 30, "check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with sessions.begin() as db:
        db.add(User(id="parallel-user", email="parallel@example.com", password_hash="x"))
        project = Project(id="parallel-project", owner_id="parallel-user", name="Race")
        db.add(project)
        asset = Asset(
            project_id=project.id,
            object_key="parallel-input",
            filename="parallel.jpg",
            size=1,
            content_type="image/jpeg",
            status="READY",
        )
        db.add(asset)
        db.flush()
        for _ in range(job_count):
            job = ReconstructionJob(project_id=project.id, profile="balanced", status="QUEUED")
            db.add(job)
            db.flush()
            db.add(JobStage(job_id=job.id, stage="queued", status="success", message=json.dumps([asset.id])))
    barrier = Barrier(job_count)

    def claim() -> dict[str, object] | None:
        barrier.wait(timeout=10)
        with sessions() as db:
            return main.lease_job(db, "race-worker")["job"]

    with ThreadPoolExecutor(max_workers=job_count) as pool:
        results = [future.result(timeout=30) for future in [pool.submit(claim) for _ in range(job_count)]]

    leased = [job for job in results if job]
    assert len(leased) == cap
    assert len({job["job_id"] for job in leased}) == cap
    with sessions() as db:
        active = db.scalars(select(ReconstructionJob).where(ReconstructionJob.status.in_(["LEASED", "RUNNING"]))).all()
        assert len(active) == cap
    engine.dispose()
