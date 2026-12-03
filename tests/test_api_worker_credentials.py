from datetime import timedelta

from fastapi.testclient import TestClient

from rescene_api import main
from rescene_api.db import SessionLocal
from rescene_api.main import app
from rescene_api.models import ReconstructionJob, now
from rescene_api.storage import TemporaryCredentials


class RecordingStore:
    """Stand in for OSS so credential issuance is observable without network calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    def worker_credentials(self, project_id: str, job_id: str, attempt: int) -> TemporaryCredentials:
        self.calls.append((project_id, job_id, attempt))
        return TemporaryCredentials("ak", "sk", "token", "2099-01-01T00:00:00Z")


def _register(client: TestClient, email: str = "owner@example.com") -> dict[str, str]:
    created = client.post("/v1/auth/register", json={"email": email, "password": "correct-horse"})
    assert created.status_code == 201
    return {"Authorization": f"Bearer {created.json()['access_token']}"}


def _leased_job(db, project_id: str) -> ReconstructionJob:
    job = ReconstructionJob(
        project_id=project_id,
        profile="balanced",
        status="LEASED",
        leased_by="worker-test",
        attempt=1,
        lease_expires_at=now() + timedelta(seconds=60),
    )
    db.add(job)
    db.commit()
    return job


def _worker_headers(attempt: str = "1") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {main.settings().worker_token}",
        "X-Worker-Id": "worker-test",
        "X-Lease-Attempt": attempt,
    }


def test_worker_can_renew_credentials_for_its_lease(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        owner_headers = _register(client)
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Leased"}).json()["id"]
        with SessionLocal() as db:
            job_id = _leased_job(db, project_id).id

        response = client.post(f"/v1/worker/jobs/{job_id}/credentials", headers=_worker_headers())
        assert response.status_code == 200
        body = response.json()
        assert body["access_key_id"] == "ak"
        assert body["security_token"] == "token"
        assert body["bucket"] == str(main.settings().oss_bucket)
        assert body["issued_at"]
        assert store.calls == [(project_id, job_id, 1)]


def test_worker_credentials_reject_wrong_attempt_and_expired_lease(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        owner_headers = _register(client)
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Leased"}).json()["id"]
        with SessionLocal() as db:
            job_id = _leased_job(db, project_id).id
        route = f"/v1/worker/jobs/{job_id}/credentials"

        assert client.post(route, headers=_worker_headers(attempt="2")).status_code == 409

        with SessionLocal() as db:
            job = db.get(ReconstructionJob, job_id)
            assert job is not None
            job.lease_expires_at = now() - timedelta(seconds=1)
            db.commit()
        assert client.post(route, headers=_worker_headers()).status_code == 409

        empty_bearer = {"Authorization": "Bearer ", "X-Worker-Id": "worker-test", "X-Lease-Attempt": "1"}
        assert client.post(route, headers=empty_bearer).status_code == 401
        assert store.calls == []


def test_worker_credentials_reject_another_worker(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        owner_headers = _register(client)
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Leased"}).json()["id"]
        with SessionLocal() as db:
            job_id = _leased_job(db, project_id).id

        headers = _worker_headers() | {"X-Worker-Id": "other"}
        assert client.post(f"/v1/worker/jobs/{job_id}/credentials", headers=headers).status_code == 409
        assert store.calls == []
