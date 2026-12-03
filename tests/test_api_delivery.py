import hashlib
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from rescene_api import main
from rescene_api.db import SessionLocal
from rescene_api.main import app
from rescene_api.models import (
    Artifact,
    Project,
    ProjectMember,
    Reconstruction,
    ReconstructionJob,
    Share,
    User,
    now,
)
from rescene_api.storage import TemporaryCredentials

SCENE_KEY = "projects/{project_id}/artifacts/scene.spz"


class RecordingStore:
    """Stand in for OSS so signed URLs are observable without network calls."""

    def __init__(self) -> None:
        self.keys: list[str] = []

    def signed_get(self, object_key: str, expires: int = 900) -> str:
        self.keys.append(object_key)
        return f"https://oss.example.test/{object_key}?sig=stub"

    def worker_credentials(self, project_id: str, job_id: str, attempt: int):
        return TemporaryCredentials("ak", "sk", "token", "2099-01-01T00:00:00Z")


def _register(client: TestClient, email: str) -> dict[str, str]:
    created = client.post("/v1/auth/register", json={"email": email, "password": "correct-horse"})
    assert created.status_code == 201
    return {"Authorization": f"Bearer {created.json()['access_token']}"}


def _scene(db, project_id: str) -> str:
    job = ReconstructionJob(project_id=project_id, profile="balanced", status="SUCCEEDED")
    db.add(job)
    db.flush()
    reconstruction = Reconstruction(project_id=project_id, job_id=job.id, version=1)
    db.add(reconstruction)
    db.flush()
    db.add(
        Artifact(
            reconstruction_id=reconstruction.id,
            kind="spz",
            object_key=SCENE_KEY.format(project_id=project_id),
            sha256="a" * 64,
            size=1234,
            content_type="application/octet-stream",
        )
    )
    db.commit()
    return reconstruction.id


def test_manifest_returns_signed_artifacts_for_project_readers(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        owner_headers = _register(client, "owner@example.com")
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Delivery"}).json()["id"]
        with SessionLocal() as db:
            reconstruction_id = _scene(db, project_id)
        route = f"/v1/reconstructions/{reconstruction_id}/manifest"

        response = client.get(route, headers=owner_headers)
        assert response.status_code == 200
        body = response.json()
        assert body["version"] == 1
        assert body["reconstruction_id"] == reconstruction_id
        assert [artifact["kind"] for artifact in body["artifacts"]] == ["spz"]
        artifact = body["artifacts"][0]
        assert artifact["url"] == f"https://oss.example.test/{SCENE_KEY.format(project_id=project_id)}?sig=stub"
        assert artifact["sha256"] == "a" * 64
        assert artifact["size"] == 1234
        assert artifact["content_type"] == "application/octet-stream"
        assert store.keys == [SCENE_KEY.format(project_id=project_id)]

        viewer_headers = _register(client, "viewer@example.com")
        with SessionLocal() as db:
            viewer = db.scalar(select(User).where(User.email == "viewer@example.com"))
            assert viewer is not None
            db.add(ProjectMember(project_id=project_id, user_id=viewer.id, role="viewer"))
            db.commit()
        assert client.get(route, headers=viewer_headers).status_code == 200


def test_manifest_rejects_outsiders_and_anonymous(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        owner_headers = _register(client, "owner@example.com")
        outsider_headers = _register(client, "outsider@example.com")
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Private"}).json()["id"]
        with SessionLocal() as db:
            reconstruction_id = _scene(db, project_id)
        route = f"/v1/reconstructions/{reconstruction_id}/manifest"

        assert client.get(route, headers=outsider_headers).status_code == 403
        assert client.get(route).status_code == 401
        assert store.keys == []


def test_public_share_serves_only_live_links(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        owner_headers = _register(client, "sharer@example.com")
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Shared"}).json()["id"]
        token = "public-share-token"
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with SessionLocal() as db:
            reconstruction_id = _scene(db, project_id)
            db.add(
                Share(
                    reconstruction_id=reconstruction_id,
                    token_hash=token_hash,
                    expires_at=now() + timedelta(hours=1),
                )
            )
            db.commit()
        route = f"/v1/public/shares/{token}"

        response = client.get(route)
        assert response.status_code == 200
        body = response.json()
        assert body["reconstruction_id"] == reconstruction_id
        assert [artifact["kind"] for artifact in body["artifacts"]] == ["spz"]
        assert body["artifacts"][0]["url"] == (
            f"https://oss.example.test/{SCENE_KEY.format(project_id=project_id)}?sig=stub"
        )
        assert store.keys == [SCENE_KEY.format(project_id=project_id)]

        with SessionLocal() as db:
            share = db.scalar(select(Share).where(Share.token_hash == token_hash))
            assert share is not None
            share.expires_at = now() - timedelta(seconds=1)
            db.commit()
        assert client.get(route).status_code == 404

        with SessionLocal() as db:
            share = db.scalar(select(Share).where(Share.token_hash == token_hash))
            assert share is not None
            share.expires_at = now() + timedelta(hours=1)
            share.revoked_at = now()
            db.commit()
        assert client.get(route).status_code == 404

        with SessionLocal() as db:
            share = db.scalar(select(Share).where(Share.token_hash == token_hash))
            assert share is not None
            share.revoked_at = None
            project = db.get(Project, project_id)
            assert project is not None
            project.deleted_at = now()
            db.commit()
        assert client.get(route).status_code == 404
        assert len(store.keys) == 1
