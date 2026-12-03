from datetime import UTC, datetime, timedelta

import pytest

from rescene_worker.main import JobCredentials

ENDPOINT = "/v1/worker/jobs/j1"


class StubApi:
    def __init__(self, expiration: str) -> None:
        self.expiration = expiration
        self.calls: list[str] = []

    def post(self, path: str) -> dict[str, str]:
        self.calls.append(path)
        return {
            "access_key_id": "new-ak",
            "access_key_secret": "new-sk",
            "security_token": "new-token",
            "expiration": self.expiration,
        }


class FailingApi:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def post(self, path: str) -> dict[str, str]:
        self.calls.append(path)
        raise OSError("credentials refresh failed")


def _grant(expiration: datetime, access_key_id: str = "old-ak") -> dict[str, str]:
    return {
        "access_key_id": access_key_id,
        "access_key_secret": "old-sk",
        "security_token": "old-token",
        "expiration": expiration.isoformat(),
    }


def test_credentials_reuse_a_grant_with_more_than_two_minutes() -> None:
    api = StubApi((datetime.now(UTC) + timedelta(hours=1)).isoformat())
    credentials = JobCredentials(api, ENDPOINT, _grant(datetime.now(UTC) + timedelta(hours=1)))

    first = credentials.get_credentials()
    second = credentials.get_credentials()

    assert api.calls == []
    assert first.access_key_id == "old-ak"
    assert second.access_key_id == "old-ak"


def test_credentials_refresh_when_less_than_two_minutes_remain() -> None:
    api = StubApi((datetime.now(UTC) + timedelta(hours=1)).isoformat())
    credentials = JobCredentials(api, ENDPOINT, _grant(datetime.now(UTC) + timedelta(seconds=60)))

    refreshed = credentials.get_credentials()
    assert api.calls == [f"{ENDPOINT}/credentials"]
    assert refreshed.access_key_id == "new-ak"

    again = credentials.get_credentials()
    assert api.calls == [f"{ENDPOINT}/credentials"]
    assert again.access_key_id == "new-ak"


def test_credentials_refresh_failure_propagates() -> None:
    api = FailingApi()
    credentials = JobCredentials(api, ENDPOINT, _grant(datetime.now(UTC) + timedelta(seconds=60)))

    with pytest.raises(OSError):
        credentials.get_credentials()

    assert api.calls == [f"{ENDPOINT}/credentials"]
