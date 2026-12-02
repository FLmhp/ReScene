"""End-to-end tests for the TUI CLI process runner.

The fake CLI packages written to ``tmp_path`` shadow the installed ``rescene``
package through ``PYTHONPATH`` so the real subprocess machinery (pipes, job
objects, process groups) is exercised with deterministic stream behaviour.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import textwrap
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from rescene.tui.process import CliResult, run_cli

_PROCESS_TIMEOUT = 60


class Sink:
    """Collect display rows exactly as the TUI receives them."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []
        self.ready = asyncio.Event()

    def write(self, source: str, row: str) -> None:
        self.rows.append((source, row))
        if row == "READY":
            self.ready.set()

    def text(self, source: str) -> str:
        return "".join(row for origin, row in self.rows if origin == source)


def _write_fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    root = tmp_path / "fake"
    package = root / "rescene"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "cli.py").write_text(textwrap.dedent(body), encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(root))
    return root


async def _collect(argv: list[str], timeout: float = _PROCESS_TIMEOUT) -> tuple[CliResult, Sink]:
    sink = Sink()
    cancel = asyncio.Event()
    result = await asyncio.wait_for(run_cli(argv, sink.write, cancel), timeout)
    return result, sink


def _make_png(path: Path, seed: int) -> None:
    image = Image.new("RGB", (64, 48))
    draw = ImageDraw.Draw(image)
    for y in range(0, 48, 4):
        for x in range(0, 64, 4):
            value = (x * 7 + y * 13 + seed * 29) % 256
            draw.rectangle((x, y, x + 3, y + 3), fill=(value, 255 - value, (value * 3) % 256))
    image.save(path, format="PNG")


def _two_png_inputs(tmp_path: Path) -> Path:
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    _make_png(inputs / "one.png", 1)
    _make_png(inputs / "two.png", 5)
    return inputs


def test_real_cli_preprocess_two_pngs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = _two_png_inputs(tmp_path)
    root = tmp_path / "root"
    monkeypatch.setenv("RESCENE_ROOT", str(root))
    scene = "two-frame-scene"

    result, sink = asyncio.run(_collect(["preprocess", "--input", str(inputs), "--scene", scene, "--profile", "fast"]))

    assert result.cancelled is False
    assert result.returncode == 0, sink.text("stderr")
    stdout = sink.text("stdout").strip()
    counts = json.loads(stdout.splitlines()[-1])
    assert counts["discovered"] == 2
    assert counts["selected"] >= 2

    output = root / "data" / scene
    assert (output / "input_manifest.json").is_file()
    images = sorted((output / "images").iterdir())
    assert len(images) == counts["selected"]
    assert all(path.suffix == ".jpg" for path in images)


def test_real_cli_rejects_bad_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESCENE_ROOT", str(tmp_path / "root"))

    result, sink = asyncio.run(_collect(["preprocess", "--input", str(tmp_path), "--scene", "s", "--not-a-real-flag"]))

    assert result.cancelled is False
    assert result.returncode == 2
    assert sink.text("stdout") == ""
    stderr = sink.text("stderr")
    assert "not-a-real-flag" in stderr
    assert "usage" in stderr.casefold()


def test_split_utf8_crlf_eof_and_long_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_fake_cli(
        tmp_path,
        monkeypatch,
        """
        import sys
        import time

        out = sys.stdout.buffer
        err = sys.stderr.buffer

        def emit(stream, block):
            stream.write(block)
            stream.flush()
            time.sleep(0.02)

        hello = "héllo".encode()
        emit(out, hello[:2])
        emit(out, hello[2:] + b"\\r\\n")
        emit(out, b"alpha\\r\\nbeta\\r\\n")
        emit(out, b"x" * 10000 + b"\\n")
        emit(out, b"tail")

        wide = "尾".encode()
        emit(err, wide[:1])
        emit(err, wide[1:] + b"\\r\\n")
        emit(err, b"err-tail")
        """,
    )

    result, sink = asyncio.run(_collect(["anything"]))

    assert result == CliResult(returncode=0, cancelled=False)
    assert sink.text("stdout").startswith("héllo")
    rows = [row for source, row in sink.rows if source == "stdout"]
    assert rows[0] == "héllo"
    assert rows[1:3] == ["alpha", "beta"]
    assert rows[-1] == "tail"
    chunks = rows[3:-1]
    assert len(chunks) > 1
    assert all(len(chunk) <= 4096 for chunk in chunks)
    assert "".join(chunks) == "x" * 10000

    stderr_rows = [row for source, row in sink.rows if source == "stderr"]
    assert stderr_rows == ["尾", "err-tail"]
    assert "\ufffd" not in sink.text("stdout") + sink.text("stderr")
    assert all("\r" not in row and "\n" not in row for _, row in sink.rows)


def test_parallel_pipes_preserve_sources_and_strip_control_sequences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_fake_cli(
        tmp_path,
        monkeypatch,
        """
        import sys
        import threading

        def spam(stream, tag):
            for index in range(2000):
                stream.write(f"{tag} \\x1b[31mred\\x1b[0m \\x07line {index}\\n".encode())
                stream.flush()

        writers = [
            threading.Thread(target=spam, args=(sys.stdout.buffer, "out")),
            threading.Thread(target=spam, args=(sys.stderr.buffer, "err")),
        ]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()
        sys.exit(3)
        """,
    )

    result, sink = asyncio.run(_collect(["anything"]))

    assert result == CliResult(returncode=3, cancelled=False)
    stdout = sink.text("stdout")
    stderr = sink.text("stderr")
    assert "out red line 1999" in stdout
    assert "err red line 1999" in stderr
    assert "\x1b" not in stdout + stderr
    assert "\x07" not in stdout + stderr
    assert sum(1 for source, _ in sink.rows if source == "stdout") == 2000
    assert sum(1 for source, _ in sink.rows if source == "stderr") == 2000


def _process_running(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process_query_limited_information = 0x1000
        still_active = 259
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    proc_stat = Path(f"/proc/{pid}/stat")
    try:
        if proc_stat.is_file() and proc_stat.read_text(encoding="utf-8").split()[2] == "Z":
            return False
    except OSError:
        pass
    return True


def _wait_until_dead(pid: int, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _process_running(pid):
            return
        time.sleep(0.1)
    raise AssertionError(f"process {pid} is still running after cancellation")


def test_cancel_terminates_descendant_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_fake_cli(
        tmp_path,
        monkeypatch,
        """
        import subprocess
        import sys
        import time

        grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        sys.stdout.write(str(grandchild.pid) + "\\n")
        sys.stdout.flush()
        sys.stderr.write("READY\\n")
        sys.stderr.flush()
        time.sleep(300)
        """,
    )

    async def scenario() -> tuple[CliResult, int]:
        sink = Sink()
        cancel = asyncio.Event()
        task = asyncio.create_task(run_cli(["anything"], sink.write, cancel))
        try:
            await asyncio.wait_for(sink.ready.wait(), 20)
            pid_text = "".join(row for source, row in sink.rows if source == "stdout").strip()
            pid = int(pid_text)
            cancel.set()
            result = await asyncio.wait_for(task, _PROCESS_TIMEOUT)
            return result, pid
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    result, pid = asyncio.run(scenario())

    assert result.cancelled is True
    _wait_until_dead(pid)


def test_cancel_before_start_returns_without_spawning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = tmp_path / "launched.txt"
    _write_fake_cli(
        tmp_path,
        monkeypatch,
        f"""
        from pathlib import Path

        Path({str(sentinel)!r}).write_text("launched", encoding="utf-8")
        """,
    )

    async def scenario() -> tuple[CliResult, Sink]:
        sink = Sink()
        cancel = asyncio.Event()
        cancel.set()
        result = await run_cli(["anything"], sink.write, cancel)
        return result, sink

    result, sink = asyncio.run(scenario())

    assert result == CliResult(returncode=None, cancelled=True)
    assert sink.rows == []
    assert not sentinel.exists()


@pytest.mark.parametrize(
    ("body", "expected"), [('print("done")', CliResult(0, False)), ("import sys; sys.exit(7)", CliResult(7, False))]
)
def test_natural_completion_reports_actual_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, expected: CliResult
) -> None:
    _write_fake_cli(tmp_path, monkeypatch, body)

    result, sink = asyncio.run(_collect(["anything"]))

    assert result == expected
    if expected.returncode == 0:
        assert [row for _, row in sink.rows] == ["done"]
    else:
        assert sink.rows == []
