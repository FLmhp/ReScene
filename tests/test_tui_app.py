import asyncio

from textual import events
from textual.widgets import Static

from rescene.tui.app import CommandMenu, Composer, ReSceneTui
from rescene.tui.process import CliResult


class InstantRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def __call__(self, argv, write, cancel):
        self.calls.append(list(argv))
        write("stdout", f"ran {' '.join(argv)}")
        write("stderr", "note")
        return CliResult(returncode=0, cancelled=False)


class ManyLinesRunner:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, argv, write, cancel):
        self.calls += 1
        for index in range(120):
            write("stdout", f"line {index:03}")
        return CliResult(returncode=0, cancelled=False)


class StreamingRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def __call__(self, argv, write, cancel):
        self.calls.append(list(argv))
        write("stdout", "one")
        write("stdout", "two")
        write("stdout", "[bold]fragment")
        write("stderr", "problem")
        return CliResult(returncode=0, cancelled=False)


class BlockingRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.started = asyncio.Event()
        self.finished = asyncio.Event()
        self.block_first = True

    async def __call__(self, argv, write, cancel):
        self.calls.append(list(argv))
        if not self.block_first:
            return CliResult(returncode=0, cancelled=False)
        self.block_first = False
        write("stdout", "working")
        self.started.set()
        await cancel.wait()
        self.finished.set()
        return CliResult(returncode=-15, cancelled=True)


class FlakyRunner:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, argv, write, cancel):
        self.calls += 1
        if self.calls == 1:
            raise OSError("spawn failed")
        write("stdout", "recovered")
        return CliResult(returncode=0, cancelled=False)


def transcript_text(app: ReSceneTui) -> str:
    log = app.query_one("#transcript")
    return "\n".join(strip.text for strip in log.lines)


async def wait_idle(app: ReSceneTui, pilot) -> None:
    for _ in range(50):
        if not app._busy:
            await pilot.pause()
            return
        await pilot.pause()
    raise AssertionError("command did not finish")


async def submit(pilot, app: ReSceneTui, text: str) -> None:
    composer = app.query_one("#composer", Composer)
    composer.value = text
    composer.cursor_position = len(text)
    await pilot.press("enter")
    await wait_idle(app, pilot)


async def case_completion_stays_in_composer() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(54, 16)) as pilot:
        composer = app.query_one("#composer", Composer)
        menu = app.query_one("#command-menu", CommandMenu)
        assert composer.has_focus
        assert not menu.display
        assert "输入 / 查看 ReScene 命令。" in transcript_text(app)

        await pilot.press("tab")
        await pilot.pause()
        assert menu.display
        assert 0 < menu.size.height <= 3
        assert menu.max_scroll_y > 0
        assert composer.has_focus
        assert composer.size.height == 1
        assert app.query_one("#status", Static).size.height == 1
        assert app.query_one("#transcript").size.height > 0
        assert app.query_one("#hints", Static).content == "Tab 补全 · ↑↓ 历史 · Esc 取消"

        await pilot.press("down")
        assert menu.highlighted == 1
        await pilot.press("enter")
        await pilot.pause()
        assert composer.value == "run"
        assert runner.calls == []
        assert not menu.display
        assert composer.has_focus

        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls == [["run"]]
        assert "退出码 0" in transcript_text(app)


async def case_bad_paste_keeps_draft() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        composer.value = "draft"
        composer.cursor_position = 5
        composer.post_message(events.Paste("ok\nsecond line"))
        await pilot.pause()
        assert composer.value == "draft"
        assert "粘贴已拒绝" in app._status_text

        composer.post_message(events.Paste("ok"))
        await pilot.pause()
        assert composer.value == "draftok"
        assert runner.calls == []


async def case_history_restores_draft() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        await submit(pilot, app, "preprocess --input a")
        await submit(pilot, app, "report --run-id b")

        composer.value = "unfinished draft"
        composer.cursor_position = len("unfinished draft")
        await pilot.press("up")
        assert composer.value == "report --run-id b"
        await pilot.press("up")
        assert composer.value == "preprocess --input a"
        await pilot.press("down")
        assert composer.value == "report --run-id b"
        await pilot.press("down")
        assert composer.value == "unfinished draft"


async def case_scroll_follow_and_ctrl_end() -> None:
    runner = ManyLinesRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        await submit(pilot, app, "report --run-id scroll")
        log = app.query_one("#transcript")
        assert log.max_scroll_y > 0
        assert log.is_vertical_scroll_end
        assert log.auto_scroll
        composer = app.query_one("#composer", Composer)
        composer.value = "scroll draft"

        await pilot.press("pageup")
        await pilot.pause()
        assert not log.auto_scroll
        assert log.scroll_y < log.max_scroll_y
        assert composer.value == "scroll draft"

        await pilot.press("ctrl+end")
        await pilot.pause()
        assert log.auto_scroll
        assert log.is_vertical_scroll_end
        assert composer.value == "scroll draft"

        await submit(pilot, app, "report --run-id again")
        assert log.auto_scroll
        assert log.is_vertical_scroll_end


async def case_busy_guard_cancel_and_recover() -> None:
    runner = BlockingRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        composer.value = "run --profile fast --input in --run-id r"
        composer.cursor_position = len(composer.value)
        await pilot.press("enter")
        await asyncio.wait_for(runner.started.wait(), timeout=1)
        await pilot.pause()
        assert app._busy
        assert "运行中" in app._status_text

        composer.value = "benchmark --input later"
        composer.cursor_position = len(composer.value)
        await pilot.press("enter")
        await pilot.pause()
        assert len(runner.calls) == 1
        assert composer.value == "benchmark --input later"
        assert "Esc" in app._status_text

        await pilot.press("ctrl+q")
        await pilot.pause()
        assert app.is_running
        assert "Esc" in app._status_text

        await pilot.press("escape")
        assert "取消" in app._status_text
        await asyncio.wait_for(runner.finished.wait(), timeout=1)
        for _ in range(20):
            if not app._busy:
                break
            await pilot.pause()
        assert not app._busy
        assert app._status_text == "已取消"
        assert "已取消" in transcript_text(app)
        assert "-15" in transcript_text(app)
        assert composer.has_focus

        await submit(pilot, app, "report --run-id after")
        assert len(runner.calls) == 2
        assert runner.calls[1] == ["report", "--run-id", "after"]
        assert app._status_text == "就绪"


async def case_startup_failure_recovers() -> None:
    runner = FlakyRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        await submit(pilot, app, "report --run-id broken")
        assert app._status_text == "启动失败"
        assert "启动失败" in transcript_text(app)
        assert "spawn failed" in transcript_text(app)

        await submit(pilot, app, "report --run-id fixed")
        assert runner.calls == 2
        assert "recovered" in transcript_text(app)
        assert app._status_text == "就绪"


async def case_parse_error_keeps_draft_and_idle_quit() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        composer.value = 'run --input "unclosed'
        composer.cursor_position = len(composer.value)
        await pilot.press("enter")
        await pilot.pause()
        assert composer.value == 'run --input "unclosed'
        assert "无法提交" in app._status_text
        assert runner.calls == []

        await pilot.press("ctrl+q")
        await pilot.pause()
        assert not app.is_running


async def case_streaming_output_and_exit_status() -> None:
    runner = StreamingRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        await submit(pilot, app, "run --profile fast --input in --run-id stream")
        text = transcript_text(app)
        lines = text.splitlines()
        assert "one" in lines
        assert "two" in lines
        assert "stderr │ problem" in lines
        assert "[bold]fragment" in lines
        assert lines.index("two") < lines.index("[bold]fragment")
        assert "退出码 0" in text


async def case_tab_accept_escape_help_and_quit() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        menu = app.query_one("#command-menu", CommandMenu)
        await pilot.press("tab")
        await pilot.pause()
        await pilot.press("down")
        assert menu.highlighted == 1
        await pilot.press("tab")
        await pilot.pause()
        assert composer.value == "run"
        assert not menu.display
        assert runner.calls == []

        await pilot.press("tab")
        await pilot.pause()
        assert menu.display
        await pilot.press("escape")
        await pilot.pause()
        assert not menu.display
        assert composer.value == "run"
        assert runner.calls == []

        composer.value = "/help"
        composer.cursor_position = 5
        await pilot.press("enter")
        await pilot.pause()
        assert runner.calls == []
        text = transcript_text(app)
        assert "ReScene 命令" in text
        assert "/quit" in text
        assert app._status_text == "已显示帮助"

        await pilot.press("up")
        assert composer.value == "/help"

        composer.value = "/quit"
        composer.cursor_position = 5
        await pilot.press("enter")
        await pilot.pause()
        assert not app.is_running


def test_completion_stays_in_composer() -> None:
    asyncio.run(case_completion_stays_in_composer())


def test_bad_paste_keeps_draft() -> None:
    asyncio.run(case_bad_paste_keeps_draft())


def test_history_restores_draft() -> None:
    asyncio.run(case_history_restores_draft())


def test_scroll_follow_and_ctrl_end() -> None:
    asyncio.run(case_scroll_follow_and_ctrl_end())


def test_busy_guard_cancel_and_recover() -> None:
    asyncio.run(case_busy_guard_cancel_and_recover())


def test_startup_failure_recovers() -> None:
    asyncio.run(case_startup_failure_recovers())


def test_streaming_output_and_exit_status() -> None:
    asyncio.run(case_streaming_output_and_exit_status())


def test_tab_accept_escape_help_and_quit() -> None:
    asyncio.run(case_tab_accept_escape_help_and_quit())


def test_parse_error_keeps_draft_and_idle_quit() -> None:
    asyncio.run(case_parse_error_keeps_draft_and_idle_quit())
