from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any, TypeVar

from starlette.responses import JSONResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

JOB_EVENT_CAPACITY_CODE = "job.events_capacity"
JOB_EVENT_CAPACITY_DETAIL = "Too many job event streams"

T = TypeVar("T")


class JobEventAdmission:
    """Per-process budget for concurrent job event streams.

    The lock protects only the counters; no database work or await happens
    under it. Reservation and release are exactly once per response.
    """

    def __init__(self, limit: int, per_user: int) -> None:
        self._limit = limit
        self._per_user = per_user
        self._lock = threading.Lock()
        self._active = 0
        self._accounts: dict[str, int] = {}

    def reserve(self, user_id: str) -> bool:
        with self._lock:
            if self._active >= self._limit:
                return False
            account = self._accounts.get(user_id, 0)
            if account >= self._per_user:
                return False
            self._active += 1
            self._accounts[user_id] = account + 1
            return True

    def release(self, user_id: str) -> None:
        with self._lock:
            account = self._accounts[user_id]
            if account == 1:
                del self._accounts[user_id]
            else:
                self._accounts[user_id] = account - 1
            self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


class JobEventStreamingResponse(StreamingResponse):
    """SSE response that owns one admission reservation for its whole life."""

    def __init__(
        self,
        content: Any,
        *,
        admission: JobEventAdmission,
        user_id: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(content, **kwargs)
        self._admission = admission
        self._user_id = user_id
        self._pending_read: asyncio.Task[Any] | None = None

    async def read_batch(self, fn: Callable[..., T], *args: Any) -> T:
        """Run one database batch in a worker and shield it from cancellation."""
        task = asyncio.create_task(asyncio.to_thread(fn, *args))
        self._pending_read = task
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._pending_read is task:
                self._pending_read = None
                if not task.cancelled():
                    task.exception()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._admission.reserve(self._user_id):
            response = JSONResponse(
                {"detail": JOB_EVENT_CAPACITY_DETAIL},
                status_code=429,
                headers={"X-Error-Code": JOB_EVENT_CAPACITY_CODE, "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._finish()

    def _finish(self) -> None:
        task = self._pending_read
        self._pending_read = None
        if task is None:
            self._admission.release(self._user_id)
        elif task.done():
            if not task.cancelled():
                task.exception()
            self._admission.release(self._user_id)
        else:
            task.add_done_callback(self._on_read_finished)

    def _on_read_finished(self, task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            task.exception()
        self._admission.release(self._user_id)
