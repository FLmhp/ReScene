import asyncio
import json
import threading
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import oss2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from rescene_api import main
from rescene_api.auth import hash_password, issue_token
from rescene_api.config import settings
from rescene_api.db import SessionLocal, engine
from rescene_api.main import app, reap_once
from rescene_api.models import Asset, JobStage, Project, ProjectMember, Reconstruction, ReconstructionJob, User
from rescene_api.storage import TemporaryCredentials


def test_project_pagination_is_bounded_and_preserves_full_detail(accounts, project):
    project_id = project["id"]
    time = datetime(2026, 1, 1, tzinfo=UTC)
    with SessionLocal.begin() as db:
        for index in range(500):
            db.add(
                Asset(
                    id=f"page-asset-{index:03d}",
                    project_id=project_id,
                    object_key=f"page/{index}",
                    filename=f"frame-{index}.jpg",
                    content_type="image/jpeg",
                    size=500,
                    status="READY",
                    created_at=time,
                )
            )
        for index in range(25):
            db.add(
                ReconstructionJob(id=f"page-job-{index:02d}", project_id=project_id, profile="fast", created_at=time)
            )
    base = f"/v1/projects/{project_id}"
    viewer = accounts["viewer"]["headers"]
    with TestClient(app) as client:
        for path in ("?view=summary", "/assets", "/jobs"):
            assert client.get(base + path, headers=accounts["outsider"]["headers"]).status_code == 403
        summary = client.get(base, params={"view": "summary"}, headers=viewer).json()
        assert summary["asset_count"] == 500 and summary["job_count"] == 25 and summary["has_active_jobs"]
        assert "assets" not in summary and "jobs" not in summary
        assert summary["cover"]["id"] == "page-asset-499"
        assert summary["latest_job"]["id"] == "page-job-24"
        legacy = client.get(base, headers=viewer).json()
        assert len(legacy["assets"]) == 500 and len(legacy["jobs"]) == 25
        page = client.get(base + "/assets", headers=viewer).json()
        assert len(page["items"]) == 24
        with SessionLocal.begin() as db:
            db.delete(db.get(Asset, page["items"][-1]["id"]))
        following = client.get(base + "/assets", params={"cursor": page["next_cursor"]}, headers=viewer).json()
        assert following["items"][0]["id"] == "page-asset-475"
        assert not {item["id"] for item in page["items"]} & {item["id"] for item in following["items"]}
        assert client.get(base + "/assets", params={"limit": 101}, headers=viewer).status_code == 422
        assert client.get(base + "/assets", params={"cursor": "bad"}, headers=viewer).status_code == 422
        jobs = client.get(base + "/jobs", headers=viewer).json()
        tail = client.get(base + "/jobs", params={"cursor": jobs["next_cursor"]}, headers=viewer).json()
        assert len(jobs["items"]) == 24 and [item["id"] for item in tail["items"]] == ["page-job-00"]
        assert tail["next_cursor"] is None


def test_expired_leases_recover_without_a_worker_poll(accounts, project, monkeypatch):
    time = datetime(2026, 1, 1, tzinfo=UTC)
    started = time - timedelta(minutes=1)
    monkeypatch.setattr(main, "now", lambda: time)
    with SessionLocal.begin() as db:
        for reason in ("retry", "exhausted", "cancel", "valid"):
            db.add(
                ReconstructionJob(
                    id=reason,
                    project_id=project["id"],
                    profile="fast",
                    status="RUNNING",
                    leased_by="w1",
                    lease_expires_at=time + timedelta(seconds=90 if reason == "valid" else -1),
                    attempt=3 if reason == "exhausted" else 1,
                    cancel_requested_at=time if reason == "cancel" else None,
                    progress=0.9 if reason == "retry" else 0.0,
                    current_stage="export" if reason == "retry" else None,
                    started_at=started,
                )
            )
    reap_once()
    reap_once()
    with TestClient(app) as client:
        for job_id, expected in {
            "retry": "QUEUED",
            "exhausted": "FAILED",
            "cancel": "CANCELLED",
            "valid": "RUNNING",
        }.items():
            job = client.get(f"/v1/jobs/{job_id}", headers=accounts["owner"]["headers"]).json()
            assert job["status"] == expected
            expected_code = "WORKER_LEASE_EXPIRED" if job_id in {"exhausted", "cancel"} else None
            assert job["error_code"] == expected_code
            if job_id == "retry":
                assert job["progress"] == 0.0 and job["current_stage"] is None
                assert job["started_at"] is None and job["finished_at"] is None
            elif job_id in {"exhausted", "cancel"}:
                assert job["started_at"] == started.isoformat()
                assert job["finished_at"] == time.isoformat()
            else:
                assert job["started_at"] == started.isoformat()
                assert job["finished_at"] is None


def test_job_lifecycle_times_track_the_current_attempt(accounts, project, monkeypatch):
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    settings.cache_clear()
    grant = TemporaryCredentials("id", "secret", "token", "later")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: grant))
    clock = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(main, "now", lambda: clock)

    def tick(seconds: int = 10) -> datetime:
        nonlocal clock
        clock += timedelta(seconds=seconds)
        return clock

    try:
        with TestClient(app) as client:
            owner = accounts["owner"]["headers"]
            worker = {"Authorization": "Bearer worker-test-token", "X-Worker-Id": "lifecycle-worker"}
            with SessionLocal() as db:
                asset = Asset(
                    project_id=project["id"],
                    object_key="lifecycle/photo",
                    filename="photo.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status="READY",
                    sha256="a" * 64,
                )
                db.add(asset)
                db.commit()
                asset_id = asset.id
            created = client.post(f"/v1/projects/{project['id']}/jobs", headers=owner, json={"asset_ids": [asset_id]})
            assert created.status_code == 201
            created_job = created.json()
            job_id = created_job["id"]
            assert created_job["started_at"] is None and created_job["finished_at"] is None

            tick()
            leased = client.post("/v1/worker/lease", headers=worker).json()["job"]
            assert leased["job_id"] == job_id and leased["attempt"] == 1
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["status"] == "LEASED"
            assert view["started_at"] is None and view["finished_at"] is None

            started = tick()
            attempt = {"X-Lease-Attempt": "1"}
            response = client.post(
                f"/v1/worker/jobs/{job_id}/heartbeat", headers={**worker, **attempt}, json={"progress": 0.1}
            )
            assert response.status_code == 200
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["status"] == "RUNNING"
            assert view["started_at"] == started.isoformat()
            assert view["finished_at"] is None

            tick()
            response = client.post(
                f"/v1/worker/jobs/{job_id}/heartbeat", headers={**worker, **attempt}, json={"progress": 0.2}
            )
            assert response.status_code == 200
            assert client.get(f"/v1/jobs/{job_id}", headers=owner).json()["started_at"] == started.isoformat()

            tick()
            assert client.post(f"/v1/jobs/{job_id}/cancel", headers=owner).status_code == 200
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["status"] == "RUNNING" and view["cancel_requested"] is True
            assert view["started_at"] == started.isoformat() and view["finished_at"] is None

            finished = tick()
            failure = client.post(
                f"/v1/worker/jobs/{job_id}/fail",
                headers={**worker, **attempt},
                json={"error_code": "CANCELLED", "error_message": "cancelled"},
            )
            assert failure.json()["status"] == "CANCELLED"
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["started_at"] == started.isoformat()
            assert view["finished_at"] == finished.isoformat()

            retried = client.post(f"/v1/jobs/{job_id}/retry", headers=owner)
            assert retried.status_code == 200
            assert retried.json()["started_at"] is None and retried.json()["finished_at"] is None

            tick()
            assert (
                client.post(
                    f"/v1/worker/jobs/{job_id}/fail",
                    headers={**worker, **attempt},
                    json={"error_code": "STALE", "error_message": "old attempt"},
                ).status_code
                == 409
            )
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["started_at"] is None and view["finished_at"] is None

            assert client.post("/v1/worker/lease", headers=worker).json()["job"]["attempt"] == 2
            second_start = tick()
            second_attempt = {"X-Lease-Attempt": "2"}
            assert (
                client.post(
                    f"/v1/worker/jobs/{job_id}/heartbeat", headers={**worker, **second_attempt}, json={"progress": 0.1}
                ).status_code
                == 200
            )
            assert client.get(f"/v1/jobs/{job_id}", headers=owner).json()["started_at"] == second_start.isoformat()

            tick()
            retryable = client.post(
                f"/v1/worker/jobs/{job_id}/fail",
                headers={**worker, **second_attempt},
                json={"error_code": "TRANSIENT", "error_message": "retry me", "retryable": True},
            )
            assert retryable.json() == {"status": "QUEUED", "retry": True}
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["started_at"] is None and view["finished_at"] is None

            assert client.post("/v1/worker/lease", headers=worker).json()["job"]["attempt"] == 3
            third_start = tick()
            third_attempt = {"X-Lease-Attempt": "3"}
            assert (
                client.post(
                    f"/v1/worker/jobs/{job_id}/heartbeat", headers={**worker, **third_attempt}, json={"progress": 0.1}
                ).status_code
                == 200
            )
            terminal = tick()
            failed = client.post(
                f"/v1/worker/jobs/{job_id}/fail",
                headers={**worker, **third_attempt},
                json={"error_code": "ENGINE_FAILED", "error_message": "done"},
            )
            assert failed.json() == {"status": "FAILED", "retry": False}
            view = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
            assert view["started_at"] == third_start.isoformat()
            assert view["finished_at"] == terminal.isoformat()

            tick()
            assert client.post(f"/v1/jobs/{job_id}/cancel", headers=owner).status_code == 200
            assert client.get(f"/v1/jobs/{job_id}", headers=owner).json()["finished_at"] == terminal.isoformat()
            assert (
                client.post(
                    f"/v1/worker/jobs/{job_id}/fail",
                    headers={**worker, **second_attempt},
                    json={"error_code": "STALE", "error_message": "late"},
                ).status_code
                == 409
            )
            assert client.get(f"/v1/jobs/{job_id}", headers=owner).json()["finished_at"] == terminal.isoformat()
    finally:
        settings.cache_clear()


def test_queued_cancel_and_lease_failure_stamp_only_finish(accounts, project, monkeypatch):
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    settings.cache_clear()
    clock = datetime(2026, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(main, "now", lambda: clock)
    try:
        with SessionLocal.begin() as db:
            db.add_all(
                [
                    ReconstructionJob(id="queued-cancel", project_id=project["id"], profile="fast", status="QUEUED"),
                    ReconstructionJob(id="invalid-input", project_id=project["id"], profile="fast", status="QUEUED"),
                    JobStage(
                        job_id="invalid-input",
                        stage="queued",
                        status="success",
                        message=json.dumps(["missing-asset"]),
                    ),
                ]
            )
        with TestClient(app) as client:
            owner = accounts["owner"]["headers"]
            cancelled = client.post("/v1/jobs/queued-cancel/cancel", headers=owner)
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "CANCELLED"
            assert cancelled.json()["started_at"] is None
            assert cancelled.json()["finished_at"] == clock.isoformat()

            clock = clock + timedelta(seconds=10)
            lease_time = clock
            leased = client.post(
                "/v1/worker/lease",
                headers={"Authorization": "Bearer worker-test-token", "X-Worker-Id": "invalid-input-worker"},
            )
            assert leased.status_code == 200 and leased.json()["job"] is None
            view = client.get("/v1/jobs/invalid-input", headers=owner).json()
            assert view["status"] == "FAILED" and view["error_code"] == "INVALID_INPUT"
            assert view["started_at"] is None
            assert view["finished_at"] == lease_time.isoformat()
    finally:
        settings.cache_clear()


def test_completion_times_survive_idempotent_replay_and_fence_stale_attempts(accounts, project, monkeypatch):
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    settings.cache_clear()
    started = datetime(2026, 1, 3, 1, tzinfo=UTC)
    clock = datetime(2026, 1, 3, 1, 5, tzinfo=UTC)
    monkeypatch.setattr(main, "now", lambda: clock)
    attempt_prefix = f"projects/{project['id']}/jobs/complete-me/attempts/1/"
    completion = {
        "artifacts": [
            {
                "kind": kind,
                "object_key": f"{attempt_prefix}artifacts/{kind}/result",
                "sha256": "a" * 64,
                "size": 10,
                "content_type": "application/octet-stream",
            }
            for kind in ("spz", "ply", "metrics", "report")
        ]
    }
    with SessionLocal.begin() as db:
        db.add(
            ReconstructionJob(
                id="complete-me",
                project_id=project["id"],
                profile="quality",
                status="RUNNING",
                progress=0.9,
                attempt=1,
                leased_by="w9",
                lease_expires_at=clock + timedelta(minutes=5),
                started_at=started,
            )
        )
    try:
        with TestClient(app) as client:
            owner = accounts["owner"]["headers"]
            worker = {
                "Authorization": "Bearer worker-test-token",
                "X-Worker-Id": "w9",
                "X-Lease-Attempt": "1",
            }
            first = client.post("/v1/worker/jobs/complete-me/complete", headers=worker, json=completion)
            assert first.status_code == 200
            view = client.get("/v1/jobs/complete-me", headers=owner).json()
            assert view["status"] == "SUCCEEDED"
            assert view["started_at"] == started.isoformat()
            assert view["finished_at"] == clock.isoformat()

            clock = clock + timedelta(seconds=10)
            replay = client.post("/v1/worker/jobs/complete-me/complete", headers=worker, json=completion)
            assert replay.status_code == 200 and replay.json() == first.json()
            assert client.get("/v1/jobs/complete-me", headers=owner).json()["finished_at"] == view["finished_at"]

            stale = client.post(
                "/v1/worker/jobs/complete-me/complete",
                headers={**worker, "X-Lease-Attempt": "2"},
                json=completion,
            )
            assert stale.status_code == 409
            late_fail = client.post(
                "/v1/worker/jobs/complete-me/fail",
                headers=worker,
                json={"error_code": "LATE", "error_message": "late"},
            )
            assert late_fail.status_code == 409
            unchanged = client.get("/v1/jobs/complete-me", headers=owner).json()
            assert unchanged["started_at"] == started.isoformat()
            assert unchanged["finished_at"] == view["finished_at"]
    finally:
        settings.cache_clear()


def test_requeue_paths_reset_progress_stage_and_errors(accounts, project, monkeypatch):
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    settings.cache_clear()
    try:
        time = datetime.now(UTC)
        with SessionLocal.begin() as db:
            db.add_all(
                [
                    ReconstructionJob(
                        id="user-retry",
                        project_id=project["id"],
                        profile="fast",
                        status="FAILED",
                        progress=0.9,
                        current_stage="export",
                        attempt=1,
                        error_code="RENDER_FAILED",
                        error_message="boom",
                        resume_artifact_key="checkpoint/keep",
                    ),
                    ReconstructionJob(
                        id="lease-retry",
                        project_id=project["id"],
                        profile="fast",
                        status="RUNNING",
                        progress=0.8,
                        current_stage="mesh",
                        attempt=1,
                        max_attempts=3,
                        leased_by="w1",
                        lease_expires_at=time - timedelta(seconds=1),
                        error_code="STALE",
                        error_message="old",
                    ),
                    ReconstructionJob(
                        id="worker-retry",
                        project_id=project["id"],
                        profile="fast",
                        status="LEASED",
                        progress=0.7,
                        current_stage="train",
                        attempt=1,
                        max_attempts=3,
                        leased_by="w2",
                        lease_expires_at=time + timedelta(seconds=60),
                    ),
                ]
            )
        reap_once()
        with TestClient(app) as client:
            owner = accounts["owner"]["headers"]
            retried = client.post("/v1/jobs/user-retry/retry", headers=owner)
            assert retried.status_code == 200
            worker = {"Authorization": "Bearer worker-test-token", "X-Worker-ID": "w2"}
            failed = client.post(
                "/v1/worker/jobs/worker-retry/fail",
                headers={**worker, "X-Lease-Attempt": "1"},
                json={"error_code": "TRANSIENT", "error_message": "retry me", "retryable": True},
            )
            assert failed.json() == {"status": "QUEUED", "retry": True}
            for job_id in ("user-retry", "lease-retry", "worker-retry"):
                job = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
                assert job["status"] == "QUEUED"
                assert job["progress"] == 0.0
                assert job["current_stage"] is None
                assert job["error_code"] is None and job["error_message"] is None
        with SessionLocal() as db:
            retried_job = db.get(ReconstructionJob, "user-retry")
            assert retried_job.resume_artifact_key == "checkpoint/keep"
            for job_id in ("user-retry", "lease-retry", "worker-retry"):
                row = db.get(ReconstructionJob, job_id)
                assert row.leased_by is None and row.lease_expires_at is None and row.heartbeat_at is None
    finally:
        settings.cache_clear()


def test_asset_preview_permissions_and_unavailable_inputs(accounts, project, monkeypatch):
    from unittest.mock import Mock

    import rescene_api.main as api

    store = Mock()
    store.signed_preview.return_value = "https://example.test/image-preview"
    monkeypatch.setattr(api, "storage", lambda: store)
    with SessionLocal() as db:
        image = Asset(
            project_id=project["id"],
            object_key="image.jpg",
            filename="image.jpg",
            size=5,
            content_type="image/jpeg",
            status="READY",
        )
        pending = Asset(
            project_id=project["id"],
            object_key="pending.jpg",
            filename="pending.jpg",
            size=5,
            content_type="image/jpeg",
            status="UPLOADING",
        )
        video = Asset(
            project_id=project["id"],
            object_key="video.mp4",
            filename="video.mp4",
            size=5,
            content_type="video/mp4",
            status="READY",
        )
        db.add_all([image, pending, video])
        db.commit()
        ids = image.id, pending.id, video.id
    with TestClient(app) as client:
        route = f"/v1/assets/{ids[0]}/preview"
        assert client.get(route).status_code == 401
        assert client.get(route, headers=accounts["outsider"]["headers"]).status_code == 403
        store.signed_preview.assert_not_called()
        for actor in ("owner", "member", "viewer", "admin"):
            response = client.get(route, headers=accounts[actor]["headers"])
            assert response.status_code == 200
            assert response.json()["url"] == "https://example.test/image-preview"
        for asset_id in ids[1:]:
            assert client.get(f"/v1/assets/{asset_id}/preview", headers=accounts["owner"]["headers"]).status_code == 409
        assert client.get("/v1/assets/missing/preview", headers=accounts["owner"]["headers"]).status_code == 404
        store.signed_preview.side_effect = oss2.exceptions.NoSuchKey(404, {}, b"", {})
        assert client.get(route, headers=accounts["owner"]["headers"]).status_code == 503


def test_asset_preview_batch_permissions_limits_and_omissions(accounts, project, monkeypatch):
    from unittest.mock import Mock

    import rescene_api.main as api

    project_id = project["id"]
    image_a_key = f"projects/{project_id}/assets/batch-image-a/original/image-a.jpg"
    image_b_key = f"projects/{project_id}/assets/batch-image-b/original/image-b.jpg"
    store = Mock()
    store.signed_previews.return_value = {
        image_a_key: f"https://example.test/{image_a_key}",
        image_b_key: f"https://example.test/{image_b_key}",
    }
    monkeypatch.setattr(api, "storage", lambda: store)
    with SessionLocal() as db:
        image_a = Asset(
            id="batch-image-a",
            project_id=project_id,
            object_key=image_a_key,
            filename="image-a.jpg",
            size=5,
            content_type="image/jpeg",
            status="READY",
        )
        image_b = Asset(
            id="batch-image-b",
            project_id=project_id,
            object_key=image_b_key,
            filename="image-b.jpg",
            size=5,
            content_type="image/jpeg",
            status="READY",
        )
        pending = Asset(
            id="batch-pending",
            project_id=project_id,
            object_key=f"projects/{project_id}/assets/batch-pending/original/pending.jpg",
            filename="pending.jpg",
            size=5,
            content_type="image/jpeg",
            status="UPLOADING",
        )
        video = Asset(
            id="batch-video",
            project_id=project_id,
            object_key=f"projects/{project_id}/assets/batch-video/original/video.mp4",
            filename="video.mp4",
            size=5,
            content_type="video/mp4",
            status="READY",
        )
        db.add_all([image_a, image_b, pending, video])
        db.commit()
        image_ids = [image_a.id, image_b.id]
        omitted_ids = [pending.id, video.id]
    route = "/v1/asset-previews"
    with TestClient(app) as client:
        assert client.get(route, params={"ids": image_ids[0]}).status_code == 401
        assert (
            client.get(route, params={"ids": image_ids[0]}, headers=accounts["outsider"]["headers"]).status_code == 403
        )
        store.signed_previews.assert_not_called()
        response = client.get(
            route,
            params=[("ids", asset_id) for asset_id in [*image_ids, *omitted_ids, image_ids[0]]],
            headers=accounts["owner"]["headers"],
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        items = response.json()["items"]
        assert len(items) == 2
        assert {item["asset_id"] for item in items} == set(image_ids)
        assert {item["url"] for item in items} == set(store.signed_previews.return_value.values())
        assert len({item["expires_at"] for item in items}) == 1
        store.signed_previews.assert_called_once_with([image_a_key, image_b_key], [project_id])
        too_many = client.get(
            route,
            params=[("ids", f"missing-{index:02d}") for index in range(51)],
            headers=accounts["owner"]["headers"],
        )
        assert too_many.status_code == 422
        assert too_many.headers["x-error-code"] == "asset.preview_batch_too_large"
        assert client.get(route, params=[("ids", "same")] * 51, headers=accounts["owner"]["headers"]).status_code == 422
        assert client.get(route, params=[("ids", "same")] * 50, headers=accounts["owner"]["headers"]).status_code == 200
        assert client.get(route, headers=accounts["owner"]["headers"]).status_code == 422
        store.signed_previews.reset_mock()
        store.signed_previews.side_effect = oss2.exceptions.NoSuchKey(404, {}, b"", {})
        assert client.get(route, params={"ids": image_ids[0]}, headers=accounts["owner"]["headers"]).status_code == 503


def test_asset_preview_batch_omits_projects_without_access(accounts, project, monkeypatch):
    from unittest.mock import Mock

    import rescene_api.main as api

    private_project_id = "batch-private-project"
    owned_key = f"projects/{project['id']}/assets/batch-owned/original/owned.jpg"
    private_key = f"projects/{private_project_id}/assets/batch-private/original/private.jpg"
    store = Mock()
    store.signed_previews.return_value = {
        owned_key: f"https://example.test/{owned_key}",
        private_key: f"https://example.test/{private_key}",
    }
    monkeypatch.setattr(api, "storage", lambda: store)
    with SessionLocal() as db:
        db.add(Project(id=private_project_id, owner_id=accounts["outsider"]["id"], name="Private"))
        db.flush()
        owned = Asset(
            id="batch-owned",
            project_id=project["id"],
            object_key=owned_key,
            filename="owned.jpg",
            size=5,
            content_type="image/jpeg",
            status="READY",
        )
        private = Asset(
            id="batch-private",
            project_id=private_project_id,
            object_key=private_key,
            filename="private.jpg",
            size=5,
            content_type="image/jpeg",
            status="READY",
        )
        db.add_all([owned, private])
        db.commit()
        owned_id, private_id = owned.id, private.id
    route = "/v1/asset-previews"
    with TestClient(app) as client:
        assert client.get(route, params={"ids": owned_id}, headers=accounts["outsider"]["headers"]).status_code == 403
        response = client.get(
            route,
            params=[("ids", owned_id), ("ids", private_id)],
            headers=accounts["owner"]["headers"],
        )
        assert response.status_code == 200
        assert [item["asset_id"] for item in response.json()["items"]] == [owned_id]
        store.signed_previews.assert_called_once_with([owned_key], [project["id"]])
        store.signed_previews.reset_mock()
        response = client.get(
            route,
            params=[("ids", owned_id), ("ids", private_id)],
            headers=accounts["outsider"]["headers"],
        )
        assert response.status_code == 200
        assert [item["asset_id"] for item in response.json()["items"]] == [private_id]
        store.signed_previews.assert_called_once_with([private_key], [private_project_id])


def test_asset_preview_batch_rejects_more_than_ten_projects(accounts, monkeypatch):
    from unittest.mock import Mock

    import rescene_api.main as api

    store = Mock()
    monkeypatch.setattr(api, "storage", lambda: store)
    with SessionLocal() as db:
        projects = [
            Project(id=f"batch-project-{index}", owner_id=accounts["owner"]["id"], name=f"Batch {index}")
            for index in range(11)
        ]
        db.add_all(projects)
        db.flush()
        assets = [
            Asset(
                id=f"batch-project-asset-{index}",
                project_id=project.id,
                object_key=f"projects/{project.id}/assets/batch-project-asset-{index}/original/image.jpg",
                filename=f"project-{index}.jpg",
                size=5,
                content_type="image/jpeg",
                status="READY",
            )
            for index, project in enumerate(projects)
        ]
        db.add_all(assets)
        db.commit()
        asset_ids = [asset.id for asset in assets]
    with TestClient(app) as client:
        response = client.get(
            "/v1/asset-previews",
            params=[("ids", asset_id) for asset_id in asset_ids],
            headers=accounts["owner"]["headers"],
        )
        assert response.status_code == 422
        assert response.headers["x-error-code"] == "asset.preview_batch_too_many_projects"
        store.signed_previews.assert_not_called()


@pytest.fixture
def accounts():
    with SessionLocal() as db:
        password = hash_password("correct-horse")
        users = {
            name: User(email=f"{name}@example.com", password_hash=password, is_admin=name == "admin")
            for name in ("owner", "admin", "member", "viewer", "outsider", "unknown")
        }
        db.add_all(users.values())
        db.commit()
        return {
            name: {"id": user.id, "email": user.email, "headers": {"Authorization": f"Bearer {issue_token(user.id)}"}}
            for name, user in users.items()
        }


@pytest.fixture
def project(accounts):
    with TestClient(app) as client:
        response = client.post("/v1/projects", headers=accounts["owner"]["headers"], json={"name": "  Scene  "})
        assert response.status_code == 201
        project = response.json()
        assert project["name"] == "Scene"
        for name in ("member", "viewer"):
            response = client.post(
                f"/v1/projects/{project['id']}/members",
                headers=accounts["owner"]["headers"],
                json={"email": accounts[name]["email"], "role": name},
            )
            assert response.status_code == 201
            assert response.json()["status"] == "invited"
            accepted = client.post(
                "/v1/project-invitations/accept",
                headers=accounts[name]["headers"],
                json={"code": response.json()["claim_code"]},
            )
            assert accepted.status_code == 200
            assert accepted.json() == {"project_id": project["id"], "role": name}
        with SessionLocal() as db:
            db.add(ProjectMember(project_id=project["id"], user_id=accounts["unknown"]["id"], role="unexpected"))
            db.commit()
        return project


def test_project_list_summaries_match_single_project_summary(accounts, project):
    project_id = project["id"]
    time = datetime(2026, 1, 1, tzinfo=UTC)
    with SessionLocal.begin() as db:
        db.add(
            Project(
                id="summary-empty",
                owner_id=accounts["owner"]["id"],
                name="Empty",
                created_at=time + timedelta(days=1),
            )
        )
        db.add_all(
            [
                Asset(
                    id="summary-cover-old",
                    project_id=project_id,
                    object_key="summary/cover-old",
                    filename="cover-old.jpg",
                    content_type="image/jpeg",
                    size=10,
                    status="READY",
                    created_at=time,
                ),
                Asset(
                    id="summary-cover-new",
                    project_id=project_id,
                    object_key="summary/cover-new",
                    filename="cover-new.png",
                    content_type="image/png",
                    size=10,
                    status="READY",
                    created_at=time + timedelta(seconds=1),
                ),
                Asset(
                    id="summary-notes",
                    project_id=project_id,
                    object_key="summary/notes",
                    filename="notes.txt",
                    content_type="text/plain",
                    size=10,
                    status="READY",
                    created_at=time + timedelta(seconds=2),
                ),
                Asset(
                    id="summary-pending",
                    project_id=project_id,
                    object_key="summary/pending",
                    filename="pending.jpg",
                    content_type="image/jpeg",
                    size=10,
                    status="UPLOADING",
                    created_at=time + timedelta(seconds=3),
                ),
                ReconstructionJob(
                    id="summary-job-old",
                    project_id=project_id,
                    profile="fast",
                    status="SUCCEEDED",
                    created_at=time,
                ),
                ReconstructionJob(
                    id="summary-job-latest",
                    project_id=project_id,
                    profile="balanced",
                    status="RUNNING",
                    created_at=time + timedelta(seconds=1),
                ),
                Reconstruction(
                    id="summary-reconstruction",
                    project_id=project_id,
                    job_id="summary-job-latest",
                    version=1,
                    created_at=time + timedelta(seconds=1),
                ),
            ]
        )
    with TestClient(app) as client:
        for name in ("owner", "viewer"):
            headers = accounts[name]["headers"]
            listed = client.get("/v1/projects", params={"view": "summary"}, headers=headers).json()
            entry = next(item for item in listed if item["id"] == project_id)
            detail = client.get(f"/v1/projects/{project_id}?view=summary", headers=headers).json()
            assert entry == detail
            assert entry["asset_count"] == 4 and entry["job_count"] == 2 and entry["has_active_jobs"]
            assert entry["cover"]["id"] == "summary-cover-new"
            assert entry["latest_job"]["id"] == "summary-job-latest"
            assert entry["latest_job"]["reconstruction_id"] == "summary-reconstruction"
        empty = next(
            item
            for item in client.get("/v1/projects?view=summary", headers=accounts["owner"]["headers"]).json()
            if item["id"] == "summary-empty"
        )
        assert empty["asset_count"] == 0 and empty["job_count"] == 0
        assert empty["cover"] is None and empty["latest_job"] is None
        default = client.get("/v1/projects", headers=accounts["owner"]["headers"]).json()
        assert all(set(item) == {"id", "name", "owner_id", "effective_role", "created_at"} for item in default)


def test_identity_refresh_and_validation(accounts):
    with TestClient(app) as client:
        owner = accounts["owner"]
        assert client.get("/v1/auth/me").status_code == 401
        assert client.get("/v1/auth/me", headers=owner["headers"]).json() == {
            "id": owner["id"],
            "email": owner["email"],
            "username": None,
            "avatar_revision": None,
            "is_admin": False,
        }
        assert client.post("/v1/auth/refresh", headers=owner["headers"]).status_code == 200
        expired = jwt.encode(
            {"sub": owner["id"], "ver": 0, "exp": datetime.now(UTC) - timedelta(seconds=1)},
            settings().jwt_secret,
            algorithm="HS256",
        )
        assert client.post("/v1/auth/refresh", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
        assert (
            client.post(
                "/v1/users",
                headers=accounts["admin"]["headers"],
                json={"email": "new@example.com", "password": "short"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/v1/users", headers=owner["headers"], json={"email": "new@example.com", "password": "correct-horse"}
            ).status_code
            == 403
        )
        for name in ("", "   "):
            assert client.post("/v1/projects", headers=owner["headers"], json={"name": name}).status_code == 422
        assert client.post("/v1/auth/logout", headers=owner["headers"]).status_code == 204
        assert client.get("/v1/auth/me", headers=owner["headers"]).status_code == 401


def test_project_roles_and_member_management(accounts, project):
    project_id = project["id"]
    route = f"/v1/projects/{project_id}"
    with TestClient(app) as client:
        for name in ("owner", "admin", "member", "viewer"):
            headers = accounts[name]["headers"]
            listed = client.get("/v1/projects", headers=headers).json()
            entry = next(item for item in listed if item["id"] == project_id)
            assert entry["owner_id"] == accounts["owner"]["id"]
            assert entry["effective_role"] == name
            detail = client.get(route, headers=headers)
            assert detail.status_code == 200
            assert detail.json()["owner_id"] == accounts["owner"]["id"]
            assert detail.json()["effective_role"] == name
            assert isinstance(detail.json()["assets"], list)
            assert isinstance(detail.json()["jobs"], list)
            members = client.get(f"{route}/members", headers=headers)
            assert members.status_code == 200
            assert {
                "user_id": accounts["owner"]["id"],
                "email": accounts["owner"]["email"],
                "role": "owner",
            } in members.json()
        assert project["effective_role"] == "owner"
        assert client.get(route, headers=accounts["outsider"]["headers"]).status_code == 403
        assert all(
            item["id"] != project_id
            for item in client.get("/v1/projects", headers=accounts["outsider"]["headers"]).json()
        )
        for name in ("member", "viewer", "outsider", "unknown"):
            headers = accounts[name]["headers"]
            assert client.patch(route, headers=headers, json={"name": "Denied"}).status_code == 403
            assert (
                client.post(
                    f"{route}/members", headers=headers, json={"email": accounts["outsider"]["email"]}
                ).status_code
                == 403
            )
            assert (
                client.patch(
                    f"{route}/members/{accounts['viewer']['id']}", headers=headers, json={"role": "member"}
                ).status_code
                == 403
            )
            assert client.delete(f"{route}/members/{accounts['viewer']['id']}", headers=headers).status_code == 403
            assert client.delete(route, headers=headers).status_code == 403
        owner_headers = accounts["owner"]["headers"]
        assert (
            client.post(
                f"{route}/members", headers=owner_headers, json={"email": accounts["owner"]["email"]}
            ).status_code
            == 403
        )
        assert client.patch(route, headers=owner_headers, json={"name": "   "}).status_code == 422
        renamed = client.patch(route, headers=accounts["admin"]["headers"], json={"name": "  Renamed  "})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Renamed" and renamed.json()["effective_role"] == "admin"
        for method in ("patch", "delete"):
            kwargs = {"json": {"role": "viewer"}} if method == "patch" else {}
            assert getattr(client, method)(
                f"{route}/members/{accounts['owner']['id']}", headers=owner_headers, **kwargs
            ).status_code in (403, 409, 422)
        changed = client.patch(
            f"{route}/members/{accounts['viewer']['id']}", headers=owner_headers, json={"role": "member"}
        )
        assert changed.status_code == 200
        assert changed.json() == {
            "user_id": accounts["viewer"]["id"],
            "email": accounts["viewer"]["email"],
            "role": "member",
        }
        assert (
            client.patch(
                f"{route}/members/{accounts['viewer']['id']}", headers=owner_headers, json={"role": "owner"}
            ).status_code
            == 422
        )
        assert (
            client.delete(
                f"{route}/members/{accounts['viewer']['id']}", headers=accounts["admin"]["headers"]
            ).status_code
            == 204
        )
        assert client.get(route, headers=accounts["viewer"]["headers"]).status_code == 403
        with SessionLocal() as db:
            db.get(User, accounts["owner"]["id"]).is_admin = True
            db.commit()
        assert client.get(route, headers=owner_headers).json()["effective_role"] == "owner"


def test_invitation_acceptance_keeps_a_membership_created_after_issuance(accounts, project):
    project_id = project["id"]
    invited = accounts["outsider"]
    owner_headers = accounts["owner"]["headers"]
    with TestClient(app) as client:
        issued = client.post(
            f"/v1/projects/{project_id}/members",
            headers=owner_headers,
            json={"email": invited["email"], "role": "member"},
        )
        assert issued.status_code == 201
        with SessionLocal.begin() as db:
            db.add(ProjectMember(project_id=project_id, user_id=invited["id"], role="viewer"))
        response = client.post(
            "/v1/project-invitations/accept", headers=invited["headers"], json={"code": issued.json()["claim_code"]}
        )
        assert response.status_code == 200
        assert response.json() == {"project_id": project_id, "role": "viewer"}
        assert client.get(f"/v1/projects/{project_id}", headers=invited["headers"]).json()["effective_role"] == "viewer"
        assert client.get(f"/v1/projects/{project_id}/invitations", headers=owner_headers).json() == []


def test_shares_writer_permissions_and_no_token_disclosure(accounts, project):
    with SessionLocal() as db:
        job = ReconstructionJob(project_id=project["id"], profile="balanced", status="SUCCEEDED")
        db.add(job)
        db.flush()
        reconstruction = Reconstruction(project_id=project["id"], job_id=job.id, version=1)
        db.add(reconstruction)
        db.commit()
        reconstruction_id = reconstruction.id
    route = f"/v1/reconstructions/{reconstruction_id}/shares"
    with TestClient(app) as client:
        for name in ("viewer", "outsider", "unknown"):
            headers = accounts[name]["headers"]
            assert client.get(route, headers=headers).status_code == 403
            assert client.post(route, headers=headers, json={}).status_code == 403
        created = client.post(route, headers=accounts["member"]["headers"], json={})
        assert created.status_code == 201
        share = created.json()
        assert share["token"]
        for name in ("owner", "admin", "member"):
            listing = client.get(route, headers=accounts[name]["headers"])
            assert listing.status_code == 200
            assert listing.json() == [{"id": share["id"], "expires_at": None, "revoked_at": None}]
            assert share["token"] not in listing.text
        for name in ("viewer", "outsider", "unknown"):
            assert client.delete(f"/v1/shares/{share['id']}", headers=accounts[name]["headers"]).status_code == 403
        assert client.delete(f"/v1/shares/{share['id']}", headers=accounts["member"]["headers"]).status_code == 204
        assert client.get(f"/v1/public/shares/{share['token']}").status_code in (403, 404, 410)
        assert client.get(route, headers=accounts["owner"]["headers"]).json()[0]["revoked_at"] is not None


def test_job_creation_requires_writer(accounts, project):
    with SessionLocal() as db:
        asset = Asset(
            project_id=project["id"],
            object_key="ready-image",
            filename="image.jpg",
            size=1,
            content_type="image/jpeg",
            status="READY",
        )
        db.add(asset)
        db.commit()
        asset_id = asset.id
    route = f"/v1/projects/{project['id']}/jobs"
    with TestClient(app) as client:
        for name in ("viewer", "outsider", "unknown"):
            assert (
                client.post(route, headers=accounts[name]["headers"], json={"asset_ids": [asset_id]}).status_code == 403
            )
        assert (
            client.post(route, headers=accounts["member"]["headers"], json={"asset_ids": [asset_id]}).status_code == 201
        )


@pytest.mark.parametrize("status", ["QUEUED", "LEASED", "RUNNING"])
def test_active_jobs_prevent_project_deletion(accounts, project, status):
    with SessionLocal() as db:
        db.add(ReconstructionJob(project_id=project["id"], profile="balanced", status=status))
        db.commit()
    with TestClient(app) as client:
        route = f"/v1/projects/{project['id']}"
        assert client.delete(route, headers=accounts["owner"]["headers"]).status_code == 409
        assert client.get(route, headers=accounts["owner"]["headers"]).status_code == 200


def test_event_resume_preserves_terminal_reconstruction(accounts, project):
    stage_ids = [f"page-stage-{index:03d}" for index in range(205)]
    with SessionLocal() as db:
        job = ReconstructionJob(project_id=project["id"], profile="balanced", status="SUCCEEDED")
        db.add(job)
        db.flush()
        time = datetime(2026, 1, 1, tzinfo=UTC)
        db.add_all(
            JobStage(id=stage_id, job_id=job.id, stage="training", status="success", created_at=time)
            for stage_id in reversed(stage_ids)
        )
        reconstruction = Reconstruction(project_id=project["id"], job_id=job.id, version=1)
        db.add(reconstruction)
        db.commit()
        job_id, reconstruction_id = job.id, reconstruction.id
    page_queries = []

    def count_pages(conn, cursor, statement, parameters, context, executemany):
        if "FROM job_stages" in statement and "ORDER BY" in statement:
            page_queries.append(statement)

    event.listen(engine, "before_cursor_execute", count_pages)
    try:
        with TestClient(app) as client:
            route = f"/v1/jobs/{job_id}/events"
            owner = accounts["owner"]["headers"]
            initial = client.get(route, headers=owner)
            assert initial.status_code == 200
            assert initial.text.count("event: snapshot") == 0
            assert [line[4:] for line in initial.text.splitlines() if line.startswith("id: ")] == stage_ids
            response = client.get(route, params={"lastEventId": stage_ids[99]}, headers=owner)
            assert response.status_code == 200
            assert response.text.count("event: snapshot") == 0
            assert [line[4:] for line in response.text.splitlines() if line.startswith("id: ")] == stage_ids[100:]
            assert response.text.count("event: final") == 1
            final = response.text.strip().split("\n\n")[-1]
            assert final.startswith("event: final")
            assert json.loads(final.split("\ndata: ", 1)[1])["reconstruction_id"] == reconstruction_id
            assert client.get(route, params={"lastEventId": "missing"}, headers=owner).status_code == 422
            assert client.get(route, headers=accounts["outsider"]["headers"]).status_code == 403
    finally:
        event.remove(engine, "before_cursor_execute", count_pages)
    assert len(page_queries) == 5 and all("LIMIT" in statement for statement in page_queries)


def test_expired_lease_finish_uses_post_lock_observation(accounts, project, monkeypatch):
    cutoff = datetime(2026, 1, 1, tzinfo=UTC)
    cancel_time = cutoff + timedelta(seconds=5)
    finish_time = cutoff + timedelta(seconds=10)
    monkeypatch.setattr(main, "now", lambda: finish_time)
    with SessionLocal.begin() as db:
        db.add(
            ReconstructionJob(
                id="late-cancel",
                project_id=project["id"],
                profile="fast",
                status="RUNNING",
                attempt=1,
                leased_by="w1",
                lease_expires_at=cutoff - timedelta(seconds=1),
                cancel_requested_at=cancel_time,
                started_at=cutoff - timedelta(minutes=1),
            )
        )
    with SessionLocal.begin() as db:
        main.recover_expired_leases(db, cutoff)
    with TestClient(app) as client:
        job = client.get("/v1/jobs/late-cancel", headers=accounts["owner"]["headers"]).json()
    assert job["status"] == "CANCELLED"
    assert job["cancel_requested"] is True
    assert job["finished_at"] == finish_time.isoformat()


def test_lease_invalid_input_finish_uses_transition_time(accounts, project, monkeypatch):
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    settings.cache_clear()
    cutoff = datetime(2026, 1, 2, tzinfo=UTC)
    finish_time = cutoff + timedelta(seconds=10)
    calls: list[datetime] = []

    def clock() -> datetime:
        calls.append(cutoff)
        return cutoff if len(calls) == 1 else finish_time

    monkeypatch.setattr(main, "now", clock)
    try:
        with SessionLocal.begin() as db:
            db.add(ReconstructionJob(id="missing-assets", project_id=project["id"], profile="fast", status="QUEUED"))
            db.add(
                JobStage(
                    job_id="missing-assets",
                    stage="queued",
                    status="success",
                    message=json.dumps(["missing-asset"]),
                )
            )
        with TestClient(app) as client:
            leased = client.post(
                "/v1/worker/lease",
                headers={"Authorization": "Bearer worker-test-token", "X-Worker-Id": "missing-worker"},
            )
            assert leased.status_code == 200 and leased.json()["job"] is None
            job = client.get("/v1/jobs/missing-assets", headers=accounts["owner"]["headers"]).json()
        assert job["status"] == "FAILED" and job["error_code"] == "INVALID_INPUT"
        assert job["started_at"] is None
        assert job["finished_at"] == finish_time.isoformat()
    finally:
        settings.cache_clear()


def test_event_snapshots_follow_lifecycle_changes_without_duplicates(accounts, project):
    from rescene_api import main as main_module

    started = datetime(2026, 1, 1, 2, tzinfo=UTC)
    with SessionLocal() as db:
        job = ReconstructionJob(
            project_id=project["id"], profile="fast", status="RUNNING", attempt=1, started_at=started
        )
        db.add(job)
        db.commit()
        job_id = job.id

    def read(state):
        return main_module._event_batch(job_id, None, 100, state)

    def snapshots(events):
        return [event for event in events if event.startswith("event: snapshot")]

    events, _, terminal, rows, state = read(None)
    assert terminal is False and rows == 0
    assert len(snapshots(events)) == 1 and "id:" not in events[0]
    payload = json.loads(events[0].split("\ndata: ", 1)[1])
    assert payload["status"] == "RUNNING"
    assert payload["attempt"] == 1 and payload["started_at"] == started.isoformat()
    assert payload["finished_at"] is None

    with SessionLocal.begin() as db:
        job = db.get(ReconstructionJob, job_id)
        job.progress = 0.8
        job.heartbeat_at = started + timedelta(seconds=30)
    events, _, terminal, rows, state = read(state)
    assert terminal is False and rows == 0
    assert snapshots(events) == []

    second_start = started + timedelta(minutes=1)
    with SessionLocal.begin() as db:
        job = db.get(ReconstructionJob, job_id)
        job.attempt = 2
        job.started_at = second_start
    events, _, terminal, rows, state = read(state)
    assert terminal is False and rows == 0
    assert len(snapshots(events)) == 1
    payload = json.loads(events[0].split("\ndata: ", 1)[1])
    assert payload["attempt"] == 2 and payload["started_at"] == second_start.isoformat()

    finished = second_start + timedelta(minutes=1)
    with SessionLocal.begin() as db:
        job = db.get(ReconstructionJob, job_id)
        job.status = "SUCCEEDED"
        job.finished_at = finished
        job.progress = 1.0
    events, _, terminal, rows, state = read(state)
    assert terminal is True and rows == 0
    assert snapshots(events) == []
    finals = [event for event in events if event.startswith("event: final")]
    assert len(finals) == 1
    payload = json.loads(finals[0].split("\ndata: ", 1)[1])
    assert payload["status"] == "SUCCEEDED" and payload["finished_at"] == finished.isoformat()

    # A new attempt replays the stages persisted by the previous one. Full pages
    # are stage-only and must not advance snapshot state; only the caught-up tail
    # carries the authoritative current snapshot, after those older rows.
    replay_started = started + timedelta(minutes=2)
    replay_stage_time = replay_started + timedelta(seconds=1)
    replay_progress = 0.15
    with SessionLocal() as db:
        replay_job = ReconstructionJob(
            project_id=project["id"],
            profile="fast",
            status="RUNNING",
            attempt=2,
            progress=0.75,
            current_stage="training",
            started_at=replay_started,
        )
        db.add(replay_job)
        db.flush()
        replay_ids = [f"replay-stage-{index:03d}" for index in range(205)]
        db.add_all(
            JobStage(
                id=stage_id,
                job_id=replay_job.id,
                stage="training",
                status="running",
                progress=replay_progress,
                created_at=replay_stage_time + timedelta(seconds=index),
            )
            for index, stage_id in enumerate(replay_ids)
        )
        db.commit()
        replay_job_id = replay_job.id

    def read_replay(cursor, state):
        return main_module._event_batch(replay_job_id, cursor, 100, state)

    replay_cursor = None
    replay_state = None
    for _ in range(2):
        events, replay_cursor, terminal, rows, replay_state = read_replay(replay_cursor, replay_state)
        assert terminal is False and rows == 100
        assert replay_state is None
        assert snapshots(events) == []
        assert len(events) == 100 and all(event.startswith("id: replay-stage-") for event in events)

    events, replay_cursor, terminal, rows, replay_state = read_replay(replay_cursor, replay_state)
    assert terminal is False and rows == 5
    assert len(events) == 6 and len(snapshots(events)) == 1 and events[-1].startswith("event: snapshot")
    assert "id:" not in events[-1]
    tail_payload = json.loads(events[-1].split("\ndata: ", 1)[1])
    assert tail_payload["attempt"] == 2 and tail_payload["progress"] == 0.75
    tail_stage = json.loads(events[0].split("\ndata: ", 1)[1])
    assert tail_stage["progress"] != tail_payload["progress"]

    events, replay_cursor, terminal, rows, replay_state = read_replay(replay_cursor, replay_state)
    assert terminal is False and rows == 0 and snapshots(events) == []

    replay_finished = replay_started + timedelta(minutes=5)
    with SessionLocal.begin() as db:
        replay_job = db.get(ReconstructionJob, replay_job_id)
        replay_job.status = "SUCCEEDED"
        replay_job.progress = 1.0
        replay_job.finished_at = replay_finished
    events, replay_cursor, terminal, rows, replay_state = read_replay(replay_cursor, replay_state)
    assert terminal is True and rows == 0 and snapshots(events) == []
    finals = [event for event in events if event.startswith("event: final")]
    assert len(finals) == 1
    assert json.loads(finals[0].split("\ndata: ", 1)[1])["finished_at"] == replay_finished.isoformat()


def test_event_reads_run_off_the_event_loop(accounts, project, monkeypatch):
    from rescene_api import main as main_module
    from rescene_api.db import SessionLocal
    from rescene_api.models import JobStage, ReconstructionJob

    with SessionLocal() as db:
        job = ReconstructionJob(project_id=project["id"], profile="balanced", status="SUCCEEDED")
        db.add(job)
        db.flush()
        db.add(JobStage(job_id=job.id, stage="queued", status="success"))
        db.commit()
        job_id = job.id

    seen: list[bool] = []
    original = main_module._event_batch

    def wrapped(*args, **kwargs):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen.append(True)
        else:
            seen.append(False)
        return original(*args, **kwargs)

    monkeypatch.setattr(main_module, "_event_batch", wrapped)
    with TestClient(app) as client:
        response = client.get(f"/v1/jobs/{job_id}/events", headers=accounts["owner"]["headers"])

    assert response.status_code == 200
    assert "event: final" in response.text
    assert seen and all(seen), "the batch reader ran on the event-loop thread"


def _asgi_scope(path: str, headers: dict[str, str], query: bytes = b"") -> dict[str, object]:
    raw_headers = [(b"host", b"testserver")]
    raw_headers.extend((name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers.items())
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "root_path": "",
        "query_string": query,
        "headers": raw_headers,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "state": {},
    }


class _AsgiHarness:
    """Drive the FastAPI ASGI app without HTTPX buffering a live event stream."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def request(self, path: str, headers: dict[str, str], query: bytes = b"") -> tuple[int, dict[str, str], bytes]:
        future = asyncio.run_coroutine_threadsafe(self._request(path, headers, query), self.loop)
        return future.result(timeout=10)

    async def _request(self, path: str, headers: dict[str, str], query: bytes) -> tuple[int, dict[str, str], bytes]:
        status: int | None = None
        response_headers: dict[str, str] = {}
        body = bytearray()
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                response_headers.update(
                    (name.decode("latin-1"), value.decode("latin-1")) for name, value in message.get("headers", [])
                )
            elif message["type"] == "http.response.body":
                body.extend(message.get("body", b""))

        await asyncio.wait_for(app(_asgi_scope(path, headers, query), receive, send), timeout=5)
        assert status is not None, "response did not start"
        return status, response_headers, bytes(body)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=3)
        assert not self.thread.is_alive(), "ASGI loop did not stop"
        self.loop.close()


class _HeldStream:
    """One accepted SSE request held open until disconnect is requested."""

    def __init__(self, harness: _AsgiHarness, path: str, headers: dict[str, str]) -> None:
        self.harness = harness
        self.started = threading.Event()
        self.frame = threading.Event()
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.disconnect_event: asyncio.Event | None = None
        self._future = asyncio.run_coroutine_threadsafe(self._run(path, headers), harness.loop)

    async def _run(self, path: str, headers: dict[str, str]) -> None:
        self.disconnect_event = asyncio.Event()
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self.disconnect_event.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                self.status = message["status"]
                self.headers = {
                    name.decode("latin-1"): value.decode("latin-1") for name, value in message.get("headers", [])
                }
                self.started.set()
            elif message["type"] == "http.response.body" and message.get("body"):
                self.frame.set()

        await app(_asgi_scope(path, headers), receive, send)

    def disconnect(self) -> None:
        if self.disconnect_event is None:
            self.started.wait(2)
        if self.disconnect_event is not None:
            self.harness.loop.call_soon_threadsafe(self.disconnect_event.set)
        self._future.result(timeout=5)


def _running_job(project_id: str) -> str:
    with SessionLocal() as db:
        job = ReconstructionJob(project_id=project_id, profile="fast", status="RUNNING")
        db.add(job)
        db.commit()
        return job.id


def test_job_event_capacity_rejects_per_user_and_process_limits(accounts, project, monkeypatch):
    from rescene_api import main as main_module
    from rescene_api.job_event_stream import JobEventAdmission

    admission = JobEventAdmission(limit=2, per_user=1)
    monkeypatch.setattr(main_module, "job_event_admission", admission)
    job_id = _running_job(project["id"])
    route = f"/v1/jobs/{job_id}/events"
    owner = accounts["owner"]["headers"]
    member = accounts["member"]["headers"]
    viewer = accounts["viewer"]["headers"]
    harness = _AsgiHarness()
    streams: list[_HeldStream] = []
    try:
        owner_stream = _HeldStream(harness, route, owner)
        streams.append(owner_stream)
        assert owner_stream.started.wait(2), "owner stream did not start"
        assert owner_stream.status == 200
        assert owner_stream.headers["content-type"].startswith("text/event-stream")
        assert owner_stream.frame.wait(2), "owner stream produced no frame"

        status, headers, body = harness.request(route, owner)
        assert status == 429
        assert headers["x-error-code"] == "job.events_capacity"
        assert headers["cache-control"] == "no-store"
        assert headers["content-type"].startswith("application/json")
        assert "text/event-stream" not in headers["content-type"]
        assert json.loads(body) == {"detail": "Too many job event streams"}
        assert harness.request(route, owner, b"lastEventId=missing")[0] == 422
        assert harness.request(route, accounts["outsider"]["headers"])[0] == 403

        member_stream = _HeldStream(harness, route, member)
        streams.append(member_stream)
        assert member_stream.started.wait(2), "member stream did not start"
        assert member_stream.status == 200
        assert member_stream.frame.wait(2), "member stream produced no frame"

        status, headers, _ = harness.request(route, viewer)
        assert status == 429
        assert headers["x-error-code"] == "job.events_capacity"
        _, cors_headers, _ = harness.request(route, {**viewer, "Origin": "http://localhost:3000"})
        assert "X-Error-Code" in cors_headers.get("access-control-expose-headers", "")

        member_stream.disconnect()
        assert admission.active == 1
        viewer_stream = _HeldStream(harness, route, viewer)
        streams.append(viewer_stream)
        assert viewer_stream.started.wait(2), "freed slot was not admitted"
        assert viewer_stream.status == 200
        assert viewer_stream.frame.wait(2), "viewer stream produced no frame"

        viewer_stream.disconnect()
        owner_stream.disconnect()
        assert admission.active == 0
        fresh = _HeldStream(harness, route, owner)
        streams.append(fresh)
        assert fresh.started.wait(2), "fresh stream was not admitted"
        assert fresh.frame.wait(2), "fresh stream produced no frame"
    finally:
        for stream in streams:
            with suppress(Exception):
                stream.disconnect()
        harness.close()


def test_job_event_capacity_is_released_after_terminal_stream(accounts, project, monkeypatch):
    from rescene_api import main as main_module
    from rescene_api.job_event_stream import JobEventAdmission

    admission = JobEventAdmission(limit=1, per_user=1)
    monkeypatch.setattr(main_module, "job_event_admission", admission)
    with SessionLocal() as db:
        job = ReconstructionJob(project_id=project["id"], profile="fast", status="SUCCEEDED")
        db.add(job)
        db.commit()
        job_id = job.id

    route = f"/v1/jobs/{job_id}/events"
    harness = _AsgiHarness()
    try:
        status, _, body = harness.request(route, accounts["owner"]["headers"])
        assert status == 200
        assert b"event: final" in body
        status, _, body = harness.request(route, accounts["owner"]["headers"])
        assert status == 200
        assert b"event: final" in body
    finally:
        harness.close()


@pytest.mark.parametrize("worker_fails", [False, True])
def test_job_event_capacity_waits_for_detached_worker(accounts, project, monkeypatch, worker_fails):
    from rescene_api import main as main_module
    from rescene_api.job_event_stream import JobEventAdmission

    admission = JobEventAdmission(limit=1, per_user=1)
    monkeypatch.setattr(main_module, "job_event_admission", admission)
    job_id = _running_job(project["id"])
    route = f"/v1/jobs/{job_id}/events"
    owner = accounts["owner"]["headers"]
    worker_started = threading.Event()
    worker_release = threading.Event()
    worker_released = threading.Event()
    original = main_module._event_batch
    original_release = admission.release
    batch_calls = 0

    def blocked_batch(*args, **kwargs):
        nonlocal batch_calls
        batch_calls += 1
        worker_started.set()
        assert worker_release.wait(5), "worker barrier timed out"
        if worker_fails and batch_calls == 1:
            raise RuntimeError("simulated batch failure")
        return original(*args, **kwargs)

    def tracked_release(user_id: str) -> None:
        original_release(user_id)
        worker_released.set()

    monkeypatch.setattr(main_module, "_event_batch", blocked_batch)
    monkeypatch.setattr(admission, "release", tracked_release)
    harness = _AsgiHarness()
    stream: _HeldStream | None = None
    try:
        stream = _HeldStream(harness, route, owner)
        assert stream.started.wait(2), "response did not start"
        assert worker_started.wait(2), "worker did not start"
        assert admission.active == 1
        assert harness.request(route, owner)[0] == 429

        stream.disconnect()
        # The response is gone but its detached read still owns the slot.
        assert admission.active == 1
        assert harness.request(route, owner)[0] == 429
        worker_release.set()
        assert worker_released.wait(2), "detached read did not release the slot"
        assert admission.active == 0

        fresh = _HeldStream(harness, route, owner)
        try:
            assert fresh.started.wait(2), "fresh stream was not admitted"
            assert fresh.frame.wait(2), "fresh stream produced no frame"
        finally:
            with suppress(Exception):
                fresh.disconnect()
    finally:
        worker_release.set()
        if stream is not None:
            with suppress(Exception):
                stream.disconnect()
        harness.close()


def test_job_event_response_releases_when_header_send_fails():
    from starlette.responses import ClientDisconnect

    from rescene_api.job_event_stream import JobEventAdmission, JobEventStreamingResponse

    admission = JobEventAdmission(limit=1, per_user=1)

    async def stream():
        yield "data: never sent\n\n"

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        raise OSError("client disconnected")

    response = JobEventStreamingResponse(
        stream(), admission=admission, user_id="user-1", media_type="text/event-stream"
    )
    with pytest.raises(ClientDisconnect):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert admission.active == 0
    assert admission.reserve("user-1")
    admission.release("user-1")


def test_job_event_admission_uses_stricter_bound():
    from rescene_api.job_event_stream import JobEventAdmission

    process_bound = JobEventAdmission(limit=2, per_user=5)
    assert process_bound.reserve("a")
    assert process_bound.reserve("b")
    assert not process_bound.reserve("c")
    process_bound.release("a")
    process_bound.release("b")
    assert process_bound.active == 0

    account_bound = JobEventAdmission(limit=5, per_user=1)
    assert account_bound.reserve("a")
    assert not account_bound.reserve("a")
    assert account_bound.reserve("b")
    account_bound.release("a")
    account_bound.release("b")
    assert account_bound.active == 0


def test_invalid_input_retry_preserves_original_failure(accounts, project):
    with SessionLocal.begin() as db:
        db.add_all(
            [
                ReconstructionJob(
                    id="bad-input",
                    project_id=project["id"],
                    profile="fast",
                    status="FAILED",
                    error_code="INVALID_INPUT",
                    error_message="Unreadable image",
                    attempt=1,
                ),
                ReconstructionJob(id="recoverable", project_id=project["id"], profile="fast", status="FAILED"),
            ]
        )
    with TestClient(app) as client:
        owner = accounts["owner"]["headers"]
        path = "/v1/jobs/bad-input"
        before = client.get(path, headers=owner).json()
        response = client.post(path + "/retry", headers=owner)
        assert response.status_code == 409
        assert response.headers["X-Error-Code"] == "job.invalid_input"
        assert client.get(path, headers=owner).json() == before
        assert client.post(path + "/retry", headers=accounts["viewer"]["headers"]).status_code == 403
        assert client.post("/v1/jobs/recoverable/retry", headers=owner).json()["status"] == "QUEUED"
