"""Argument parsing and process management for the interactive terminal."""

import asyncio
import codecs
import os
import signal
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

OutputSource = Literal["stdout", "stderr"]
# The writer receives one sanitized display row, without a line terminator.
OutputWriter = Callable[[OutputSource, str], None]
_LINE_BREAKS = frozenset("\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029")
_BLOCK_SIZE = 8192
_MAX_ROW = 4096
_TERM_GRACE = 0.25
_WINDOWS_BOOTSTRAP = """
import os
import runpy
import sys

# A Windows venv may launch the real interpreter in a separate process.
print(os.getpid(), flush=True)
if sys.stdin.buffer.read(1) != b"1":
    raise SystemExit(1)
runpy.run_module("rescene.cli", run_name="__main__", alter_sys=True)
"""


@dataclass(frozen=True, slots=True)
class CliResult:
    """Actual child exit status, or no status when cancelled before launch."""

    returncode: int | None
    cancelled: bool


CliRunner = Callable[[list[str], OutputWriter, asyncio.Event], Awaitable[CliResult]]


def check_single_line(text: str) -> None:
    """Reject inputs a single-line composer cannot safely submit."""
    if "\0" in text:
        raise ValueError("命令不能包含 NUL 字符。")
    if not _LINE_BREAKS.isdisjoint(text):
        raise ValueError("每次只能输入一行命令。")


def parse_argv(text: str) -> list[str]:
    """Split one command into CLI arguments without shell or backslash expansion."""
    check_single_line(text)
    args: list[str] = []
    word: list[str] = []
    quote = ""
    started = False
    for char in text:
        if quote:
            if char == quote:
                quote = ""
            else:
                word.append(char)
        elif char in "\"'":
            quote = char
            started = True
        elif char.isspace():
            if started:
                args.append("".join(word))
                word.clear()
                started = False
        else:
            word.append(char)
            started = True
    if quote:
        raise ValueError("引号未闭合。")
    if started:
        args.append("".join(word))
    if args and args[0].casefold() in {"rescene", "rescene.exe"}:
        args.pop(0)
    if args:
        args[0] = args[0].removeprefix("/")
    return args


class _OutputRows:
    """Decode one pipe incrementally and remove terminal sequences without rendering them."""

    def __init__(self, source: OutputSource, write: OutputWriter) -> None:
        self._source = source
        self._write = write
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._row: list[str] = []
        self._escape = ""
        self._after_cr = False

    def _emit(self) -> None:
        self._write(self._source, "".join(self._row))
        self._row.clear()

    def _skip_escape(self, char: str) -> bool:
        if self._escape == "string":
            if char in "\x07\x18\x1a\x9c":
                self._escape = ""
            elif char == "\x1b":
                self._escape = "string-end"
        elif self._escape == "string-end":
            self._escape = "" if char in "\\\x07\x18\x1a\x9c" else "string"
        elif char == "\x1b":
            self._escape = "escape"
        elif self._escape == "escape":
            if char == "[":
                self._escape = "csi"
            elif char in "]PX^_":
                self._escape = "string"
            elif not " " <= char <= "/":
                self._escape = ""
        elif self._escape == "csi":
            if "@" <= char <= "~" or char in "\x18\x1a":
                self._escape = ""
        elif char == "\x9b":
            self._escape = "csi"
        elif char in "\x90\x98\x9d\x9e\x9f":
            self._escape = "string"
        else:
            return False
        return True

    def feed(self, block: bytes, *, final: bool = False) -> None:
        for char in self._decoder.decode(block, final=final):
            if self._skip_escape(char):
                continue
            if char == "\r":
                self._emit()
                self._after_cr = True
            elif char == "\n":
                if not self._after_cr:
                    self._emit()
                self._after_cr = False
            elif char == "\t" or (char >= " " and not "\x7f" <= char <= "\x9f"):
                self._after_cr = False
                if len(self._row) == _MAX_ROW:
                    self._emit()
                self._row.append(" " if char == "\t" else char)
        if final and self._row:
            self._emit()


async def _pump(reader: asyncio.StreamReader, source: OutputSource, write: OutputWriter) -> None:
    rows = _OutputRows(source, write)
    while block := await reader.read(_BLOCK_SIZE):
        rows.feed(block)
        await asyncio.sleep(0)
    rows.feed(b"", final=True)


class _WindowsJob:
    """An unnamed Windows job that owns only this invocation's process tree."""

    def __init__(self) -> None:
        import win32job

        self._api = win32job
        self._handle = win32job.CreateJobObject(None, "")
        try:
            info = win32job.QueryInformationJobObject(self._handle, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self._handle, win32job.JobObjectExtendedLimitInformation, info)
        except BaseException:
            self._handle.Close()
            raise

    def add(self, pid: int) -> None:
        import win32api
        import win32con

        access = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
        process = win32api.OpenProcess(access, False, pid)
        try:
            self._api.AssignProcessToJobObject(self._handle, process)
        finally:
            process.Close()

    def terminate(self) -> bool:
        info = self._api.QueryInformationJobObject(self._handle, self._api.JobObjectBasicAccountingInformation)
        if not info["ActiveProcesses"]:
            return False
        # STATUS_CONTROL_C_EXIT, represented as the signed long pywin32 accepts.
        self._api.TerminateJobObject(self._handle, 0xC000013A - (1 << 32))
        return True

    def close(self) -> None:
        self._handle.Close()


async def _prepare_windows(process: asyncio.subprocess.Process, job: _WindowsJob, cancel: asyncio.Event) -> bool:
    import pywintypes

    assert process.stdin is not None and process.stdout is not None
    try:
        raw_pid = await asyncio.wait_for(process.stdout.readline(), timeout=10)
        try:
            pid = int(raw_pid)
        except ValueError as error:
            raise OSError("CLI 子解释器未完成启动握手。") from error
        # The venv launcher can already belong to a different job hierarchy.
        # Assign the waiting interpreter, which will start all CLI descendants.
        job.add(pid)
        if cancel.is_set():
            return False
        process.stdin.write(b"1")
        return True
    except (pywintypes.error, TimeoutError) as error:
        raise OSError(f"无法准备 Windows CLI 进程：{error}") from error
    finally:
        process.stdin.close()


async def _spawn(argv: list[str], *, windows: bool) -> asyncio.subprocess.Process:
    command = ("-c", _WINDOWS_BOOTSTRAP) if windows else ("-m", "rescene.cli")
    env = os.environ | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    return await asyncio.create_subprocess_exec(
        sys.executable,
        *command,
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE if windows else asyncio.subprocess.DEVNULL,
        start_new_session=not windows,
        env=env,
    )


async def _cancel_tree(process: asyncio.subprocess.Process, job: _WindowsJob | None) -> bool:
    if job is not None:
        return job.terminate()
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    await asyncio.sleep(_TERM_GRACE)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    return True


def _abort(process: asyncio.subprocess.Process, *, windows: bool) -> None:
    if process.stdin is not None:
        process.stdin.close()
    with suppress(ProcessLookupError):
        if windows:
            if process.returncode is None:
                process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)


async def run_cli(argv: list[str], write: OutputWriter, cancel: asyncio.Event) -> CliResult:
    """Run the existing CLI with an isolated process tree and stream its display rows."""
    if cancel.is_set():
        return CliResult(None, True)
    windows = sys.platform == "win32"
    spawning = asyncio.create_task(_spawn(argv, windows=windows))
    try:
        process = await asyncio.shield(spawning)
    except asyncio.CancelledError:
        # Keep ownership even when the caller stops waiting during process creation.
        with suppress(OSError):
            process = await spawning
            _abort(process, windows=windows)
            await process.communicate()
        raise

    job: _WindowsJob | None = None
    readers: tuple[asyncio.Task[None], ...] = ()
    cancel_wait: asyncio.Task[bool] | None = None
    completion: asyncio.Future[list[int | None]] | None = None
    complete = False
    try:
        started = True
        if windows:
            import pywintypes

            try:
                job = _WindowsJob()
            except pywintypes.error as error:
                raise OSError(f"无法创建 Windows CLI 作业：{error}") from error
            started = await _prepare_windows(process, job, cancel)
        assert process.stdout is not None and process.stderr is not None
        readers = (
            asyncio.create_task(_pump(process.stdout, "stdout", write)),
            asyncio.create_task(_pump(process.stderr, "stderr", write)),
        )
        exiting = asyncio.create_task(process.wait())
        completion = asyncio.gather(exiting, *readers)
        cancel_wait = asyncio.create_task(cancel.wait())
        await asyncio.wait((completion, cancel_wait), return_when=asyncio.FIRST_COMPLETED)
        cancelled = not started
        if started and not completion.done():
            cancelled = await _cancel_tree(process, job)
        await asyncio.shield(completion)
        complete = True
        return CliResult(exiting.result(), cancelled)
    finally:
        if cancel_wait is not None:
            cancel_wait.cancel()
        if job is not None:
            job.close()
        if not complete:
            _abort(process, windows=windows)
            if readers:
                await asyncio.gather(*readers, return_exceptions=True)
            await process.communicate()
            if completion is not None:
                await asyncio.gather(completion, return_exceptions=True)
        if cancel_wait is not None:
            await asyncio.gather(cancel_wait, return_exceptions=True)
