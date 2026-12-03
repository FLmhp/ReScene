import asyncio
import base64
import csv
import hashlib
import hmac
import io
import json
import os
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import oss2
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import delete, event, func, select, update

from rescene_api import main
from rescene_api.auth import hash_email_code, hash_password, issue_token, verify_password
from rescene_api.config import Settings
from rescene_api.db import SessionLocal, engine
from rescene_api.main import app
from rescene_api.models import (
    Asset,
    AssetCleanup,
    AuditLog,
    EmailAuthCode,
    JobLog,
    JobStage,
    Notification,
    NotificationEmailOutbox,
    Project,
    ProjectInvitation,
    ProjectMember,
    Reconstruction,
    ReconstructionJob,
    ReservedLoginKey,
    Share,
    User,
    now,
)
from rescene_api.notification_outbox import drain_outbox
from rescene_api.ratelimit import limiter
from rescene_api.schemas import ChangePasswordRequest
from rescene_api.storage import OssStorage, TemporaryCredentials
from tests.notification_outbox import SmtpSink, decode_captured_message


@pytest.fixture
def disable_outbox_daemon(monkeypatch):
    """Prevent the async outbox daemon from racing with controlled drains."""

    async def _noop(_sessions):
        await asyncio.Event().wait()

    monkeypatch.setattr(main, "run_outbox", _noop)


@pytest.fixture
def smtp_sink(monkeypatch, disable_outbox_daemon):
    """Yield a running loopback SMTP sink and configure the app to use it."""
    monkeypatch.setenv("RESCENE_SMTP_SECURITY", "none")
    monkeypatch.setenv("RESCENE_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("RESCENE_SMTP_FROM", "notify@example.test")
    main.settings.cache_clear()
    sink = SmtpSink("127.0.0.1", 0)
    sink.start()
    try:
        monkeypatch.setenv("RESCENE_SMTP_PORT", str(sink.port))
        main.settings.cache_clear()
        yield sink
    finally:
        sink.stop()
        main.settings.cache_clear()


def test_login_project_and_worker_status(monkeypatch) -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="owner@example.com", password_hash=hash_password("correct-horse")))
            db.commit()

        login = client.post("/v1/auth/login", json={"email": "owner@example.com", "password": "correct-horse"})
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        created = client.post("/v1/projects", headers=headers, json={"name": "Golden Case"})
        assert created.status_code == 201
        assert client.get("/v1/projects", headers=headers).json()[0]["name"] == "Golden Case"
        assert client.get("/v1/workers/status", headers=headers).json() == {"online": False, "workers": []}
        with SessionLocal() as db:
            asset = Asset(
                project_id=created.json()["id"],
                object_key="projects/p/assets/a/original/image.jpg",
                filename="image.jpg",
                size=10,
                content_type="image/jpeg",
            )
            db.add(asset)
            db.commit()
        grant = TemporaryCredentials("id", "secret", "token", "later")
        monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(upload_credentials=lambda *_: grant))
        refreshed = client.post(f"/v1/assets/{asset.id}/upload-session", headers=headers)
        assert refreshed.status_code == 200
        assert refreshed.json()["object_key"] == asset.object_key


def test_projects_require_authentication() -> None:
    with TestClient(app) as client:
        assert client.get("/v1/projects").status_code == 401


def test_video_job_fencing_cancellation_and_session_revocation(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    main.settings.cache_clear()
    grant = TemporaryCredentials("id", "secret", "token", "later")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: grant))
    try:
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.add(User(email="queue@example.com", password_hash=hash_password("correct-horse")))
                db.add(User(email="isolated@example.com", password_hash=hash_password("correct-horse")))
                db.commit()
            login = client.post("/v1/auth/login", json={"email": "queue@example.com", "password": "correct-horse"})
            user = {"Authorization": f"Bearer {login.json()['access_token']}"}
            worker = {"Authorization": "Bearer worker-test-token", "X-Worker-Id": "test-worker"}
            project_id = client.post("/v1/projects", headers=user, json={"name": "Video"}).json()["id"]
            outsider = client.post(
                "/v1/auth/login", json={"email": "isolated@example.com", "password": "correct-horse"}
            )
            outsider_headers = {"Authorization": f"Bearer {outsider.json()['access_token']}"}
            assert client.get(f"/v1/projects/{project_id}", headers=outsider_headers).status_code == 403
            with SessionLocal() as db:
                video = Asset(
                    project_id=project_id,
                    object_key="video",
                    filename="clip.mp4",
                    size=10,
                    content_type="video/mp4",
                    status="READY",
                    sha256="a" * 64,
                )
                image = Asset(
                    project_id=project_id,
                    object_key="photo",
                    filename="photo.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status="READY",
                )
                db.add_all([video, image])
                db.commit()
            route = f"/v1/projects/{project_id}/jobs"
            assert client.post(route, headers=user, json={"asset_ids": [video.id, image.id]}).status_code == 422
            job_id = client.post(route, headers=user, json={"asset_ids": [video.id]}).json()["id"]
            first = client.post("/v1/worker/lease", headers=worker).json()["job"]
            assert first["assets"][0]["sha256"] == "a" * 64
            assert first["attempt"] == 1
            assert client.post("/v1/worker/lease", headers=worker).json()["job"] is None
            with SessionLocal() as db:
                db.get(ReconstructionJob, job_id).lease_expires_at = now() - timedelta(seconds=1)
                db.commit()
            second = client.post("/v1/worker/lease", headers=worker).json()["job"]
            assert second["job_id"] == job_id and second["attempt"] == 2
            endpoint = f"/v1/worker/jobs/{job_id}"
            for attempt, expected in [("1", 409), ("2", 200)]:
                response = client.post(
                    f"{endpoint}/heartbeat", headers={**worker, "X-Lease-Attempt": attempt}, json={"progress": 0}
                )
                assert response.status_code == expected
            assert client.post(f"/v1/jobs/{job_id}/cancel", headers=user).status_code == 200
            failure = client.post(
                f"{endpoint}/fail",
                headers={**worker, "X-Lease-Attempt": "2"},
                json={"error_code": "CANCELLED", "error_message": "cancelled"},
            )
            assert failure.json()["status"] == "CANCELLED"
            assert client.post(f"/v1/jobs/{job_id}/retry", headers=user).status_code == 200
            third = client.post("/v1/worker/lease", headers=worker).json()["job"]
            assert third["attempt"] == 3
            completion = {
                "artifacts": [
                    {
                        "kind": kind,
                        "object_key": f"{third['output_prefix']}artifacts/{kind}/result",
                        "sha256": "a" * 64,
                        "size": 10,
                        "content_type": "application/octet-stream",
                    }
                    for kind in ("spz", "ply", "metrics", "report")
                ]
            }
            attempt_headers = {**worker, "X-Lease-Attempt": "3"}
            with SessionLocal() as db:
                db.get(ReconstructionJob, job_id).error_code = "WORKER_LEASE_EXPIRED"
                db.commit()
            first_completion = client.post(f"{endpoint}/complete", headers=attempt_headers, json=completion)
            replay = client.post(f"{endpoint}/complete", headers=attempt_headers, json=completion)
            assert first_completion.status_code == replay.status_code == 200
            assert first_completion.json() == replay.json()
            with SessionLocal() as db:
                recovered = db.get(ReconstructionJob, job_id)
                assert recovered.error_code is None
                recovered.error_code = "WORKER_LEASE_EXPIRED"
                recovered.error_message = "Worker heartbeat expired"
                db.commit()
            recovered_view = client.get(f"/v1/jobs/{job_id}", headers=user).json()
            assert recovered_view["status"] == "SUCCEEDED"
            assert recovered_view["error_code"] is None and recovered_view["error_message"] is None
            completion["artifacts"][0]["sha256"] = "b" * 64
            assert client.post(f"{endpoint}/complete", headers=attempt_headers, json=completion).status_code == 409
            assert client.post("/v1/auth/logout", headers=user).status_code == 204
            assert client.get("/v1/projects", headers=user).status_code == 401
    finally:
        main.settings.cache_clear()


def test_post_object_policy_is_bound_to_one_key() -> None:
    config = Settings(
        database_url="sqlite://",
        jwt_secret="test-secret-that-is-at-least-32-bytes",
        jwt_ttl_minutes=60,
        worker_token="worker",
        cors_origins=(),
        admin_email=None,
        admin_password_file=None,
        oss_endpoint="oss-cn-beijing.aliyuncs.com",
        oss_region="oss-cn-beijing",
        oss_bucket="rescene-test",
        oss_access_key_id="access-id",
        oss_access_key_secret="access-secret",
        oss_role_arn="acs:ram::1:role/rescene",
    )
    backend = OssStorage(config)

    credentials = TemporaryCredentials(
        access_key_id="STS.access-id",
        access_key_secret="temporary-secret",
        security_token="security-token",
        expiration="2026-11-10T06:00:00Z",
    )

    fields = backend.post_fields("projects/p/assets/a/original/kitchen.jpg", 4096, credentials)

    policy = json.loads(base64.b64decode(fields["policy"]))
    assert ["eq", "$key", "projects/p/assets/a/original/kitchen.jpg"] in policy["conditions"]
    assert ["content-length-range", 1, 4096] in policy["conditions"]
    signature = base64.b64encode(hmac.new(b"temporary-secret", fields["policy"].encode(), hashlib.sha1).digest())
    assert fields["signature"] == signature.decode()
    assert fields["OSSAccessKeyId"] == "STS.access-id"
    assert fields["x-oss-security-token"] == "security-token"
    assert backend.post_target() == "https://rescene-test.oss-cn-beijing.aliyuncs.com"


def test_post_upload_session_targets_the_mini_program_flow(monkeypatch) -> None:
    monkeypatch.setattr(
        main,
        "storage",
        lambda: SimpleNamespace(
            post_target=lambda: "https://rescene-test.oss-cn-beijing.aliyuncs.com",
            upload_credentials=lambda key, session: TemporaryCredentials(
                access_key_id="STS.access-id",
                access_key_secret="temporary-secret",
                security_token="security-token",
                expiration="2026-11-10T06:00:00Z",
            ),
            post_fields=lambda key, size, credentials: {
                "key": key,
                "policy": "signed",
                "x-oss-security-token": credentials.security_token,
                "success_action_status": "200",
            },
        ),
    )
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="mini@example.com", password_hash=hash_password("correct-horse")))
            db.commit()
        login = client.post("/v1/auth/login", json={"email": "mini@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Mini"}).json()["id"]
        route = f"/v1/projects/{project_id}/assets/upload-session"
        payload = {
            "filename": "kitchen.jpg",
            "size": 2048,
            "content_type": "image/jpeg",
            "sha256": "a" * 64,
            "mode": "post",
        }

        created = client.post(route, headers=headers, json=payload)

        assert created.status_code == 201
        grant = created.json()
        assert grant["mode"] == "post"
        assert grant["url"].startswith("https://")
        assert grant["fields"]["key"] == grant["object_key"]
        assert grant["fields"]["x-oss-security-token"] == "security-token"
        refreshed = client.post(f"/v1/assets/{grant['asset_id']}/upload-session?mode=post", headers=headers)
        assert refreshed.status_code == 200
        assert refreshed.json()["mode"] == "post"
        assert client.post(route, headers=headers, json={**payload, "size": 6 * 1024**3}).status_code == 422


def test_registration_normalizes_email_and_signs_in() -> None:
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": " New@Example.com ", "password": "correct-horse"})
        assert created.status_code == 201
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        assert client.get("/v1/auth/me", headers=headers).json()["email"] == "new@example.com"
        duplicate = client.post("/v1/auth/register", json={"email": "new@example.com", "password": "correct-horse"})
        assert duplicate.status_code == 409
        login = client.post("/v1/auth/login", json={"email": "new@example.com", "password": "correct-horse"})
        assert login.status_code == 200
    with SessionLocal() as db:
        assert db.query(User).filter(User.email == "new@example.com").count() == 1


def test_registration_rejects_invalid_input() -> None:
    with TestClient(app) as client:
        short = client.post("/v1/auth/register", json={"email": "short@example.com", "password": "short"})
        assert short.status_code == 422
        malformed = client.post("/v1/auth/register", json={"email": "not-an-email", "password": "correct-horse"})
        assert malformed.status_code == 422
    with SessionLocal() as db:
        assert db.query(User).count() == 0


def test_username_historical_nonstandard_email_login_precedence() -> None:
    """Legacy accounts whose email lacks '@' keep exact legacy login and also resolve through identifier."""
    with TestClient(app) as client:
        with SessionLocal() as db:
            legacy = User(email="legacyid", password_hash=hash_password("correct-horse"))
            db.add(legacy)
            db.commit()

        legacy_format = client.post("/v1/auth/login", json={"email": "legacyid", "password": "correct-horse"})
        assert legacy_format.status_code == 200

        new_format = client.post("/v1/auth/login", json={"identifier": "legacyid", "password": "correct-horse"})
        assert new_format.status_code == 200

        legacy_me = client.get(
            "/v1/auth/me",
            headers={"Authorization": f"Bearer {legacy_format.json()['access_token']}"},
        )
        new_me = client.get(
            "/v1/auth/me",
            headers={"Authorization": f"Bearer {new_format.json()['access_token']}"},
        )
        assert legacy_me.json()["id"] == new_me.json()["id"]
        assert legacy_me.json()["username"] is None
        assert legacy_me.json()["avatar_revision"] is None

        # Login requests must carry exactly one of email or identifier.
        both = client.post(
            "/v1/auth/login",
            json={"email": "legacyid", "identifier": "legacyid", "password": "correct-horse"},
        )
        assert both.status_code == 422
        neither = client.post("/v1/auth/login", json={"password": "correct-horse"})
        assert neither.status_code == 422


def test_username_reserved_namespace_blocks_claims() -> None:
    """reserved_login_keys entries block username claims even when no account currently uses them."""
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "claimer@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        with SessionLocal() as db:
            db.add(ReservedLoginKey(key="legacyid"))
            db.commit()

        blocked = client.patch("/v1/auth/me", headers=headers, json={"username": "legacyid"})
        assert blocked.status_code == 409
        assert blocked.headers["x-error-code"] == "auth.username_taken"

        # A non-reserved name still works.
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "AllowedName"}).status_code == 200


def test_username_uniqueness_includes_inactive_and_nfkc() -> None:
    """Username namespace is shared by active and inactive accounts; NFKC and ASCII case fold collide."""
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            db.add(admin)
            db.commit()
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {root.json()['access_token']}"}

        first = client.post("/v1/auth/register", json={"email": "first@example.com", "password": "correct-horse"})
        assert first.status_code == 201
        first_headers = {"Authorization": f"Bearer {first.json()['access_token']}"}
        assert client.patch("/v1/auth/me", headers=first_headers, json={"username": "AlphaUser"}).status_code == 200

        second = client.post("/v1/auth/register", json={"email": "second@example.com", "password": "correct-horse"})
        second_headers = {"Authorization": f"Bearer {second.json()['access_token']}"}

        # Case-fold collision.
        conflict_case = client.patch("/v1/auth/me", headers=second_headers, json={"username": "alphauser"})
        assert conflict_case.status_code == 409
        assert conflict_case.headers["x-error-code"] == "auth.username_taken"

        # NFKC fullwidth collision.
        conflict_nfkc = client.patch("/v1/auth/me", headers=second_headers, json={"username": "ＡｌｐｈａＵｓｅｒ"})
        assert conflict_nfkc.status_code == 409
        assert conflict_nfkc.headers["x-error-code"] == "auth.username_taken"

        # Deactivate the first account; the name is still reserved across the whole namespace.
        first_id = client.get("/v1/auth/me", headers=first_headers).json()["id"]
        assert client.patch(f"/v1/users/{first_id}", headers=admin_headers, json={"active": False}).status_code == 200
        still_taken = client.patch("/v1/auth/me", headers=second_headers, json={"username": "ALPHAUSER"})
        assert still_taken.status_code == 409
        assert still_taken.headers["x-error-code"] == "auth.username_taken"

        # A brand new account also cannot claim the name.
        third = client.post("/v1/auth/register", json={"email": "third@example.com", "password": "correct-horse"})
        third_headers = {"Authorization": f"Bearer {third.json()['access_token']}"}
        assert client.patch("/v1/auth/me", headers=third_headers, json={"username": "alphauser"}).status_code == 409


def test_username_rename_frees_old_and_preserves_session() -> None:
    """Renaming frees the old identifier, binds the new one, and preserves the current session and email login."""
    with TestClient(app) as client:
        first = client.post("/v1/auth/register", json={"email": "first@example.com", "password": "correct-horse"})
        first_headers = {"Authorization": f"Bearer {first.json()['access_token']}"}
        assert client.patch("/v1/auth/me", headers=first_headers, json={"username": "OriginalName"}).status_code == 200

        second = client.post("/v1/auth/register", json={"email": "second@example.com", "password": "correct-horse"})
        second_headers = {"Authorization": f"Bearer {second.json()['access_token']}"}

        renamed = client.patch("/v1/auth/me", headers=first_headers, json={"username": "NewName"})
        assert renamed.status_code == 200
        assert renamed.json()["username"] == "NewName"

        # Old identifier no longer works.
        assert (
            client.post("/v1/auth/login", json={"identifier": "originalname", "password": "correct-horse"}).status_code
            == 401
        )

        # New identifier works.
        assert (
            client.post("/v1/auth/login", json={"identifier": "newname", "password": "correct-horse"}).status_code
            == 200
        )

        # The old name is now available to another account.
        assert client.patch("/v1/auth/me", headers=second_headers, json={"username": "OriginalName"}).status_code == 200

        # The renaming account's session is still valid.
        me = client.get("/v1/auth/me", headers=first_headers)
        assert me.status_code == 200
        assert me.json()["username"] == "NewName"

        # Email login keeps working after rename.
        assert (
            client.post("/v1/auth/login", json={"email": "first@example.com", "password": "correct-horse"}).status_code
            == 200
        )


def test_patch_me_username_validation() -> None:
    """PATCH /v1/auth/me only accepts a username and rejects invalid values."""
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "valid@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        # Valid usernames: ASCII letters/digits/_/- and CJK Unified Ideographs.
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "Valid_Name-123"}).status_code == 200
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "  山景_A  "}).status_code == 200
        updated = client.patch("/v1/auth/me", headers=headers, json={"username": "FinalName"})
        assert updated.status_code == 200
        assert updated.json()["username"] == "FinalName"
        assert updated.json()["avatar_revision"] is None

        # Blank and whitespace-only.
        assert client.patch("/v1/auth/me", headers=headers, json={"username": ""}).status_code == 422
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "   "}).status_code == 422

        # Too short / too long.
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "ab"}).status_code == 422
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "a" * 33}).status_code == 422

        # Disallowed characters and content.
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "a@b"}).status_code == 422
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "no spaces"}).status_code == 422
        assert client.patch("/v1/auth/me", headers=headers, json={"username": "___"}).status_code == 422

        # Extra fields are refused.
        assert (
            client.patch("/v1/auth/me", headers=headers, json={"username": "GoodName", "email": "x@y.com"}).status_code
            == 422
        )


def _encode_image(image: Image.Image, fmt: str, **kwargs: object) -> str:
    buf = io.BytesIO()
    image.save(buf, format=fmt, **kwargs)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _jpeg_base64(
    width: int,
    height: int,
    *,
    orientation: int | None = None,
    center_color: tuple[int, int, int] | None = None,
) -> str:
    image = Image.new("RGB", (width, height), "white")
    if center_color is not None:
        draw = ImageDraw.Draw(image)
        square = min(width, height) // 3
        left = (width - square) // 2
        top = (height - square) // 2
        draw.rectangle([left, top, left + square, top + square], fill=center_color)
    if orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = orientation
        return _encode_image(image, "JPEG", quality=85, exif=exif.tobytes())
    return _encode_image(image, "JPEG", quality=85)


def _png_base64(width: int, height: int, color: tuple[int, int, int, int]) -> str:
    return _encode_image(Image.new("RGBA", (width, height), color), "PNG")


def _large_jpeg_base64() -> str:
    # 25 million pixels, well under 1 MiB when encoded, to test the pixel limit.
    return _encode_image(Image.new("RGB", (5000, 5000), "gray"), "JPEG", quality=10)


def _animated_webp_base64() -> str:
    frames = [Image.new("RGB", (100, 100), color) for color in ("red", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=100)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_avatar_upload_valid_jpeg_exif_orientation_and_center_crop() -> None:
    """A non-square JPEG with EXIF orientation is cropped to a centered 192x192 square."""
    with TestClient(app) as client:
        created = client.post(
            "/v1/auth/register", json={"email": "avatarowner@example.com", "password": "correct-horse"}
        )
        assert created.status_code == 201
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        me = client.get("/v1/auth/me", headers=headers)
        user_id = me.json()["id"]

        image_b64 = _jpeg_base64(600, 400, orientation=6, center_color=(255, 0, 0))
        uploaded = client.post("/v1/auth/me/avatar", headers=headers, json={"image_base64": image_b64})
        assert uploaded.status_code == 200
        body = uploaded.json()
        assert body["avatar_revision"]
        assert "image_base64" not in body
        assert "jpeg_bytes" not in body

        fetched = client.get(f"/v1/users/{user_id}/avatar", headers=headers)
        assert fetched.status_code == 200
        assert fetched.headers["cache-control"] == "private, no-store"
        fetched_body = fetched.json()
        assert fetched_body["revision"] == body["avatar_revision"]

        out = Image.open(io.BytesIO(base64.b64decode(fetched_body["image_base64"])))
        assert out.size == (192, 192)
        assert out.mode == "RGB"
        assert out.getexif().get(0x0112) is None
        r, g, b = out.getpixel((96, 96))[:3]
        assert r > 200 and g < 50 and b < 50

        with SessionLocal() as db:
            assert db.scalar(select(AuditLog).where(AuditLog.action == "user.avatar.update")) is not None


def test_avatar_upload_transparent_png_composites_white() -> None:
    """A fully transparent PNG is composited onto white before encoding."""
    with TestClient(app) as client:
        created = client.post(
            "/v1/auth/register", json={"email": "transparentowner@example.com", "password": "correct-horse"}
        )
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        me = client.get("/v1/auth/me", headers=headers)
        user_id = me.json()["id"]

        uploaded = client.post(
            "/v1/auth/me/avatar", headers=headers, json={"image_base64": _png_base64(200, 200, (0, 0, 0, 0))}
        )
        assert uploaded.status_code == 200

        fetched = client.get(f"/v1/users/{user_id}/avatar", headers=headers)
        out = Image.open(io.BytesIO(base64.b64decode(fetched.json()["image_base64"])))
        assert out.size == (192, 192)
        assert out.mode == "RGB"
        assert out.getpixel((0, 0)) == (255, 255, 255)
        assert out.getpixel((191, 191)) == (255, 255, 255)


def test_avatar_upload_invalid_does_not_replace_existing_avatar() -> None:
    """Invalid bytes, byte limit, pixel limit and animation do not overwrite the stored avatar."""
    with TestClient(app) as client:
        created = client.post(
            "/v1/auth/register", json={"email": "replaceowner@example.com", "password": "correct-horse"}
        )
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        user_id = client.get("/v1/auth/me", headers=headers).json()["id"]

        valid_b64 = _jpeg_base64(300, 300, center_color=(0, 128, 0))
        uploaded = client.post("/v1/auth/me/avatar", headers=headers, json={"image_base64": valid_b64})
        assert uploaded.status_code == 200
        original_revision = uploaded.json()["avatar_revision"]
        original_bytes = base64.b64decode(
            client.get(f"/v1/users/{user_id}/avatar", headers=headers).json()["image_base64"]
        )

        invalid = client.post(
            "/v1/auth/me/avatar",
            headers=headers,
            json={"image_base64": base64.b64encode(b"not an image").decode("ascii")},
        )
        assert invalid.status_code == 422

        too_many_bytes = client.post(
            "/v1/auth/me/avatar",
            headers=headers,
            json={"image_base64": base64.b64encode(os.urandom(1024 * 1024 + 1)).decode("ascii")},
        )
        assert too_many_bytes.status_code == 413

        too_many_pixels = client.post(
            "/v1/auth/me/avatar", headers=headers, json={"image_base64": _large_jpeg_base64()}
        )
        assert too_many_pixels.status_code == 413

        animated = client.post("/v1/auth/me/avatar", headers=headers, json={"image_base64": _animated_webp_base64()})
        assert animated.status_code == 422

        current = client.get(f"/v1/users/{user_id}/avatar", headers=headers)
        assert current.status_code == 200
        assert current.json()["revision"] == original_revision
        assert base64.b64decode(current.json()["image_base64"]) == original_bytes


def test_avatar_visibility_owner_admin_other() -> None:
    """Only the owner or a platform administrator can read a user's avatar."""
    with TestClient(app) as client:
        owner = client.post(
            "/v1/auth/register", json={"email": "owner_avatar@example.com", "password": "correct-horse"}
        )
        owner_headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        uploaded = client.post(
            "/v1/auth/me/avatar", headers=owner_headers, json={"image_base64": _jpeg_base64(200, 200)}
        )
        assert uploaded.status_code == 200
        user_id = client.get("/v1/auth/me", headers=owner_headers).json()["id"]

        assert client.get(f"/v1/users/{user_id}/avatar", headers=owner_headers).status_code == 200

        other = client.post(
            "/v1/auth/register", json={"email": "other_avatar@example.com", "password": "correct-horse"}
        )
        other_headers = {"Authorization": f"Bearer {other.json()['access_token']}"}
        assert client.get(f"/v1/users/{user_id}/avatar", headers=other_headers).status_code == 403

        with SessionLocal() as db:
            admin = User(
                email="admin_avatar@example.com",
                password_hash=hash_password("correct-horse"),
                is_admin=True,
            )
            db.add(admin)
            db.commit()
        admin_login = client.post(
            "/v1/auth/login", json={"email": "admin_avatar@example.com", "password": "correct-horse"}
        )
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
        assert client.get(f"/v1/users/{user_id}/avatar", headers=admin_headers).status_code == 200


def test_avatar_remove_is_idempotent() -> None:
    """Removing an avatar clears it; repeated removals stay successful."""
    with TestClient(app) as client:
        created = client.post(
            "/v1/auth/register", json={"email": "removeowner@example.com", "password": "correct-horse"}
        )
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        user_id = client.get("/v1/auth/me", headers=headers).json()["id"]

        client.post("/v1/auth/me/avatar", headers=headers, json={"image_base64": _jpeg_base64(200, 200)})
        first = client.delete("/v1/auth/me/avatar", headers=headers)
        assert first.status_code == 200
        assert first.json()["avatar_revision"] is None
        assert "image_base64" not in first.json()

        second = client.delete("/v1/auth/me/avatar", headers=headers)
        assert second.status_code == 200
        assert second.json()["avatar_revision"] is None

        assert client.get(f"/v1/users/{user_id}/avatar", headers=headers).status_code == 404

        with SessionLocal() as db:
            assert db.scalar(select(AuditLog).where(AuditLog.action == "user.avatar.remove")) is not None


def test_avatar_absent_returns_404() -> None:
    """Reading an avatar that was never set returns 404, not 403."""
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "noavatar@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        user_id = client.get("/v1/auth/me", headers=headers).json()["id"]
        assert client.get(f"/v1/users/{user_id}/avatar", headers=headers).status_code == 404


def test_avatar_endpoints_return_user_without_jpeg_bytes() -> None:
    """POST and DELETE /v1/auth/me/avatar return the User view, never the raw image."""
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "bodyshape@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        uploaded = client.post("/v1/auth/me/avatar", headers=headers, json={"image_base64": _jpeg_base64(200, 200)})
        assert uploaded.status_code == 200
        assert set(uploaded.json()) == {"id", "email", "username", "avatar_revision", "is_admin"}

        removed = client.delete("/v1/auth/me/avatar", headers=headers)
        assert removed.status_code == 200
        assert set(removed.json()) == {"id", "email", "username", "avatar_revision", "is_admin"}
        assert removed.json()["avatar_revision"] is None


def test_user_directory_wildcard_escaping() -> None:
    """Admin directory search escapes SQL LIKE wildcards in both email and username fragments."""
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            db.add(admin)
            db.commit()
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {root.json()['access_token']}"}

        for email in ("a_b@example.com", "abc@example.com", "xy%z@example.com"):
            created = client.post(
                "/v1/users", headers=admin_headers, json={"email": email, "password": "correct-horse"}
            )
            assert created.status_code == 201

        # '_' should not match a single arbitrary character.
        underscore = client.get("/v1/users?query=a_b", headers=admin_headers).json()
        assert [item["email"] for item in underscore["items"]] == ["a_b@example.com"]

        # '%' should not match an arbitrary substring.
        percent = client.get("/v1/users?query=xy%z", headers=admin_headers).json()
        assert [item["email"] for item in percent["items"]] == ["xy%z@example.com"]

        # Directory responses carry the new profile fields.
        assert all({"username", "avatar_revision"} <= set(item) for item in underscore["items"])

        # Searching by username also escapes wildcards.
        user = client.post("/v1/auth/login", json={"email": "a_b@example.com", "password": "correct-horse"})
        user_headers = {"Authorization": f"Bearer {user.json()['access_token']}"}
        assert client.patch("/v1/auth/me", headers=user_headers, json={"username": "x_y"}).status_code == 200
        by_username = client.get("/v1/users?query=x_y", headers=admin_headers).json()
        assert [item["email"] for item in by_username["items"]] == ["a_b@example.com"]


class RecordingStore:
    """Stands in for OSS so deletion is observable without network calls."""

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.errors: dict[str, Exception] = {}

    def upload_credentials(self, key: str, session: str) -> TemporaryCredentials:
        return TemporaryCredentials("id", "secret", "token", "later")

    def delete(self, key: str) -> None:
        if key in self.errors:
            raise self.errors[key]
        self.deleted.append(key)


def test_asset_delete_query_count_is_independent_of_history(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        registered = client.post(
            "/v1/auth/register", json={"email": "history@example.com", "password": "correct-horse"}
        )
        headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
        asset_ids = []
        for count in (0, 20):
            project_id = client.post("/v1/projects", headers=headers, json={"name": f"History {count}"}).json()["id"]
            with SessionLocal() as db:
                asset = Asset(
                    project_id=project_id,
                    object_key=f"history/{count}",
                    filename="frame.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status="READY",
                )
                db.add(asset)
                for _ in range(count):
                    job = ReconstructionJob(project_id=project_id, profile="fast", status="SUCCEEDED")
                    db.add(job)
                    db.flush()
                    db.add(JobStage(job_id=job.id, stage="queued", status="QUEUED", message='["other"]'))
                db.commit()
                asset_ids.append(asset.id)

        statements: list[str] = []

        def record_select(_connection, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", record_select)
        try:
            counts = []
            for asset_id in asset_ids:
                statements.clear()
                assert client.delete(f"/v1/assets/{asset_id}", headers=headers).status_code == 204
                counts.append(len(statements))
            assert counts[0] == counts[1]
        finally:
            event.remove(engine, "before_cursor_execute", record_select)
        assert store.deleted == []


@pytest.mark.parametrize("case", ["last_reference", "malformed", "non_list", "other_project"])
def test_asset_delete_checks_queued_list_integrity(monkeypatch, case) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        registered = client.post("/v1/auth/register", json={"email": "lists@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Inputs"}).json()["id"]
        other_id = client.post("/v1/projects", headers=headers, json={"name": "Other"}).json()["id"]
        with SessionLocal() as db:
            asset = Asset(
                project_id=project_id,
                object_key="lists/frame",
                filename="frame.jpg",
                size=10,
                content_type="image/jpeg",
                status="READY",
            )
            db.add(asset)
            db.flush()
            asset_id = asset.id
            for index in range(3):
                job = ReconstructionJob(
                    project_id=other_id if case == "other_project" else project_id,
                    profile="fast",
                    status="SUCCEEDED",
                )
                db.add(job)
                db.flush()
                message = json.dumps(["unrelated", asset_id]) if index == 2 else "[]"
                if index == 2 and case == "malformed":
                    message = "[broken"
                elif index == 2 and case == "non_list":
                    message = json.dumps({"assets": [asset_id]})
                db.add(JobStage(job_id=job.id, stage="queued", status="QUEUED", message=message))
            db.commit()
        response = client.delete(f"/v1/assets/{asset_id}", headers=headers)
        if case == "other_project":
            assert response.status_code == 204
        else:
            assert response.status_code == 409
            assert response.headers["x-error-code"] == "asset.in_use"
        with SessionLocal() as db:
            assert (db.get(Asset, asset_id) is None) == (case == "other_project")
            assert bool(db.scalar(select(AssetCleanup).where(AssetCleanup.object_key == "lists/frame"))) == (
                case == "other_project"
            )
        assert store.deleted == []


def test_asset_delete_and_stale_upload_expiry(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "cleaner@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Storage"}).json()["id"]
        session = client.post(
            f"/v1/projects/{project_id}/assets/upload-session",
            headers=headers,
            json={"filename": "frame.jpg", "size": 2048, "content_type": "image/jpeg", "sha256": "a" * 64},
        )
        assert session.status_code == 201
        grant = session.json()
        assert client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers).status_code == 204
        assert store.deleted == []
        assert client.get(f"/v1/projects/{project_id}", headers=headers).json()["assets"] == []
        assert client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers).status_code == 404
        assert main.reap_once() is None
        assert store.deleted == [grant["object_key"]]
        with SessionLocal() as db:
            assert db.scalars(select(AssetCleanup)).all() == []

        with SessionLocal() as db:
            stale = Asset(
                project_id=project_id,
                object_key="projects/p/assets/stale/original/old.jpg",
                filename="old.jpg",
                size=10,
                content_type="image/jpeg",
                created_at=now() - timedelta(hours=2),
            )
            ready = Asset(
                project_id=project_id,
                object_key="projects/p/assets/ready/original/frame.jpg",
                filename="frame.jpg",
                size=10,
                content_type="image/jpeg",
                status="READY",
                sha256="b" * 64,
            )
            db.add_all([stale, ready])
            db.commit()
            ready_id = ready.id
            stale_id, stale_key = stale.id, stale.object_key
        store.errors[stale_key] = oss2.exceptions.NoSuchKey(404, {}, "", {"Code": "NoSuchKey"})
        monkeypatch.setenv("RESCENE_STALE_UPLOAD_SECONDS", "60")
        main.settings.cache_clear()
        detail = client.get(f"/v1/projects/{project_id}", headers=headers).json()
        assert [item["filename"] for item in detail["assets"]] == ["frame.jpg"]
        assert store.deleted == [grant["object_key"]]
        with SessionLocal() as db:
            assert db.get(Asset, stale_id) is None
            assert db.scalar(select(AuditLog).where(AuditLog.target_id == stale_id)).action == "asset.expire"
            queued = db.scalars(select(AssetCleanup)).all()
            assert [(row.object_key, row.reason) for row in queued] == [(stale_key, "asset.expire")]
        assert main.reap_once() is None
        with SessionLocal() as db:
            assert db.scalars(select(AssetCleanup)).all() == []

        job = client.post(f"/v1/projects/{project_id}/jobs", headers=headers, json={"asset_ids": [ready_id]})
        assert job.status_code == 201
        refused = client.delete(f"/v1/assets/{ready_id}", headers=headers)
        assert refused.status_code == 409
        assert refused.headers["x-error-code"] == "asset.in_use"


def test_stale_upload_expiry_queues_bytes_for_the_reaper(monkeypatch) -> None:
    store = RecordingStore()

    def unavailable_storage():
        raise HTTPException(503, "OSS is not configured")

    with TestClient(app) as client:
        with SessionLocal() as db:
            owner = User(email="cleanup-owner@example.com", password_hash=hash_password("correct-horse"))
            outsider = User(email="cleanup-outsider@example.com", password_hash=owner.password_hash)
            db.add_all([owner, outsider])
            db.commit()
        headers = {"Authorization": f"Bearer {issue_token(owner.id)}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Upload cleanup"}).json()["id"]
        route = f"/v1/projects/{project_id}/assets"
        detail_route = f"/v1/projects/{project_id}"
        old = now() - timedelta(days=2)
        with SessionLocal() as db:
            assets = {
                key: Asset(
                    project_id=project_id,
                    object_key=f"cleanup/{key}",
                    filename=f"{key}.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status=asset_status,
                    created_at=created_at,
                )
                for key, asset_status, created_at in (
                    ("retry", "UPLOADING", old),
                    ("expired", "UPLOADING", old),
                    ("ready", "READY", old),
                    ("young", "UPLOADING", now()),
                )
            }
            db.add_all(assets.values())
            db.commit()
        monkeypatch.setattr(main, "storage", lambda: store)
        assert client.get(route).status_code == 401
        assert client.get(route, headers={"Authorization": f"Bearer {issue_token(outsider.id)}"}).status_code == 403
        assert client.get(f"{detail_route}?view=summary", headers=headers).json()["asset_count"] == 4
        assert store.deleted == []

        # Expiry is a database-only step now: storage being down neither blocks
        # the listing nor leaves the abandoned rows behind.
        monkeypatch.setattr(main, "storage", unavailable_storage)
        unavailable = client.get(route, headers=headers)
        assert unavailable.status_code == 200
        remaining = {assets[key].id for key in ("ready", "young")}
        assert {item["id"] for item in unavailable.json()["items"]} == remaining
        with SessionLocal() as db:
            assert sorted(
                db.scalars(select(AuditLog.target_id).where(AuditLog.action == "asset.expire")).all()
            ) == sorted([assets["expired"].id, assets["retry"].id])
            queued = db.scalars(select(AssetCleanup)).all()
            assert sorted(row.object_key for row in queued) == sorted(
                [assets["expired"].object_key, assets["retry"].object_key]
            )

        # The reaper applies backoff per record instead of retrying every GET.
        monkeypatch.setattr(main, "storage", lambda: store)
        store.errors[assets["expired"].object_key] = oss2.exceptions.OssError(503, {}, "ServiceUnavailable", {})
        store.errors[assets["retry"].object_key] = oss2.exceptions.RequestError(TimeoutError())
        assert main.reap_asset_cleanups() == 0
        assert main.reap_asset_cleanups() == 0
        assert store.deleted == []
        with SessionLocal() as db:
            records = db.scalars(select(AssetCleanup)).all()
            assert len(records) == 2
            assert {record.attempts for record in records} == {1}
            assert all(record.next_attempt_at.replace(tzinfo=UTC) > now() + timedelta(seconds=60) for record in records)
            for record in records:
                record.next_attempt_at = now() - timedelta(seconds=1)
            db.commit()

        store.errors.clear()
        detail = client.get(detail_route, headers=headers)
        assert detail.status_code == 200
        assert {item["id"] for item in detail.json()["assets"]} == remaining
        assert main.reap_asset_cleanups() == 2
        assert sorted(store.deleted) == sorted([assets["expired"].object_key, assets["retry"].object_key])
        with SessionLocal() as db:
            assert db.scalars(select(AssetCleanup)).all() == []
            assert db.get(Asset, assets["retry"].id) is None


def register_asset(client, email: str) -> tuple[dict[str, str], str, dict[str, object]]:
    created = client.post("/v1/auth/register", json={"email": email, "password": "correct-horse"})
    headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
    project_id = client.post("/v1/projects", headers=headers, json={"name": "Cleanup queue"}).json()["id"]
    session = client.post(
        f"/v1/projects/{project_id}/assets/upload-session",
        headers=headers,
        json={"filename": "frame.jpg", "size": 2048, "content_type": "image/jpeg", "sha256": "a" * 64},
    )
    assert session.status_code == 201
    return headers, project_id, session.json()


def test_asset_delete_keeps_the_row_and_bytes_when_the_commit_fails(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app, raise_server_exceptions=False) as client:
        headers, project_id, grant = register_asset(client, "conflict@example.com")
        with SessionLocal() as db:
            db.add(AssetCleanup(object_key=str(grant["object_key"]), reason="asset.delete", next_attempt_at=now()))
            db.commit()

        failed = client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers)
        assert failed.status_code == 500
        assert store.deleted == []
        detail = client.get(f"/v1/projects/{project_id}", headers=headers).json()
        assert [item["id"] for item in detail["assets"]] == [grant["asset_id"]]
        with SessionLocal() as db:
            assert db.get(Asset, str(grant["asset_id"])) is not None
            assert db.get(Asset, str(grant["asset_id"])).status == "UPLOADING"
            assert db.scalars(select(AuditLog).where(AuditLog.action == "asset.delete")).all() == []
            db.delete(db.scalar(select(AssetCleanup)))
            db.commit()

        assert client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers).status_code == 204
        assert store.deleted == []
        main.reap_once()
        assert store.deleted == [grant["object_key"]]


def test_cleanup_queue_retries_transient_failures_with_backoff(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        headers, project_id, grant = register_asset(client, "backoff@example.com")
        assert client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers).status_code == 204
        with SessionLocal() as db:
            record = db.scalar(select(AssetCleanup))
            assert record is not None and record.object_key == grant["object_key"] and record.attempts == 0
            store.errors[str(grant["object_key"])] = oss2.exceptions.OssError(503, {}, "ServiceUnavailable", {})

        assert main.reap_asset_cleanups() == 0
        with SessionLocal() as db:
            record = db.scalar(select(AssetCleanup))
            assert record is not None
            assert record.attempts == 1
            assert record.last_error is not None and "OssError" in record.last_error
            assert record.next_attempt_at.replace(tzinfo=UTC) > now() + timedelta(seconds=60)
            record.next_attempt_at = now() - timedelta(seconds=1)
            db.commit()

        store.errors.clear()
        assert main.reap_asset_cleanups() == 1
        assert store.deleted == [grant["object_key"]]
        with SessionLocal() as db:
            assert db.scalars(select(AssetCleanup)).all() == []


def test_cleanup_queue_treats_a_missing_object_as_done(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        headers, _, grant = register_asset(client, "missing-object@example.com")
        assert client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers).status_code == 204
        with SessionLocal() as db:
            store.errors[str(grant["object_key"])] = oss2.exceptions.NoSuchKey(404, {}, "", {"Code": "NoSuchKey"})

        assert main.reap_asset_cleanups() == 1
        assert store.deleted == []
        with SessionLocal() as db:
            assert db.scalars(select(AssetCleanup)).all() == []


def ready_asset(project_id: str, name: str = "frame.jpg") -> str:
    with SessionLocal() as db:
        asset = Asset(
            project_id=project_id,
            object_key=f"idempotent/{name}",
            filename=name,
            size=10,
            content_type="image/jpeg",
            status="READY",
            sha256="a" * 64,
        )
        db.add(asset)
        db.commit()
        return asset.id


def test_job_creation_replays_the_first_response_for_a_repeated_key() -> None:
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "retry@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Retry"}).json()["id"]
        asset_id = ready_asset(project_id)
        keyed = {**headers, "Idempotency-Key": "job-retry-1"}
        body = {"profile": "balanced", "asset_ids": [asset_id]}

        first = client.post(f"/v1/projects/{project_id}/jobs", headers=keyed, json=body)
        second = client.post(f"/v1/projects/{project_id}/jobs", headers=keyed, json=body)
        assert first.status_code == 201 and second.status_code == 201
        assert second.json() == first.json()
        with SessionLocal() as db:
            assert len(db.scalars(select(ReconstructionJob)).all()) == 1
            assert len(db.scalars(select(AuditLog).where(AuditLog.action == "job.create")).all()) == 1

        conflict = client.post(
            f"/v1/projects/{project_id}/jobs", headers=keyed, json={"profile": "fast", "asset_ids": [asset_id]}
        )
        assert conflict.status_code == 409
        assert conflict.headers["x-error-code"] == "idempotency.conflict"
        with SessionLocal() as db:
            assert len(db.scalars(select(ReconstructionJob)).all()) == 1

        new_key = {**headers, "Idempotency-Key": "job-retry-2"}
        again = client.post(f"/v1/projects/{project_id}/jobs", headers=new_key, json=body)
        assert again.status_code == 201 and again.json()["id"] != first.json()["id"], "a new key starts a new operation"


def test_project_creation_replays_only_for_the_same_key() -> None:
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "projects@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        keyed = {**headers, "Idempotency-Key": "project-retry-1"}

        first = client.post("/v1/projects", headers=keyed, json={"name": "Studio"})
        second = client.post("/v1/projects", headers=keyed, json={"name": "Studio"})
        assert first.status_code == 201 and second.status_code == 201
        assert second.json() == first.json()

        plain = client.post("/v1/projects", headers=headers, json={"name": "Studio"})
        other = client.post("/v1/projects", headers=headers, json={"name": "Studio"})
        assert plain.json()["id"] != other.json()["id"], "requests without a key keep creating new projects"
        assert len({first.json()["id"], plain.json()["id"], other.json()["id"]}) == 3

        too_long = client.post("/v1/projects", headers={**headers, "Idempotency-Key": "x" * 129}, json={"name": "Long"})
        assert too_long.status_code == 400
        assert too_long.headers["x-error-code"] == "idempotency.invalid_key"


def test_idempotency_keys_are_scoped_to_the_account_and_project() -> None:
    with TestClient(app) as client:
        first = client.post("/v1/auth/register", json={"email": "one@example.com", "password": "correct-horse"})
        second = client.post("/v1/auth/register", json={"email": "two@example.com", "password": "correct-horse"})
        one = {"Authorization": f"Bearer {first.json()['access_token']}", "Idempotency-Key": "shared-key"}
        two = {"Authorization": f"Bearer {second.json()['access_token']}", "Idempotency-Key": "shared-key"}
        mine = client.post("/v1/projects", headers=one, json={"name": "Mine"}).json()
        theirs = client.post("/v1/projects", headers=two, json={"name": "Theirs"})
        assert theirs.status_code == 201 and theirs.json()["id"] != mine["id"]

        second_project = {**one, "Idempotency-Key": "shared-key-2"}
        other_project = client.post("/v1/projects", headers=second_project, json={"name": "Second"}).json()["id"]
        asset_a = ready_asset(mine["id"], "a.jpg")
        asset_b = ready_asset(other_project, "b.jpg")
        headers_a = {**one, "Idempotency-Key": "job-shared"}
        job_a = client.post(f"/v1/projects/{mine['id']}/jobs", headers=headers_a, json={"asset_ids": [asset_a]})
        job_b = client.post(f"/v1/projects/{other_project}/jobs", headers=headers_a, json={"asset_ids": [asset_b]})
        assert job_a.status_code == 201 and job_b.status_code == 201
        assert job_a.json()["id"] != job_b.json()["id"], "the project scopes the key"


def test_password_change_revokes_other_sessions() -> None:
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "rotate@example.com", "password": "correct-horse"})
        old = {"Authorization": f"Bearer {created.json()['access_token']}"}
        wrong = client.post(
            "/v1/auth/password",
            headers=old,
            json={"current_password": "not-the-password", "new_password": "correct-horse-2"},
        )
        assert wrong.status_code == 400
        assert wrong.headers["x-error-code"] == "auth.password_mismatch"
        rotated = client.post(
            "/v1/auth/password",
            headers=old,
            json={"current_password": "correct-horse", "new_password": "correct-horse-2"},
        )
        assert rotated.status_code == 200
        fresh = {"Authorization": f"Bearer {rotated.json()['access_token']}"}
        assert client.get("/v1/auth/me", headers=old).status_code == 401
        assert client.get("/v1/auth/me", headers=fresh).status_code == 200
        assert (
            client.post("/v1/auth/login", json={"email": "rotate@example.com", "password": "correct-horse"}).status_code
            == 401
        )
        login = client.post("/v1/auth/login", json={"email": "rotate@example.com", "password": "correct-horse-2"})
        assert login.status_code == 200


def test_password_change_rejects_a_stale_verified_hash() -> None:
    with TestClient(app) as client:
        assert (
            client.post(
                "/v1/auth/register", json={"email": "race@example.com", "password": "correct-horse"}
            ).status_code
            == 201
        )
        with SessionLocal() as db:
            user_id = db.scalar(select(User.id).where(User.email == "race@example.com"))
        with SessionLocal() as stale, SessionLocal() as fresher:
            user = stale.get(User, user_id)
            fresher.execute(update(User).where(User.id == user_id).values(password_hash=hash_password("someone-else")))
            fresher.commit()
            with pytest.raises(HTTPException) as raised:
                main.change_password(
                    ChangePasswordRequest(current_password="correct-horse", new_password="correct-horse-2"),
                    stale,
                    user,
                )
        assert raised.value.status_code == 409
        assert raised.value.headers["X-Error-Code"] == "auth.session_stale"
        with SessionLocal() as db:
            current = db.get(User, user_id)
            assert verify_password("someone-else", current.password_hash)
            assert current.token_version == 0, "a refused rotation must not advance the version"


def test_session_version_grows_with_every_revocation() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True))
            db.add(User(email="member@example.com", password_hash=hash_password("correct-horse")))
            db.commit()
        with SessionLocal() as db:
            member_id = db.scalar(select(User.id).where(User.email == "member@example.com"))

        def bearer(email: str) -> dict[str, str]:
            token = client.post("/v1/auth/login", json={"email": email, "password": "correct-horse"}).json()[
                "access_token"
            ]
            return {"Authorization": f"Bearer {token}"}

        admin = bearer("root@example.com")
        member = bearer("member@example.com")

        def version() -> int:
            with SessionLocal() as db:
                return db.get(User, member_id).token_version

        start = version()
        assert client.post("/v1/auth/logout", headers=member).status_code == 204
        after_logout = version()
        assert after_logout > start
        assert (
            client.post(
                f"/v1/users/{member_id}/password", headers=admin, json={"password": "reset-password"}
            ).status_code
            == 204
        )
        after_reset = version()
        assert after_reset > after_logout
        assert client.patch(f"/v1/users/{member_id}", headers=admin, json={"active": False}).status_code == 200
        after_deactivate = version()
        assert after_deactivate > after_reset
        assert client.get("/v1/auth/me", headers=member).status_code == 401


def test_project_list_resolves_roles_in_one_batch() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            owner = User(email="owner@example.com", password_hash=hash_password("correct-horse"))
            member = User(email="member@example.com", password_hash=hash_password("correct-horse"))
            db.add_all([owner, member])
            db.flush()
            owned = Project(name="Owned", owner_id=member.id)
            db.add(owned)
            for index in range(4):
                project = Project(name=f"Shared {index}", owner_id=owner.id)
                db.add(project)
                db.flush()
                db.add(ProjectMember(project_id=project.id, user_id=member.id, role="member"))
            hidden = Project(name="Hidden", owner_id=owner.id)
            deleted = Project(name="Deleted", owner_id=owner.id, deleted_at=now())
            db.add_all([hidden, deleted])
            db.commit()
            member_id = member.id
        headers = {
            "Authorization": f"Bearer {client.post('/v1/auth/login', json={'email': 'member@example.com', 'password': 'correct-horse'}).json()['access_token']}"
        }

        def count_queries() -> tuple[int, list[str]]:
            statements: list[str] = []

            def record(_conn, _cursor, statement, _parameters, _context, _executemany):
                statements.append(statement)

            event.listen(engine, "before_cursor_execute", record)
            try:
                response = client.get("/v1/projects", headers=headers)
            finally:
                event.remove(engine, "before_cursor_execute", record)
            assert response.status_code == 200
            return len(statements), [statement.lower() for statement in statements]

        with_many, statements = count_queries()
        projects = client.get("/v1/projects", headers=headers).json()
        assert {item["name"] for item in projects} == {"Owned", "Shared 0", "Shared 1", "Shared 2", "Shared 3"}
        assert [item["created_at"] for item in projects] == sorted(
            (item["created_at"] for item in projects), reverse=True
        )
        assert {item["effective_role"] for item in projects} == {"owner", "member"}

        with SessionLocal() as db:
            db.execute(delete(ProjectMember).where(ProjectMember.user_id == member_id))
            db.commit()
        with_fewer, _ = count_queries()
        assert with_fewer == with_many, "the list query count must not grow with collaborations"
        assert sum("project_members" in statement for statement in statements) == 2, (
            "one membership filter plus one batched role projection"
        )

        assert [item["name"] for item in client.get("/v1/projects", headers=headers).json()] == ["Owned"]


def test_project_summary_list_has_bounded_query_count() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            owner = User(email="library@example.com", password_hash=hash_password("correct-horse"))
            db.add(owner)
            db.flush()
            for index in range(20):
                project = Project(name=f"Library {index:02d}", owner_id=owner.id)
                db.add(project)
                db.flush()
                db.add_all(
                    [
                        Asset(
                            project_id=project.id,
                            object_key=f"library/{index}/{asset_index}",
                            filename=f"frame-{asset_index}.jpg",
                            content_type="image/jpeg",
                            size=10,
                            status="READY",
                        )
                        for asset_index in range(3)
                    ]
                )
                db.add_all(
                    [
                        ReconstructionJob(
                            project_id=project.id,
                            profile="fast",
                            status="RUNNING" if index % 2 else "SUCCEEDED",
                        ),
                        ReconstructionJob(project_id=project.id, profile="balanced", status="SUCCEEDED"),
                    ]
                )
            db.commit()
        login = client.post("/v1/auth/login", json={"email": "library@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        statements: list[str] = []

        def record(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            response = client.get("/v1/projects?view=summary", headers=headers)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert response.status_code == 200
        summaries = response.json()
        assert len(summaries) == 20
        assert {item["asset_count"] for item in summaries} == {3}
        assert {item["job_count"] for item in summaries} == {2}
        assert sum(item["has_active_jobs"] for item in summaries) == 10
        assert all(item["cover"] is not None and item["latest_job"] is not None for item in summaries)
        assert len(statements) <= 8, statements
        assert sum("from projects" in statement.lower() for statement in statements) == 1


def test_admin_governance() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True))
            db.add(User(email="person@example.com", password_hash=hash_password("correct-horse")))
            db.commit()
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin = {"Authorization": f"Bearer {root.json()['access_token']}"}
        person = client.post("/v1/auth/login", json={"email": "person@example.com", "password": "correct-horse"})
        member = {"Authorization": f"Bearer {person.json()['access_token']}"}

        assert client.get("/v1/users", headers=member).status_code == 403
        found = client.get("/v1/users?query=PERSON", headers=admin)
        assert found.status_code == 200
        assert found.json()["total"] == 1
        assert [(item["email"], item["active"], item["is_admin"]) for item in found.json()["items"]] == [
            ("person@example.com", True, False)
        ]

        signed_in = client.get("/v1/auth/me", headers=admin).json()
        locked = client.patch(f"/v1/users/{signed_in['id']}", headers=admin, json={"active": False})
        assert locked.status_code == 409
        assert locked.headers["x-error-code"] == "admin.self_locked"

        target = found.json()["items"][0]["id"]
        assert client.patch(f"/v1/users/{target}", headers=admin, json={"active": False}).json()["active"] is False
        assert (
            client.post("/v1/auth/login", json={"email": "person@example.com", "password": "correct-horse"}).status_code
            == 401
        )
        assert (
            client.post(f"/v1/users/{target}/password", headers=admin, json={"password": "fresh-horse-1"}).status_code
            == 204
        )
        assert client.patch(f"/v1/users/{target}", headers=admin, json={"active": True}).json()["active"] is True
        assert (
            client.post("/v1/auth/login", json={"email": "person@example.com", "password": "correct-horse"}).status_code
            == 401
        )
        assert (
            client.post("/v1/auth/login", json={"email": "person@example.com", "password": "fresh-horse-1"}).status_code
            == 200
        )
        assert client.patch("/v1/users/missing", headers=admin, json={"active": False}).status_code == 404


def test_invitation_requires_one_time_claim_by_the_matching_account(monkeypatch) -> None:
    clock = datetime(2026, 11, 20, tzinfo=UTC)
    monkeypatch.setattr(main, "now", lambda: clock)
    with TestClient(app) as client:
        owner = client.post("/v1/auth/register", json={"email": "lead@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Invite"}).json()["id"]
        route = f"/v1/projects/{project_id}/members"
        pending_route = f"/v1/projects/{project_id}/invitations"
        accept_route = "/v1/project-invitations/accept"
        invited = client.post(route, headers=headers, json={"email": " Guest@Example.com ", "role": "viewer"})
        assert invited.status_code == 201
        assert invited.headers["cache-control"] == "no-store"
        issued = invited.json()
        code = issued.pop("claim_code")
        assert datetime.fromisoformat(issued.pop("expires_at")) == clock + timedelta(days=7)
        assert issued == {"status": "invited", "email": "guest@example.com", "role": "viewer"}
        digest = hashlib.sha256(code.encode()).hexdigest()
        with SessionLocal() as db:
            assert db.scalar(select(ProjectInvitation)).claim_digest == digest
        pending = client.get(pending_route, headers=headers)
        assert [item["email"] for item in pending.json()] == ["guest@example.com"]
        assert code not in pending.text and digest not in pending.text
        assert client.post(accept_route, json={"code": code}).status_code == 401
        wrong = client.post(accept_route, headers=headers, json={"code": code})
        assert wrong.status_code == 404

        guest = client.post("/v1/auth/register", json={"email": "guest@example.com", "password": "correct-horse"})
        guest_headers = {"Authorization": f"Bearer {guest.json()['access_token']}"}
        assert client.get("/v1/projects", headers=guest_headers).json() == []
        claimed = client.post(accept_route, headers=guest_headers, json={"code": code})
        assert claimed.status_code == 200
        assert claimed.json() == {"project_id": project_id, "role": "viewer"}
        reused = client.post(accept_route, headers=guest_headers, json={"code": code})
        assert reused.status_code == wrong.status_code
        assert reused.json() == wrong.json()
        assert reused.headers["x-error-code"] == wrong.headers["x-error-code"] == "invitation.unavailable"
        assert [item["id"] for item in client.get("/v1/projects", headers=guest_headers).json()] == [project_id]
        members = client.get(route, headers=headers).json()
        assert [(item["email"], item["role"]) for item in members] == [
            ("lead@example.com", "owner"),
            ("guest@example.com", "viewer"),
        ]
        assert client.get(pending_route, headers=headers).json() == []
        audit = client.get(f"/v1/projects/{project_id}/audit", headers=headers)
        assert code not in audit.text and digest not in audit.text
        assert [item["action"] for item in audit.json()["items"]].count("project.member.invite.accept") == 1

        known = client.post(route, headers=headers, json={"email": "guest@example.com", "role": "member"})
        guest_id = client.get("/v1/auth/me", headers=guest_headers).json()["id"]
        assert known.json() == {"status": "member", "user_id": guest_id, "role": "viewer"}
        assert [
            item["role"] for item in client.get(route, headers=headers).json() if item["email"] == "guest@example.com"
        ] == ["viewer"]


@pytest.mark.parametrize("reason", ["revoked", "rotated", "expired", "deleted", "disabled", "legacy"])
def test_existing_account_invitation_requires_active_code(monkeypatch, reason: str) -> None:
    clock = datetime(2026, 11, 20, tzinfo=UTC)
    monkeypatch.setattr(main, "now", lambda: clock)
    with TestClient(app) as client:
        owner = client.post("/v1/auth/register", json={"email": "lead@example.com", "password": "correct-horse"})
        owner_headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        guest = client.post("/v1/auth/register", json={"email": "guest@example.com", "password": "correct-horse"})
        guest_headers = {"Authorization": f"Bearer {guest.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Invite"}).json()["id"]
        route = f"/v1/projects/{project_id}"
        invitation = {"email": "guest@example.com", "role": "member"}
        issued = client.post(f"{route}/members", headers=owner_headers, json=invitation).json()
        assert issued["status"] == "invited"
        assert client.get(route, headers=guest_headers).status_code == 403
        invitation_id = client.get(f"{route}/invitations", headers=owner_headers).json()[0]["id"]
        code = issued["claim_code"]
        if reason == "revoked":
            assert client.delete(f"{route}/invitations/{invitation_id}", headers=owner_headers).status_code == 204
        elif reason == "rotated":
            new = client.post(f"{route}/members", headers=owner_headers, json=invitation).json()
            assert new["claim_code"] != code
        elif reason == "expired":
            clock += timedelta(days=7)
        elif reason == "deleted":
            assert client.delete(route, headers=owner_headers).status_code == 204
        elif reason == "disabled":
            with SessionLocal.begin() as db:
                db.scalar(select(User).where(User.email == invitation["email"])).active = False
        elif reason == "legacy":
            with SessionLocal.begin() as db:
                legacy = db.get(ProjectInvitation, invitation_id)
                legacy.claim_digest = None
                legacy.expires_at = None
        response = client.post("/v1/project-invitations/accept", headers=guest_headers, json={"code": code})
        if reason == "disabled":
            assert response.status_code == 401
        else:
            assert response.status_code == 404
            assert response.headers["x-error-code"] == "invitation.unavailable"
            assert client.get("/v1/projects", headers=guest_headers).json() == []
        if reason == "rotated":
            response = client.post(
                "/v1/project-invitations/accept", headers=guest_headers, json={"code": new["claim_code"]}
            )
            assert response.json() == {"project_id": project_id, "role": "member"}


def test_job_stages_and_notifications(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    main.settings.cache_clear()
    grant = TemporaryCredentials("id", "secret", "token", "later")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: grant))
    try:
        with TestClient(app) as client:
            owner = client.post("/v1/auth/register", json={"email": "notify@example.com", "password": "correct-horse"})
            headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
            worker = {"Authorization": "Bearer worker-test-token", "X-Worker-Id": "notify-worker"}
            project_id = client.post("/v1/projects", headers=headers, json={"name": "Notified"}).json()["id"]
            with SessionLocal() as db:
                asset = Asset(
                    project_id=project_id,
                    object_key="photo",
                    filename="photo.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status="READY",
                    sha256="a" * 64,
                )
                db.add(asset)
                db.commit()
                asset_id = asset.id
            job_id = client.post(
                f"/v1/projects/{project_id}/jobs", headers=headers, json={"asset_ids": [asset_id]}
            ).json()["id"]
            with SessionLocal() as db:
                db.add_all(
                    [
                        JobStage(
                            job_id=job_id,
                            stage="colmap",
                            status="success",
                            progress=0.5,
                            metrics={"registered": 12},
                            created_at=now() - timedelta(seconds=2),
                        ),
                        JobStage(
                            job_id=job_id,
                            stage="gsplat",
                            status="success",
                            progress=1.0,
                            metrics={"iterations": 20000},
                            created_at=now() - timedelta(seconds=1),
                        ),
                    ]
                )
                db.commit()

            stages = client.get(f"/v1/jobs/{job_id}/stages", headers=headers).json()
            assert [row["stage"] for row in stages][:2] == ["colmap", "gsplat"]
            by_stage = {row["stage"]: row for row in stages}
            assert by_stage["colmap"]["metrics"] == {"registered": 12}
            assert by_stage["gsplat"]["metrics"] == {"iterations": 20000}
            assert by_stage["queued"]["progress"] == 0.0
            assert client.get("/v1/jobs/missing/stages", headers=headers).status_code == 404

            leased = client.post("/v1/worker/lease", headers=worker).json()["job"]
            completion = {
                "artifacts": [
                    {
                        "kind": kind,
                        "object_key": f"{leased['output_prefix']}artifacts/{kind}/result",
                        "sha256": "a" * 64,
                        "size": 10,
                        "content_type": "application/octet-stream",
                    }
                    for kind in ("spz", "ply", "metrics", "report")
                ]
            }
            completed = client.post(
                f"/v1/worker/jobs/{job_id}/complete",
                headers={**worker, "X-Lease-Attempt": str(leased["attempt"])},
                json=completion,
            )
            assert completed.status_code == 200

            unread = client.get("/v1/notifications?unread=1", headers=headers).json()
            assert [(item["kind"], item["job_id"], item["announcement_level"]) for item in unread] == [
                ("job.succeeded", job_id, None)
            ]
            assert client.post("/v1/notifications/read", headers=headers, json={}).json() == {"updated": 1}
            assert client.get("/v1/notifications?unread=1", headers=headers).json() == []
            assert [item["kind"] for item in client.get("/v1/notifications", headers=headers).json()] == [
                "job.succeeded"
            ]
    finally:
        main.settings.cache_clear()


def test_auth_rate_limit(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_AUTH_RATE_LIMIT", "3")
    main.settings.cache_clear()
    try:
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.add(User(email="limited@example.com", password_hash=hash_password("correct-horse")))
                db.commit()
            payload = {"email": "limited@example.com", "password": "correct-horse"}
            for _ in range(3):
                assert client.post("/v1/auth/login", json=payload).status_code == 200
            blocked = client.post("/v1/auth/login", json=payload)
            assert blocked.status_code == 429
            assert blocked.headers["x-error-code"] == "auth.rate_limited"
            assert int(blocked.headers["retry-after"]) >= 1
    finally:
        main.settings.cache_clear()


def test_rate_limit_ignores_rotated_forwarded_for(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_AUTH_RATE_LIMIT", "3")
    main.settings.cache_clear()
    try:
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.add(User(email="spoofed@example.com", password_hash=hash_password("correct-horse")))
                db.commit()
            payload = {"email": "spoofed@example.com", "password": "correct-horse"}
            for index in range(3):
                spoof = {"X-Forwarded-For": f"203.0.113.{index}, 10.0.0.1"}
                assert client.post("/v1/auth/login", headers=spoof, json=payload).status_code == 200
            blocked = client.post("/v1/auth/login", headers={"X-Forwarded-For": "198.51.100.7"}, json=payload)
            assert blocked.status_code == 429
            assert blocked.headers["x-error-code"] == "auth.rate_limited"
            assert int(blocked.headers["retry-after"]) >= 1
    finally:
        main.settings.cache_clear()


def test_rate_limit_separates_verified_client_addresses(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_AUTH_RATE_LIMIT", "2")
    main.settings.cache_clear()
    try:
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.add(User(email="addressed@example.com", password_hash=hash_password("correct-horse")))
                db.commit()
            payload = {"email": "addressed@example.com", "password": "correct-horse"}
            first, second = {"X-Real-IP": "203.0.113.10"}, {"X-Real-IP": "203.0.113.11"}
            for headers in (first, first):
                assert client.post("/v1/auth/login", headers=headers, json=payload).status_code == 200
            assert client.post("/v1/auth/login", headers=first, json=payload).status_code == 429
            for headers in (second, second):
                assert client.post("/v1/auth/login", headers=headers, json=payload).status_code == 200
            assert client.post("/v1/auth/login", headers=second, json=payload).status_code == 429
            malformed = client.post("/v1/auth/login", headers={"X-Real-IP": "not-an-ip"}, json=payload)
            assert malformed.status_code == 200
    finally:
        main.settings.cache_clear()


def test_rate_limiter_prunes_idle_keys() -> None:
    limiter.reset()
    limiter.allow("idle:path", 5, 0.01)
    assert "idle:path" in limiter._hits
    time.sleep(0.02)
    limiter._next_prune = 0.0
    limiter.allow("fresh:path", 5, 60)
    assert "idle:path" not in limiter._hits
    assert "fresh:path" in limiter._hits
    limiter.reset()


def test_oversized_request_body_is_rejected() -> None:
    with TestClient(app) as client:
        oversized = b"a" * (3 * 1024 * 1024)
        declared = client.post(
            "/v1/auth/register",
            content=oversized,
            headers={"Content-Type": "application/json"},
        )
        assert declared.status_code == 413
        streamed = client.post(
            "/v1/auth/register",
            content=iter([oversized[: 1024 * 1024], oversized[1024 * 1024 :]]),
            headers={"Content-Type": "application/json"},
        )
        assert streamed.status_code == 413
    with SessionLocal() as db:
        assert db.query(User).count() == 0


def test_email_normalization_across_admin_and_invitations() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            db.add(admin)
            db.commit()
            admin_headers = {"Authorization": f"Bearer {issue_token(admin.id)}"}
        created = client.post(
            "/v1/users",
            headers=admin_headers,
            json={"email": "  Staff@Example.COM  ", "password": "correct-horse"},
        )
        assert created.status_code == 201
        assert created.json()["email"] == "staff@example.com"
        assert (
            client.post("/v1/auth/login", json={"email": "STAFF@example.com", "password": "correct-horse"}).status_code
            == 200
        )
        for invalid in ("broken", "space inside@example.com", f"{'a' * 320}@example.com"):
            assert (
                client.post(
                    "/v1/users",
                    headers=admin_headers,
                    json={"email": invalid, "password": "correct-horse"},
                ).status_code
                == 422
            )
        assert (
            client.post(
                "/v1/auth/login",
                json={"email": "staff@example.com", "password": "x" * 2000},
            ).status_code
            == 422
        )

        owner = client.post("/v1/auth/register", json={"email": "  Spaced@Example.com ", "password": "correct-horse"})
        assert owner.status_code == 201
        owner_headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Invites"}).json()["id"]
        invited = client.post(
            f"/v1/projects/{project_id}/members",
            headers=owner_headers,
            json={"email": "  Guest@Example.COM ", "role": "viewer"},
        )
        assert invited.status_code == 201
        assert invited.json()["email"] == "guest@example.com"
        with SessionLocal() as db:
            assert db.scalar(select(ProjectInvitation.email)) == "guest@example.com"
        assert (
            client.post(
                f"/v1/projects/{project_id}/members",
                headers=owner_headers,
                json={"email": "not-an-email"},
            ).status_code
            == 422
        )


def test_complete_asset_reports_retryable_conflict_codes(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)

    def head(*_):
        raise oss2.exceptions.NotFound(404, {}, b"", {})

    with TestClient(app) as client:
        headers, _, grant = register_asset(client, "conflicts@example.com")
        asset_id = str(grant["asset_id"])
        complete = f"/v1/assets/{asset_id}/complete"

        monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(head=head))
        incomplete = client.post(complete, headers=headers, json={"size": 2048, "sha256": "a" * 64})
        assert incomplete.status_code == 409
        assert incomplete.headers["x-error-code"] == "asset.upload_incomplete"

        monkeypatch.setattr(
            main,
            "storage",
            lambda: SimpleNamespace(head=lambda _: (1024, "image/jpeg")),
        )
        sized = client.post(complete, headers=headers, json={"size": 2048, "sha256": "a" * 64})
        assert sized.status_code == 409
        assert sized.headers["x-error-code"] == "asset.upload_size_mismatch"

        monkeypatch.setattr(
            main,
            "storage",
            lambda: SimpleNamespace(head=lambda _: (2048, "image/jpeg")),
        )
        hashed = client.post(complete, headers=headers, json={"size": 2048, "sha256": "b" * 64})
        assert hashed.status_code == 409
        assert hashed.headers["x-error-code"] == "asset.upload_hash_mismatch"

        completed = client.post(complete, headers=headers, json={"size": 2048, "sha256": "a" * 64})
        assert completed.status_code == 200
        assert completed.json()["status"] == "READY"
        repeated = client.post(f"/v1/assets/{asset_id}/upload-session", headers=headers)
        assert repeated.status_code == 409
        assert repeated.headers["x-error-code"] == "asset.not_awaiting_upload"


def test_upload_session_rolls_back_when_credentials_fail(monkeypatch) -> None:
    store = RecordingStore()

    def unavailable():
        raise HTTPException(503, "OSS is not configured")

    route_headers: dict[str, str] = {}
    with TestClient(app) as client:
        created = client.post(
            "/v1/auth/register", json={"email": "credentials@example.com", "password": "correct-horse"}
        )
        route_headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=route_headers, json={"name": "Credentials"}).json()["id"]
        route = f"/v1/projects/{project_id}/assets/upload-session"
        payload = {"filename": "frame.jpg", "size": 2048, "content_type": "image/jpeg", "sha256": "a" * 64}

        monkeypatch.setattr(main, "storage", unavailable)
        failed = client.post(route, headers=route_headers, json=payload)
        assert failed.status_code == 503
        assert failed.headers["x-error-code"] == "asset.upload_credentials_unavailable"
        assert failed.headers["retry-after"] == "30"
        with SessionLocal() as db:
            assert db.scalars(select(Asset)).all() == []
            assert db.scalars(select(AuditLog).where(AuditLog.action == "asset.upload.init")).all() == []

        monkeypatch.setattr(main, "storage", lambda: store)
        created_session = client.post(route, headers=route_headers, json=payload)
        assert created_session.status_code == 201
        assert created_session.json()["asset_id"]
        with SessionLocal() as db:
            asset = db.scalar(select(Asset))
            assert asset is not None and asset.status == "UPLOADING"
            audit_row = db.scalar(select(AuditLog).where(AuditLog.action == "asset.upload.init"))
            assert audit_row is not None and audit_row.target_id == asset.id


def test_stale_upload_expiry_is_bounded_per_request(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        headers, project_id, _ = register_asset(client, "bounded@example.com")
        stale_at = now() - timedelta(days=2)
        with SessionLocal() as db:
            db.add_all(
                Asset(
                    project_id=project_id,
                    object_key=f"bounded/{index}",
                    filename=f"frame-{index}.jpg",
                    size=10,
                    content_type="image/jpeg",
                    created_at=stale_at,
                )
                for index in range(75)
            )
            db.commit()
        route = f"/v1/projects/{project_id}/assets"
        for expected in (20, 40, 60, 75):
            assert client.get(route, headers=headers).status_code == 200
            with SessionLocal() as db:
                assert db.scalar(select(func.count()).select_from(AssetCleanup)) == expected
        assert store.deleted == []


def test_cleanup_queue_stops_retrying_permanent_failures(monkeypatch) -> None:
    store = RecordingStore()
    monkeypatch.setattr(main, "storage", lambda: store)
    with TestClient(app) as client:
        headers, _, grant = register_asset(client, "permanent@example.com")
        assert client.delete(f"/v1/assets/{grant['asset_id']}", headers=headers).status_code == 204
        with SessionLocal() as db:
            record = db.scalar(select(AssetCleanup))
            assert record is not None
            record.attempts = main.CLEANUP_MAX_ATTEMPTS - 1
            store.errors[record.object_key] = oss2.exceptions.OssError(503, {}, "ServiceUnavailable", {})
            db.commit()
        assert main.reap_asset_cleanups() == 0
        with SessionLocal() as db:
            record = db.scalar(select(AssetCleanup))
            assert record.attempts == main.CLEANUP_MAX_ATTEMPTS
            record.next_attempt_at = now() - timedelta(seconds=1)
            db.commit()
        assert main.reap_asset_cleanups() == 0
        with SessionLocal() as db:
            record = db.scalar(select(AssetCleanup))
            assert record is not None and record.attempts == main.CLEANUP_MAX_ATTEMPTS
            assert record.last_error is not None
        assert store.deleted == []


def test_share_qr_and_audit() -> None:
    with TestClient(app) as client:
        owner = client.post("/v1/auth/register", json={"email": "sharer@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Shared"}).json()["id"]
        with SessionLocal() as db:
            job = ReconstructionJob(project_id=project_id, profile="balanced", status="SUCCEEDED")
            db.add(job)
            db.flush()
            reconstruction = Reconstruction(project_id=project_id, job_id=job.id, version=1)
            db.add(reconstruction)
            db.commit()
            reconstruction_id = reconstruction.id

        created = client.post(f"/v1/reconstructions/{reconstruction_id}/shares", headers=headers, json={})
        assert created.status_code == 201
        token = created.json()["token"]
        image = client.get(f"/v1/public/shares/{token}/qr.png")
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/png"
        assert image.content.startswith(b"\x89PNG")
        assert client.delete(f"/v1/shares/{created.json()['id']}", headers=headers).status_code == 204
        gone = client.get(f"/v1/public/shares/{token}/qr.png")
        assert gone.status_code == 404
        assert gone.headers["x-error-code"] == "share.not_found"

        assert client.patch(f"/v1/projects/{project_id}", headers=headers, json={"name": "Renamed"}).status_code == 200
        entries = client.get(f"/v1/projects/{project_id}/audit", headers=headers).json()
        actions = [entry["action"] for entry in entries["items"]]
        assert entries["total"] == len(entries["items"])
        assert "project.rename" in actions and "share.create" in actions
        assert {entry["actor_email"] for entry in entries["items"] if entry["action"] != "asset.expire"} == {
            "sharer@example.com"
        }

        with SessionLocal() as db:
            db.add(User(email="reader@example.com", password_hash=hash_password("correct-horse")))
            db.commit()
        reader = client.post("/v1/auth/login", json={"email": "reader@example.com", "password": "correct-horse"})
        reader_headers = {"Authorization": f"Bearer {reader.json()['access_token']}"}
        invitation = client.post(
            f"/v1/projects/{project_id}/members", headers=headers, json={"email": "reader@example.com"}
        ).json()
        assert (
            client.post(
                "/v1/project-invitations/accept", headers=reader_headers, json={"code": invitation["claim_code"]}
            ).status_code
            == 200
        )
        assert client.get(f"/v1/projects/{project_id}/audit", headers=reader_headers).status_code == 403


def test_share_expiry_rejects_the_past_and_reads_naive_values_as_utc() -> None:
    with TestClient(app) as client:
        owner = client.post("/v1/auth/register", json={"email": "expiry@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=headers, json={"name": "Expiring"}).json()["id"]
        with SessionLocal() as db:
            job = ReconstructionJob(project_id=project_id, profile="balanced", status="SUCCEEDED")
            db.add(job)
            db.flush()
            reconstruction = Reconstruction(project_id=project_id, job_id=job.id, version=1)
            db.add(reconstruction)
            db.commit()
            reconstruction_id = reconstruction.id

        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        rejected = client.post(
            f"/v1/reconstructions/{reconstruction_id}/shares", headers=headers, json={"expires_at": past}
        )
        assert rejected.status_code == 422
        assert client.get(f"/v1/reconstructions/{reconstruction_id}/shares", headers=headers).json() == []

        token = "naive-expiry-token"
        with SessionLocal() as db:
            db.add(
                Share(
                    reconstruction_id=reconstruction_id,
                    token_hash=hashlib.sha256(token.encode()).hexdigest(),
                    expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=5),
                )
            )
            db.commit()
        assert client.get(f"/v1/public/shares/{token}/qr.png").status_code == 200


def test_user_directory_pagination_and_detail() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            root_user = User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            db.add(root_user)
            db.commit()
            root_id = root_user.id
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin = {"Authorization": f"Bearer {root.json()['access_token']}"}
        for email in ("alice@example.com", "bob@example.com"):
            created = client.post("/v1/users", headers=admin, json={"email": email, "password": "correct-horse"})
            assert created.status_code == 201

        page = client.get("/v1/users?limit=1&offset=1", headers=admin).json()
        assert page["total"] == 3
        assert [item["email"] for item in page["items"]] == ["bob@example.com"]
        assert client.get("/v1/users?active=false", headers=admin).json()["total"] == 0
        assert [item["email"] for item in client.get("/v1/users?is_admin=true", headers=admin).json()["items"]] == [
            "root@example.com"
        ]

        bob_id = client.get("/v1/users?query=bob", headers=admin).json()["items"][0]["id"]
        assert client.patch(f"/v1/users/{bob_id}", headers=admin, json={"active": False}).status_code == 200
        deactivated = client.get("/v1/users?active=false", headers=admin).json()
        assert deactivated["total"] == 1 and deactivated["items"][0]["id"] == bob_id
        assert client.patch(f"/v1/users/{bob_id}", headers=admin, json={"active": True}).status_code == 200

        alice = client.post("/v1/auth/login", json={"email": "alice@example.com", "password": "correct-horse"})
        alice_headers = {"Authorization": f"Bearer {alice.json()['access_token']}"}
        bob = client.post("/v1/auth/login", json={"email": "bob@example.com", "password": "correct-horse"})
        bob_headers = {"Authorization": f"Bearer {bob.json()['access_token']}"}
        alpha = client.post("/v1/projects", headers=alice_headers, json={"name": "Alpha"}).json()["id"]
        beta = client.post("/v1/projects", headers=bob_headers, json={"name": "Beta"}).json()["id"]
        invite = client.post(f"/v1/projects/{beta}/members", headers=bob_headers, json={"email": "alice@example.com"})
        assert invite.status_code == 201
        assert (
            client.post(
                "/v1/project-invitations/accept", headers=alice_headers, json={"code": invite.json()["claim_code"]}
            ).status_code
            == 200
        )

        alice_id = client.get("/v1/users?query=alice", headers=admin).json()["items"][0]["id"]
        detail = client.get(f"/v1/users/{alice_id}", headers=admin).json()
        assert detail["email"] == "alice@example.com"
        assert detail["memberships"] == [
            {"project_id": alpha, "name": "Alpha", "role": "owner"},
            {"project_id": beta, "name": "Beta", "role": "member"},
        ]
        assert client.get(f"/v1/users/{root_id}", headers=admin).json()["memberships"] == []

        assert client.get("/v1/users", headers=alice_headers).status_code == 403
        assert client.get(f"/v1/users/{alice_id}", headers=alice_headers).status_code == 403
        missing = client.get("/v1/users/missing", headers=admin)
        assert missing.status_code == 404 and missing.headers["x-error-code"] == "user.not_found"


def test_announcement_fanout_and_delete() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True))
            db.add(User(email="one@example.com", password_hash=hash_password("correct-horse")))
            db.add(User(email="two@example.com", password_hash=hash_password("correct-horse")))
            retired = User(email="retired@example.com", password_hash=hash_password("correct-horse"), active=False)
            db.add(retired)
            db.commit()
            retired_id = retired.id
            root_id = db.scalar(select(User.id).where(User.email == "root@example.com"))
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin = {"Authorization": f"Bearer {root.json()['access_token']}"}
        one = client.post("/v1/auth/login", json={"email": "one@example.com", "password": "correct-horse"})
        one_headers = {"Authorization": f"Bearer {one.json()['access_token']}"}

        published = client.post(
            "/v1/announcements",
            headers=admin,
            json={"title": "维护通知", "body": "今晚 23:00 维护", "level": "warning"},
        )
        assert published.status_code == 201
        announcement = published.json()
        assert announcement["level"] == "warning"
        assert announcement["created_by"] == root_id

        assert [item["id"] for item in client.get("/v1/announcements", headers=admin).json()] == [announcement["id"]]
        assert client.get("/v1/notifications/count", headers=one_headers).json() == {"unread": 1}
        notices = client.get("/v1/notifications", headers=one_headers).json()
        assert [
            (item["kind"], item["announcement_id"], item["title"], item["announcement_level"]) for item in notices
        ] == [("announcement", announcement["id"], "维护通知", "warning")]
        with SessionLocal() as db:
            broadcast = db.scalars(select(Notification).where(Notification.announcement_id == announcement["id"])).all()
            retired_notices = db.scalars(select(Notification).where(Notification.user_id == retired_id)).all()
        assert len(broadcast) == 3
        assert retired_notices == []

        assert client.get("/v1/announcements", headers=one_headers).status_code == 403
        assert (
            client.post("/v1/announcements", headers=one_headers, json={"title": "t", "body": "b"}).status_code == 403
        )
        assert client.delete(f"/v1/announcements/{announcement['id']}", headers=one_headers).status_code == 403
        assert (
            client.post(
                "/v1/announcements", headers=admin, json={"title": "t", "body": "b", "level": "loud"}
            ).status_code
            == 422
        )

        assert client.delete(f"/v1/announcements/{announcement['id']}", headers=admin).status_code == 204
        assert client.get("/v1/notifications", headers=one_headers).json() == []
        assert client.get("/v1/notifications/count", headers=one_headers).json() == {"unread": 0}
        assert client.get("/v1/announcements", headers=admin).json() == []
        missing = client.delete(f"/v1/announcements/{announcement['id']}", headers=admin)
        assert missing.status_code == 404 and missing.headers["x-error-code"] == "announcement.not_found"


def test_notifications_follow_current_project_access() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            root = User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            owner = User(email="owner@example.com", password_hash=hash_password("correct-horse"))
            member = User(email="member@example.com", password_hash=hash_password("correct-horse"))
            db.add_all([root, owner, member])
            db.flush()
            project = Project(name="Scope", owner_id=owner.id)
            db.add(project)
            db.flush()
            db.add(ProjectMember(project_id=project.id, user_id=member.id, role="member"))
            project_notice = Notification(
                user_id=member.id, kind="job_succeeded", title="项目完成", body="场景已就绪", project_id=project.id
            )
            other_notice = Notification(
                user_id=owner.id, kind="job_succeeded", title="项目完成", body="场景已就绪", project_id=project.id
            )
            announcement = Notification(user_id=member.id, kind="announcement", title="公告", body="维护")
            admin_notice = Notification(
                user_id=root.id, kind="job_succeeded", title="项目完成", body="场景已就绪", project_id=project.id
            )
            db.add_all([project_notice, other_notice, announcement, admin_notice])
            db.commit()
            project_id, member_id = project.id, member.id
            notice_id, announcement_id = project_notice.id, announcement.id
            admin_notice_id = admin_notice.id
        admin = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {admin.json()['access_token']}"}
        member_headers = {
            "Authorization": f"Bearer {client.post('/v1/auth/login', json={'email': 'member@example.com', 'password': 'correct-horse'}).json()['access_token']}"
        }
        owner_headers = {
            "Authorization": f"Bearer {client.post('/v1/auth/login', json={'email': 'owner@example.com', 'password': 'correct-horse'}).json()['access_token']}"
        }

        listed = [item["id"] for item in client.get("/v1/notifications", headers=member_headers).json()]
        assert len(listed) == 2 and set(listed) == {announcement_id, notice_id}
        assert client.get("/v1/notifications/count", headers=member_headers).json() == {"unread": 2}
        first_page = client.get("/v1/notifications?limit=1", headers=member_headers).json()
        second_page = client.get("/v1/notifications?limit=1&offset=1", headers=member_headers).json()
        assert len(first_page) == len(second_page) == 1
        assert {first_page[0]["id"], second_page[0]["id"]} == {announcement_id, notice_id}
        for page in (first_page, second_page):
            assert "announcement_level" in page[0]

        with SessionLocal() as db:
            db.execute(
                delete(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == member_id)
            )
            db.commit()

        assert [item["id"] for item in client.get("/v1/notifications", headers=member_headers).json()] == [
            announcement_id
        ]
        assert client.get("/v1/notifications/count", headers=member_headers).json() == {"unread": 1}
        assert client.post("/v1/notifications/read", headers=member_headers, json={"ids": [notice_id]}).json() == {
            "updated": 0
        }
        with SessionLocal() as db:
            assert db.get(Notification, notice_id).read_at is None, "a hidden notice must not be marked read"
            assert db.get(Notification, announcement_id).read_at is None
        assert client.post("/v1/notifications/read", headers=member_headers, json={}).json() == {"updated": 1}

        assert [item["id"] for item in client.get("/v1/notifications", headers=owner_headers).json()] == [
            other_notice.id
        ]
        assert [item["id"] for item in client.get("/v1/notifications", headers=admin_headers).json()] == [
            admin_notice_id
        ]

        with SessionLocal() as db:
            db.get(Project, project_id).deleted_at = now()
            db.commit()

        assert client.get("/v1/notifications", headers=owner_headers).json() == []
        assert client.get("/v1/notifications/count", headers=owner_headers).json() == {"unread": 0}
        assert client.get("/v1/notifications", headers=admin_headers).json() == []

        assert len(client.get("/v1/notifications?limit=1", headers=member_headers).json()) == 1


def test_notification_preferences_and_email_verification(monkeypatch, smtp_sink) -> None:
    monkeypatch.setattr(main, "generate_email_code", lambda: "654321")
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "prefs@example.com", "password": "correct-horse"})
        assert created.status_code == 201
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        assert client.get("/v1/auth/me/notification-preferences", headers=headers).json() == {
            "email_verified": False,
            "email_critical_announcements": False,
            "email_job_results": False,
        }

        denied = client.patch("/v1/auth/me/notification-preferences", headers=headers, json={"email_job_results": True})
        assert denied.status_code == 409
        assert denied.headers["x-error-code"] == "notifications.email_unverified"

        invalid_address = client.post(
            "/v1/auth/me/email-verification", headers=headers, json={"email": "other@example.test"}
        )
        assert invalid_address.status_code == 422
        asked = client.post("/v1/auth/me/email-verification", headers=headers)
        assert asked.status_code == 202
        assert asked.json() == {"status": "accepted"}
        assert len(smtp_sink.messages) == 1
        assert smtp_sink.messages[0]["to"] == "prefs@example.com"
        assert "654321" in decode_captured_message(smtp_sink.messages[0]["data"])[1]

        bad = client.post("/v1/auth/me/email-verification/confirm", headers=headers, json={"code": "000000"})
        assert bad.status_code == 422
        assert bad.headers["x-error-code"] == "auth.invalid_code"

        confirmed = client.post("/v1/auth/me/email-verification/confirm", headers=headers, json={"code": "654321"})
        assert confirmed.status_code == 200
        assert confirmed.json()["email_verified"] is True

        enabled = client.patch(
            "/v1/auth/me/notification-preferences", headers=headers, json={"email_job_results": True}
        )
        assert enabled.status_code == 200
        assert enabled.json() == {
            "email_verified": True,
            "email_critical_announcements": False,
            "email_job_results": True,
        }


def test_notification_email_verification_smtp_unavailable(monkeypatch) -> None:
    monkeypatch.delenv("RESCENE_SMTP_HOST", raising=False)
    main.settings.cache_clear()
    with TestClient(app) as client:
        created = client.post("/v1/auth/register", json={"email": "nosmtp@example.com", "password": "correct-horse"})
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        resp = client.post("/v1/auth/me/email-verification", headers=headers)
        assert resp.status_code == 503
        assert resp.headers["x-error-code"] == "notifications.smtp_unavailable"


def test_announcement_idempotent_and_delivery_counts(smtp_sink) -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="admin@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            subscriber = User(
                email="sub@example.com",
                password_hash=hash_password("correct-horse"),
                email_verified_at=now(),
                email_critical_announcements=True,
            )
            non_subscriber = User(
                email="nosub@example.com",
                password_hash=hash_password("correct-horse"),
                email_verified_at=now(),
            )
            unverified = User(
                email="unverified@example.com",
                password_hash=hash_password("correct-horse"),
                email_critical_announcements=True,
            )
            inactive = User(
                email="inactive@example.com",
                password_hash=hash_password("correct-horse"),
                active=False,
                email_verified_at=now(),
                email_critical_announcements=True,
            )
            db.add_all([admin, subscriber, non_subscriber, unverified, inactive])
            db.commit()
            subscriber_id = subscriber.id

        admin_login = client.post("/v1/auth/login", json={"email": "admin@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

        info = client.post(
            "/v1/announcements",
            headers={**admin_headers, "Idempotency-Key": "info-key"},
            json={"title": "Info", "body": "info body", "level": "info"},
        )
        assert info.status_code == 201
        info_id = info.json()["id"]

        listed = client.get("/v1/announcements", headers=admin_headers).json()
        info_item = next(item for item in listed if item["id"] == info_id)
        assert info_item["recipient_count"] == 4
        assert info_item["read_count"] == 0
        assert info_item["mail_pending"] == 0
        assert info_item["mail_accepted"] == 0
        assert info_item["mail_failed"] == 0

        critical = client.post(
            "/v1/announcements",
            headers={**admin_headers, "Idempotency-Key": "critical-key"},
            json={"title": "Critical", "body": "critical body", "level": "critical"},
        )
        assert critical.status_code == 201
        critical_id = critical.json()["id"]

        with SessionLocal() as db:
            pending = db.scalars(
                select(NotificationEmailOutbox).where(NotificationEmailOutbox.state == "pending")
            ).all()
            assert len(pending) == 1
            notification = db.get(Notification, pending[0].notification_id)
            assert notification.user_id == subscriber_id

        listed = client.get("/v1/announcements", headers=admin_headers).json()
        critical_item = next(item for item in listed if item["id"] == critical_id)
        assert critical_item["recipient_count"] == 4
        assert critical_item["read_count"] == 0
        assert critical_item["mail_pending"] == 1
        assert critical_item["mail_accepted"] == 0

        sub_login = client.post("/v1/auth/login", json={"email": "sub@example.com", "password": "correct-horse"})
        sub_headers = {"Authorization": f"Bearer {sub_login.json()['access_token']}"}
        notices = client.get("/v1/notifications", headers=sub_headers).json()
        sub_notice = next(item for item in notices if item["announcement_id"] == critical_id)
        client.post("/v1/notifications/read", headers=sub_headers, json={"ids": [sub_notice["id"]]})

        listed = client.get("/v1/announcements", headers=admin_headers).json()
        critical_item = next(item for item in listed if item["id"] == critical_id)
        assert critical_item["read_count"] == 1
        assert critical_item["mail_pending"] == 1

        assert drain_outbox(SessionLocal) == 1
        assert len(smtp_sink.messages) == 1
        subject, body = decode_captured_message(smtp_sink.messages[0]["data"])
        assert "Critical" in subject or "Critical" in body
        assert "通知偏好" in body
        assert smtp_sink.messages[0]["to"] == "sub@example.com"
        assert client.get("/v1/notifications/count", headers=sub_headers).json() == {"unread": 1}

        with SessionLocal() as db:
            row = db.get(NotificationEmailOutbox, pending[0].notification_id)
            assert row.state == "accepted"

        listed = client.get("/v1/announcements", headers=admin_headers).json()
        critical_item = next(item for item in listed if item["id"] == critical_id)
        assert critical_item["mail_pending"] == 0
        assert critical_item["mail_accepted"] == 1
        assert critical_item["read_count"] == 1

        retry = client.post(
            "/v1/announcements",
            headers={**admin_headers, "Idempotency-Key": "critical-key"},
            json={"title": "Critical", "body": "critical body", "level": "critical"},
        )
        assert retry.status_code == 201
        assert retry.json()["id"] == critical_id
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(func.count()).select_from(Notification).where(Notification.announcement_id == critical_id)
                )
                == 4
            )
            assert db.scalar(select(func.count()).select_from(NotificationEmailOutbox)) == 1


def test_outbox_respects_verified_opt_in_and_active(smtp_sink) -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="admin2@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            verified_subscriber = User(
                email="verified-sub@example.com",
                password_hash=hash_password("correct-horse"),
                email_verified_at=now(),
                email_critical_announcements=True,
            )
            verified_no_optin = User(
                email="verified-no@example.com",
                password_hash=hash_password("correct-horse"),
                email_verified_at=now(),
            )
            unverified_subscriber = User(
                email="unverified-sub@example.com",
                password_hash=hash_password("correct-horse"),
                email_critical_announcements=True,
            )
            inactive_subscriber = User(
                email="inactive-sub@example.com",
                password_hash=hash_password("correct-horse"),
                active=False,
                email_verified_at=now(),
                email_critical_announcements=True,
            )
            db.add_all([admin, verified_subscriber, verified_no_optin, unverified_subscriber, inactive_subscriber])
            db.commit()
            subscriber_id = verified_subscriber.id

        admin_login = client.post("/v1/auth/login", json={"email": "admin2@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
        client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Critical", "body": "body", "level": "critical"},
        )

        with SessionLocal() as db:
            rows = db.scalars(select(NotificationEmailOutbox)).all()
            assert len(rows) == 1
            notification = db.get(Notification, rows[0].notification_id)
            assert notification.user_id == subscriber_id


def test_outbox_smtp_failure_ambiguous_and_expired_lease(smtp_sink) -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="admin3@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            subscriber = User(
                email="sub3@example.com",
                password_hash=hash_password("correct-horse"),
                email_verified_at=now(),
                email_critical_announcements=True,
            )
            db.add_all([admin, subscriber])
            db.commit()
            subscriber_id = subscriber.id

        admin_login = client.post("/v1/auth/login", json={"email": "admin3@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

        rejected = client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Rejected", "body": "body", "level": "critical"},
        ).json()["id"]
        smtp_sink.rcpt_status = 550
        assert drain_outbox(SessionLocal) == 1
        smtp_sink.rcpt_status = 250
        with SessionLocal() as db:
            row = db.scalars(
                select(NotificationEmailOutbox).join(Notification).where(Notification.announcement_id == rejected)
            ).one()
            assert row.state == "failed"
            assert row.error_code == "smtp_rcpt_550"

        ambiguous = client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Ambiguous", "body": "body", "level": "critical"},
        ).json()["id"]
        smtp_sink.disconnect_after_data = True
        assert drain_outbox(SessionLocal) == 1
        smtp_sink.disconnect_after_data = False
        with SessionLocal() as db:
            row = db.scalars(
                select(NotificationEmailOutbox).join(Notification).where(Notification.announcement_id == ambiguous)
            ).one()
            assert row.state == "unknown"
            assert row.error_code == "smtp_disconnect_after_data"
        assert drain_outbox(SessionLocal) == 0
        assert len(smtp_sink.messages) == 1, "the sink stored the message even though it did not reply"

        recovered = client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Recovered", "body": "body", "level": "critical"},
        ).json()["id"]
        abandoned = client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Abandoned", "body": "body", "level": "critical"},
        ).json()["id"]
        with SessionLocal() as db:
            ids = {}
            for announcement_id, state in ((recovered, "leased"), (abandoned, "sending")):
                notification_id = db.scalar(
                    select(Notification.id).where(
                        Notification.announcement_id == announcement_id, Notification.user_id == subscriber_id
                    )
                )
                ids[announcement_id] = notification_id
                row = db.get(NotificationEmailOutbox, notification_id)
                row.state = state
                row.lease_id = f"expired-{state}"
                row.lease_until = now() - timedelta(seconds=1)
            db.commit()
        assert drain_outbox(SessionLocal) == 2
        with SessionLocal() as db:
            assert db.get(NotificationEmailOutbox, ids[recovered]).state == "accepted"
            assert db.get(NotificationEmailOutbox, ids[abandoned]).state == "unknown"
        assert len(smtp_sink.messages) == 2

        transient = client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Delayed", "body": "body", "level": "critical"},
        ).json()["id"]
        smtp_sink.rcpt_status = 450
        for attempt, minutes in ((1, 1), (2, 5), (3, 0)):
            started = now()
            assert drain_outbox(SessionLocal) == 1
            assert drain_outbox(SessionLocal) == 0
            with SessionLocal() as db:
                row = db.scalars(
                    select(NotificationEmailOutbox).join(Notification).where(Notification.announcement_id == transient)
                ).one()
                assert row.attempts == attempt
                assert row.error_code == "smtp_rcpt_450"
                if minutes:
                    assert row.state == "pending"
                    delay = row.next_attempt_at.replace(tzinfo=UTC) - started
                    assert timedelta(minutes=minutes) <= delay < timedelta(minutes=minutes, seconds=5)
                    row.next_attempt_at = started - timedelta(seconds=1)
                    db.commit()
                else:
                    assert row.state == "failed"
        assert len(smtp_sink.messages) == 2


def test_job_result_notification_email_only_on_final_state(monkeypatch, smtp_sink) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    main.settings.cache_clear()
    grant = TemporaryCredentials("id", "secret", "token", "later")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: grant))
    try:
        with TestClient(app) as client:
            with SessionLocal() as db:
                user = User(
                    email="jobmail@example.com",
                    password_hash=hash_password("correct-horse"),
                    email_verified_at=now(),
                    email_job_results=True,
                )
                db.add(user)
                db.commit()

            login = client.post("/v1/auth/login", json={"email": "jobmail@example.com", "password": "correct-horse"})
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            worker = {"Authorization": "Bearer worker-test-token", "X-Worker-Id": "job-worker"}
            project_id = client.post("/v1/projects", headers=headers, json={"name": "JobMail"}).json()["id"]
            with SessionLocal() as db:
                asset = Asset(
                    project_id=project_id,
                    object_key="photo",
                    filename="photo.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status="READY",
                    sha256="a" * 64,
                )
                db.add(asset)
                db.commit()
                asset_id = asset.id

            job_id = client.post(
                f"/v1/projects/{project_id}/jobs", headers=headers, json={"asset_ids": [asset_id]}
            ).json()["id"]
            leased = client.post("/v1/worker/lease", headers=worker).json()["job"]
            retry_fail = client.post(
                f"/v1/worker/jobs/{job_id}/fail",
                headers={**worker, "X-Lease-Attempt": str(leased["attempt"])},
                json={"error_code": "E_RETRY", "error_message": "retry", "retryable": True},
            )
            assert retry_fail.json()["status"] == "QUEUED"
            with SessionLocal() as db:
                assert db.scalar(select(func.count()).select_from(NotificationEmailOutbox)) == 0

            leased2 = client.post("/v1/worker/lease", headers=worker).json()["job"]
            assert leased2["job_id"] == job_id
            final_fail = client.post(
                f"/v1/worker/jobs/{job_id}/fail",
                headers={**worker, "X-Lease-Attempt": str(leased2["attempt"])},
                json={"error_code": "E_FINAL", "error_message": "final", "retryable": False},
            )
            assert final_fail.json()["status"] == "FAILED"
            with SessionLocal() as db:
                outbox = db.scalars(select(NotificationEmailOutbox)).all()
                assert len(outbox) == 1
                notification = db.get(Notification, outbox[0].notification_id)
                assert notification.kind == "job.failed"

            assert drain_outbox(SessionLocal) == 1
            assert len(smtp_sink.messages) == 1
            _, body = decode_captured_message(smtp_sink.messages[0]["data"])
            assert "任务失败" in body or "失败" in body

            job2_id = client.post(
                f"/v1/projects/{project_id}/jobs", headers=headers, json={"asset_ids": [asset_id]}
            ).json()["id"]
            leased3 = client.post("/v1/worker/lease", headers=worker).json()["job"]
            completion = {
                "artifacts": [
                    {
                        "kind": kind,
                        "object_key": f"{leased3['output_prefix']}artifacts/{kind}/result",
                        "sha256": "a" * 64,
                        "size": 10,
                        "content_type": "application/octet-stream",
                    }
                    for kind in ("spz", "ply", "metrics", "report")
                ]
            }
            complete = client.post(
                f"/v1/worker/jobs/{job2_id}/complete",
                headers={**worker, "X-Lease-Attempt": str(leased3["attempt"])},
                json=completion,
            )
            assert complete.status_code == 200
            with SessionLocal() as db:
                outbox = db.scalars(select(NotificationEmailOutbox)).all()
                success_rows = [
                    row for row in outbox if db.get(Notification, row.notification_id).kind == "job.succeeded"
                ]
                assert len(success_rows) == 1

            before = len(smtp_sink.messages)
            assert drain_outbox(SessionLocal) == 1
            assert len(smtp_sink.messages) == before + 1
            _, body = decode_captured_message(smtp_sink.messages[-1]["data"])
            assert "任务成功" in body or "成功" in body
    finally:
        main.settings.cache_clear()


def test_outbox_skips_when_subscription_revoked(smtp_sink) -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            admin = User(email="admin4@example.com", password_hash=hash_password("correct-horse"), is_admin=True)
            subscriber = User(
                email="sub4@example.com",
                password_hash=hash_password("correct-horse"),
                email_verified_at=now(),
                email_critical_announcements=True,
            )
            db.add_all([admin, subscriber])
            db.commit()

        admin_login = client.post("/v1/auth/login", json={"email": "admin4@example.com", "password": "correct-horse"})
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
        sub_login = client.post("/v1/auth/login", json={"email": "sub4@example.com", "password": "correct-horse"})
        sub_headers = {"Authorization": f"Bearer {sub_login.json()['access_token']}"}

        client.post(
            "/v1/announcements",
            headers=admin_headers,
            json={"title": "Revoked", "body": "body", "level": "critical"},
        )

        revoked = client.patch(
            "/v1/auth/me/notification-preferences",
            headers=sub_headers,
            json={"email_critical_announcements": False},
        )
        assert revoked.status_code == 200

        assert drain_outbox(SessionLocal) == 1
        assert len(smtp_sink.messages) == 0
        with SessionLocal() as db:
            row = db.scalars(select(NotificationEmailOutbox)).one()
            assert row.state == "skipped"
            assert row.error_code == "skipped_ineligible"


def test_global_audit_filters_and_csv() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True))
            db.commit()
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin = {"Authorization": f"Bearer {root.json()['access_token']}"}
        owner = client.post("/v1/auth/register", json={"email": "owner@example.com", "password": "correct-horse"})
        owner_headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        project_id = client.post("/v1/projects", headers=owner_headers, json={"name": "Audited"}).json()["id"]
        assert (
            client.patch(f"/v1/projects/{project_id}", headers=owner_headers, json={"name": "Renamed"}).status_code
            == 200
        )
        assert (
            client.post("/v1/announcements", headers=admin, json={"title": "公告", "body": "内容"}).status_code == 201
        )
        target = client.get("/v1/users?query=owner", headers=admin).json()["items"][0]["id"]
        assert client.patch(f"/v1/users/{target}", headers=admin, json={"is_admin": True}).status_code == 200

        everything = client.get("/v1/audit?limit=100", headers=admin).json()
        assert everything["total"] == len(everything["items"])
        assert all("actor_username" in item for item in everything["items"])
        assert {item["action"] for item in everything["items"]} >= {
            "user.register",
            "project.create",
            "project.rename",
            "announcement.publish",
            "user.update",
        }

        by_actor = client.get("/v1/audit?actor=OWNER", headers=admin).json()
        assert by_actor["items"] and {item["actor_email"] for item in by_actor["items"]} == {"owner@example.com"}

        by_prefix = client.get("/v1/audit?action=user.", headers=admin).json()
        assert {item["action"] for item in by_prefix["items"]} == {"user.register", "user.update"}

        by_project = client.get(f"/v1/audit?project_id={project_id}", headers=admin).json()
        assert by_project["items"] and all(item["project_id"] == project_id for item in by_project["items"])
        assert by_project["items"][0]["project_name"] == "Renamed"

        actions = client.get("/v1/audit/actions", headers=admin).json()
        assert actions == sorted(actions) and "project.rename" in actions

        future = (now() + timedelta(days=1)).isoformat().replace("+00:00", "Z")
        assert client.get(f"/v1/audit?since={future}", headers=admin).json()["total"] == 0
        past = (now() - timedelta(days=1)).isoformat().replace("+00:00", "Z")
        assert client.get(f"/v1/audit?since={past}", headers=admin).json()["total"] == everything["total"]
        invalid = client.get("/v1/audit?since=nope", headers=admin)
        assert invalid.status_code == 422 and invalid.headers["x-error-code"] == "audit.invalid_time"

        exported = client.get("/v1/audit.csv?action=project.", headers=admin)
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/csv")
        assert 'filename="audit.csv"' in exported.headers["content-disposition"]
        rows = exported.text.lstrip("\ufeff").strip().splitlines()
        assert rows[0] == "time,actor,action,target_type,target_id,project_id,project_name,metadata"
        assert len(rows) - 1 == client.get("/v1/audit?action=project.", headers=admin).json()["total"]

        assert client.patch(f"/v1/users/{target}", headers=admin, json={"is_admin": False}).status_code == 200
        assert client.get("/v1/audit", headers=owner_headers).status_code == 403
        assert client.get("/v1/audit.csv", headers=owner_headers).status_code == 403
        assert client.get("/v1/audit/actions", headers=owner_headers).status_code == 403


def test_audit_username_filter_reversed_bounds_redaction_and_csv_safety() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="root@example.com", password_hash=hash_password("correct-horse"), is_admin=True))
            db.commit()
        root = client.post("/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse"})
        admin = {"Authorization": f"Bearer {root.json()['access_token']}"}
        root_id = client.get("/v1/auth/me", headers=admin).json()["id"]

        scout = client.post("/v1/auth/register", json={"email": "scout@example.com", "password": "correct-horse"})
        scout_headers = {"Authorization": f"Bearer {scout.json()['access_token']}"}
        assert client.patch("/v1/auth/me", headers=scout_headers, json={"username": "scout_user"}).status_code == 200

        owner = client.post("/v1/auth/register", json={"email": "owner@example.com", "password": "correct-horse"})
        owner_headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
        assert client.patch("/v1/auth/me", headers=owner_headers, json={"username": "owner_user"}).status_code == 200
        assert client.post("/v1/projects", headers=owner_headers, json={"name": "=SUM(A1:A9)"}).status_code == 201

        by_username = client.get("/v1/audit?actor=scout_user", headers=admin)
        assert by_username.status_code == 200
        assert by_username.json()["total"] >= 1
        assert {item["actor_username"] for item in by_username.json()["items"]} == {"scout_user"}
        assert {item["actor_email"] for item in by_username.json()["items"]} == {"scout@example.com"}

        later = (now() + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        earlier = (now() - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        bad_json = client.get(f"/v1/audit?since={later}&until={earlier}", headers=admin)
        assert bad_json.status_code == 422
        assert bad_json.headers["x-error-code"] == "audit.invalid_time"
        bad_csv = client.get(f"/v1/audit.csv?since={later}&until={earlier}", headers=admin)
        assert bad_csv.status_code == 422
        assert bad_csv.headers["x-error-code"] == "audit.invalid_time"

        with SessionLocal() as db:
            db.add(
                AuditLog(
                    actor_id=root_id,
                    action="test.sensitive_metadata",
                    target_type="test",
                    target_id="sensitive-1",
                    metadata_json={
                        "password": "hunter2",
                        "nested": {"code": "123456", "token": "secret-token"},
                        "signature": "0xdeadbeef",
                        "safe_note": "visible",
                    },
                )
            )
            db.commit()

        sensitive = client.get("/v1/audit?action=test.sensitive_metadata", headers=admin).json()
        assert sensitive["total"] == 1
        meta = sensitive["items"][0]["metadata"]
        meta_text = str(meta)
        assert "hunter2" not in meta_text
        assert "123456" not in meta_text
        assert "secret-token" not in meta_text
        assert "0xdeadbeef" not in meta_text
        assert meta.get("safe_note") == "visible"

        exported = client.get("/v1/audit.csv?action=test.sensitive_metadata", headers=admin)
        assert exported.status_code == 200
        assert exported.text.startswith("\ufeff")
        csv_text = exported.text.lstrip("\ufeff")
        assert "hunter2" not in csv_text
        assert "123456" not in csv_text
        assert "secret-token" not in csv_text
        assert "0xdeadbeef" not in csv_text
        rows = list(csv.reader(io.StringIO(csv_text)))
        assert rows[0] == [
            "time",
            "actor",
            "action",
            "target_type",
            "target_id",
            "project_id",
            "project_name",
            "metadata",
        ]

        project_csv = client.get("/v1/audit.csv?action=project.", headers=admin)
        assert project_csv.text.startswith("\ufeff")
        project_rows = list(csv.reader(io.StringIO(project_csv.text.lstrip("\ufeff"))))
        project_cells = [row[6] for row in project_rows[1:]]
        assert any(cell.startswith("'=SUM") for cell in project_cells)

        assert client.get("/v1/audit?action=test.sensitive_metadata", headers=scout_headers).status_code == 403
        assert client.get("/v1/audit.csv?action=test.sensitive_metadata", headers=scout_headers).status_code == 403


def test_job_logs_append_read_and_retention(monkeypatch) -> None:
    monkeypatch.setenv("RESCENE_WORKER_TOKEN", "worker-test-token")
    main.settings.cache_clear()
    grant = TemporaryCredentials("id", "secret", "token", "later")
    monkeypatch.setattr(main, "storage", lambda: SimpleNamespace(worker_credentials=lambda *_: grant))
    try:
        with TestClient(app) as client:
            owner = client.post("/v1/auth/register", json={"email": "logger@example.com", "password": "correct-horse"})
            headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
            worker = {"Authorization": "Bearer worker-test-token", "X-Worker-Id": "log-worker"}
            project_id = client.post("/v1/projects", headers=headers, json={"name": "Logs"}).json()["id"]
            with SessionLocal() as db:
                asset = Asset(
                    project_id=project_id,
                    object_key="photo",
                    filename="photo.jpg",
                    size=10,
                    content_type="image/jpeg",
                    status="READY",
                    sha256="a" * 64,
                )
                db.add(asset)
                db.commit()
                asset_id = asset.id
            job_id = client.post(
                f"/v1/projects/{project_id}/jobs", headers=headers, json={"asset_ids": [asset_id]}
            ).json()["id"]
            leased = client.post("/v1/worker/lease", headers=worker).json()["job"]
            route = f"/v1/worker/jobs/{job_id}/logs"
            lines = [
                {"level": "info", "message": "colmap started"},
                {"level": "warning", "message": "sparse model warning"},
                {"level": "error", "message": "gsplat failed to converge"},
            ]
            assert client.post(route, headers=worker, json={"attempt": leased["attempt"], "lines": lines}).json() == {
                "accepted": 3
            }

            logs = client.get(f"/v1/jobs/{job_id}/logs", headers=headers).json()["items"]
            assert [item["message"] for item in logs] == [line["message"] for line in lines]
            assert [item["level"] for item in logs] == ["info", "warning", "error"]
            assert all("attempt" in item and isinstance(item["attempt"], int) for item in logs)
            assert {item["attempt"] for item in logs} == {leased["attempt"]}
            assert logs[0]["created_at"] and logs[0]["id"] < logs[1]["id"] < logs[2]["id"]

            tail = client.get(f"/v1/jobs/{job_id}/logs?after_id={logs[0]['id']}", headers=headers).json()["items"]
            assert [item["message"] for item in tail] == ["sparse model warning", "gsplat failed to converge"]
            head = client.get(f"/v1/jobs/{job_id}/logs?before_id={logs[2]['id']}", headers=headers).json()["items"]
            assert [item["message"] for item in head] == ["colmap started", "sparse model warning"]
            errors = client.get(f"/v1/jobs/{job_id}/logs?level=error", headers=headers).json()["items"]
            assert [item["message"] for item in errors] == ["gsplat failed to converge"]

            stale = client.post(route, headers=worker, json={"attempt": leased["attempt"] + 5, "lines": lines})
            assert stale.status_code == 409
            assert client.get("/v1/jobs/missing/logs", headers=headers).status_code == 404
            outsider = client.post(
                "/v1/auth/register", json={"email": "nosey@example.com", "password": "correct-horse"}
            )
            outsider_headers = {"Authorization": f"Bearer {outsider.json()['access_token']}"}
            assert client.get(f"/v1/jobs/{job_id}/logs", headers=outsider_headers).status_code == 403

            with SessionLocal() as db:
                db.add(
                    JobLog(
                        job_id=job_id,
                        attempt=leased["attempt"] + 1,
                        level="debug",
                        message="retry debug line",
                    )
                )
                db.commit()
            multi_attempt = client.get(f"/v1/jobs/{job_id}/logs", headers=headers).json()["items"]
            assert len(multi_attempt) == 4
            assert {item["attempt"] for item in multi_attempt} == {leased["attempt"], leased["attempt"] + 1}

            monkeypatch.setenv("RESCENE_JOB_LOG_LIMIT", "2")
            main.settings.cache_clear()
            client.post(
                route,
                headers=worker,
                json={
                    "attempt": leased["attempt"],
                    "lines": [{"level": "info", "message": "tail one"}, {"level": "info", "message": "tail two"}],
                },
            )
            trimmed = client.get(f"/v1/jobs/{job_id}/logs?limit=500", headers=headers).json()["items"]
            assert [item["message"] for item in trimmed] == ["tail one", "tail two"]
    finally:
        main.settings.cache_clear()


def captured_codes(monkeypatch) -> list[tuple[str, str, str]]:
    """Stand in for SMTP and record the plaintext the mail would have carried."""
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        main, "deliver_email_code", lambda recipient, code, purpose: sent.append((recipient, code, purpose))
    )
    return sent


def test_email_code_login_spends_the_mailed_code_once(monkeypatch) -> None:
    sent = captured_codes(monkeypatch)
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="code@example.com", password_hash=hash_password("correct-horse")))
            db.commit()

        asked = client.post("/v1/auth/email-code", json={"email": "code@example.com", "purpose": "login"})
        assert asked.status_code == 202
        assert asked.json() == {"status": "accepted"}
        assert len(sent) == 1
        recipient, code, purpose = sent[0]
        assert (recipient, purpose, len(code)) == ("code@example.com", "login", 6)

        wrong = "000000" if code != "000000" else "111111"
        denied = client.post("/v1/auth/email-code/login", json={"email": recipient, "code": wrong})
        assert denied.status_code == 401
        assert denied.headers["x-error-code"] == "auth.invalid_code"

        signed_in = client.post("/v1/auth/email-code/login", json={"email": recipient, "code": code})
        assert signed_in.status_code == 200
        headers = {"Authorization": f"Bearer {signed_in.json()['access_token']}"}
        assert client.get("/v1/auth/me", headers=headers).status_code == 200

        replayed = client.post("/v1/auth/email-code/login", json={"email": recipient, "code": code})
        assert replayed.status_code == 401
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == recipient))
            assert user is not None
            assert user.email_verified_at is not None, "successful email code login should record verification time"
            assert db.scalar(select(AuditLog.action).where(AuditLog.action == "auth.email_code_login"))


def test_password_reset_code_replaces_the_password_and_retires_sessions(monkeypatch) -> None:
    sent = captured_codes(monkeypatch)
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="reset@example.com", password_hash=hash_password("correct-horse")))
            db.commit()
        old_login = client.post("/v1/auth/login", json={"email": "reset@example.com", "password": "correct-horse"})
        old_headers = {"Authorization": f"Bearer {old_login.json()['access_token']}"}

        assert (
            client.post("/v1/auth/email-code", json={"email": "reset@example.com", "purpose": "reset"}).status_code
            == 202
        )
        assert len(sent) == 1
        _, code, purpose = sent[0]
        assert purpose == "reset"

        reset = client.post(
            "/v1/auth/password-reset",
            json={"email": "reset@example.com", "code": code, "new_password": "correct-horse-battery"},
        )
        assert reset.status_code == 200
        new_headers = {"Authorization": f"Bearer {reset.json()['access_token']}"}
        assert client.get("/v1/auth/me", headers=new_headers).status_code == 200
        assert client.get("/v1/auth/me", headers=old_headers).status_code == 401
        assert (
            client.post("/v1/auth/login", json={"email": "reset@example.com", "password": "correct-horse"}).status_code
            == 401
        )
        assert (
            client.post(
                "/v1/auth/login", json={"email": "reset@example.com", "password": "correct-horse-battery"}
            ).status_code
            == 200
        )
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == "reset@example.com"))
            assert user is not None
            assert user.email_verified_at is not None, "successful reset should record verification time"
            assert db.scalar(select(AuditLog.action).where(AuditLog.action == "auth.password_reset"))


def test_password_reset_rolls_back_code_when_reset_fails(monkeypatch) -> None:
    sent = captured_codes(monkeypatch)
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="rollback@example.com", password_hash=hash_password("correct-horse")))
            db.commit()
        assert (
            client.post("/v1/auth/email-code", json={"email": "rollback@example.com", "purpose": "reset"}).status_code
            == 202
        )
        code = sent[0][1]
        original_audit = main.audit

        def fail_reset_audit(*args, **kwargs):
            if args[2] == "auth.password_reset":
                raise RuntimeError("audit unavailable")
            return original_audit(*args, **kwargs)

        monkeypatch.setattr(main, "audit", fail_reset_audit)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            client.post(
                "/v1/auth/password-reset",
                json={"email": "rollback@example.com", "code": code, "new_password": "new-correct-horse"},
            )
        with SessionLocal() as db:
            record = db.scalar(select(EmailAuthCode).where(EmailAuthCode.purpose == "reset"))
            assert record.consumed_at is None and record.attempts == 0
        monkeypatch.setattr(main, "audit", original_audit)
        assert (
            client.post(
                "/v1/auth/password-reset",
                json={"email": "rollback@example.com", "code": code, "new_password": "new-correct-horse"},
            ).status_code
            == 200
        )


def test_unknown_address_gets_the_same_answer_without_mail(monkeypatch) -> None:
    sent = captured_codes(monkeypatch)
    with TestClient(app) as client:
        asked = client.post("/v1/auth/email-code", json={"email": "nobody@example.com", "purpose": "login"})
        assert asked.status_code == 202
        assert asked.json() == {"status": "accepted"}
        assert sent == []
        denied = client.post("/v1/auth/email-code/login", json={"email": "nobody@example.com", "code": "123456"})
        assert denied.status_code == 401
        assert denied.headers["x-error-code"] == "auth.invalid_code"


def test_resend_cooldown_and_hourly_cap_keep_one_mail(monkeypatch) -> None:
    sent = captured_codes(monkeypatch)
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(User(email="throttle@example.com", password_hash=hash_password("correct-horse")))
            db.commit()

        for _ in range(2):
            response = client.post("/v1/auth/email-code", json={"email": "throttle@example.com", "purpose": "login"})
            assert response.status_code == 202
        assert len(sent) == 1

        monkeypatch.setenv("RESCENE_EMAIL_CODE_COOLDOWN_SECONDS", "0")
        main.settings.cache_clear()
        try:
            for _ in range(6):
                response = client.post(
                    "/v1/auth/email-code", json={"email": "throttle@example.com", "purpose": "login"}
                )
                assert response.status_code == 202
            assert len(sent) == 1 + 4
        finally:
            main.settings.cache_clear()


def test_expired_and_exhausted_codes_are_refused(monkeypatch) -> None:
    sent = captured_codes(monkeypatch)
    with TestClient(app) as client:
        with SessionLocal() as db:
            user = User(email="expire@example.com", password_hash=hash_password("correct-horse"))
            db.add(user)
            db.flush()
            db.add(
                EmailAuthCode(
                    user_id=user.id,
                    purpose="login",
                    code_hash=hash_email_code(user.id, "login", "135790"),
                    expires_at=now() - timedelta(minutes=1),
                )
            )
            db.commit()

        expired = client.post("/v1/auth/email-code/login", json={"email": "expire@example.com", "code": "135790"})
        assert expired.status_code == 401
        assert expired.headers["x-error-code"] == "auth.invalid_code"

        monkeypatch.setenv("RESCENE_EMAIL_CODE_COOLDOWN_SECONDS", "0")
        main.settings.cache_clear()
        try:
            assert (
                client.post("/v1/auth/email-code", json={"email": "expire@example.com", "purpose": "login"}).status_code
                == 202
            )
        finally:
            main.settings.cache_clear()
        _, code, _ = sent[-1]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            denied = client.post("/v1/auth/email-code/login", json={"email": "expire@example.com", "code": wrong})
            assert denied.status_code == 401
        exhausted = client.post("/v1/auth/email-code/login", json={"email": "expire@example.com", "code": code})
        assert exhausted.status_code == 429
        assert exhausted.headers["x-error-code"] == "auth.rate_limited"


def test_validation_errors_do_not_echo_submitted_secrets() -> None:
    with TestClient(app) as client:
        register = client.post(
            "/v1/auth/register",
            json={"email": "leak-check@example.com", "password": "leaky-pass"},
        )
        assert register.status_code == 422
        assert "leaky-pass" not in register.text

        ambiguous = client.post(
            "/v1/auth/login",
            json={
                "email": "leak-check@example.com",
                "identifier": "leak-check@example.com",
                "password": "correct-horse-battery",
            },
        )
        assert ambiguous.status_code == 422
        assert "correct-horse-battery" not in ambiguous.text
        assert "leak-check@example.com" not in ambiguous.text

        code = client.post(
            "/v1/auth/email-code/login",
            json={"email": "leak-check@example.com", "code": "12ab56"},
        )
        assert code.status_code == 422
        assert "12ab56" not in code.text
