import asyncio
import html
import re
import time

from rich.cells import cell_len
from textual import events
from textual.widgets import Static

from rescene import __version__
from rescene.tui.app import COMMANDS, CommandMenu, Composer, ReSceneTui
from rescene.tui.logo import LOGO_WIDTH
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
        self.release = asyncio.Event()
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
        await self.release.wait()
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


class NonZeroRunner:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, argv, write, cancel):
        self.calls += 1
        write("stderr", "failed")
        return CliResult(returncode=3, cancelled=False)


def transcript_text(app: ReSceneTui) -> str:
    log = app.query_one("#transcript")
    return "\n".join(strip.text for strip in log.lines)


def static_text(widget: Static) -> str:
    return widget.render().plain


def menu_ids(app: ReSceneTui) -> list[str]:
    menu = app.query_one("#command-menu", CommandMenu)
    return [str(option.id) for option in menu.options]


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
        assert "输入 / 筛选命令，Tab 补全，Enter 提交。" in transcript_text(app)
        assert app.query_one("#hints", Static).content == "Tab 补全 · ↑↓ 历史 · Esc 取消"

        await pilot.press("tab")
        await pilot.pause()
        assert menu.display
        assert menu.option_count == len(COMMANDS)
        assert menu_ids(app)[0] == "preprocess"
        assert 0 < menu.size.height <= 3
        assert menu.max_scroll_y > 0
        assert composer.has_focus
        assert composer.outer_size.height == 3
        assert composer.outer_size.width == 54
        assert composer.content_size.width == 52
        assert app.query_one("#status", Static).size.height == 1
        assert app.query_one("#transcript").size.height > 0
        assert app.query_one("#hints", Static).size.height == 1

        await pilot.press("down")
        assert menu.highlighted == 1
        await pilot.press("enter")
        await pilot.pause()
        assert composer.value == "run "
        assert runner.calls == []
        assert not menu.display
        assert composer.has_focus

        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls == [["run"]]
        assert app._status_text == "上次退出码 0"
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
        assert app._history == ["preprocess --input a", "report --run-id b"]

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
        assert app._status_text == "运行中 00:00"
        assert app._elapsed_timer is not None

        app._run_started = time.monotonic() - 3.2
        app._refresh_elapsed()
        assert app._status_text == "运行中 00:03"

        app._run_started = time.monotonic() - 65
        app._refresh_elapsed()
        assert app._status_text == "运行中 01:05"

        composer.value = "benchmark --input later"
        composer.cursor_position = len(composer.value)
        await pilot.press("enter")
        await pilot.pause()
        assert len(runner.calls) == 1
        assert composer.value == "benchmark --input later"
        assert app._status_text.startswith("运行中 ")
        assert "取消后再提交" in transcript_text(app)

        await pilot.press("tab")
        await pilot.pause()
        assert not app.query_one(CommandMenu).display

        await pilot.press("ctrl+q")
        await pilot.pause()
        assert app.is_running
        assert app._status_text.startswith("运行中 ")
        assert "请先按 Esc" in transcript_text(app)

        await pilot.press("escape")
        assert app._status_text == "正在取消"
        assert app._cancel_requested
        assert app._elapsed_timer is None
        await asyncio.wait_for(runner.finished.wait(), timeout=1)
        assert app._status_text == "正在取消"
        runner.release.set()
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
        assert app._status_text == "上次退出码 0"
        assert app._elapsed_timer is None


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
        assert app._status_text == "上次退出码 0"


async def case_nonzero_exit_status() -> None:
    runner = NonZeroRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        await submit(pilot, app, "evaluate --run-id failed")
        assert runner.calls == 1
        assert app._status_text == "上次退出码 3"
        assert "退出码 3" in transcript_text(app)
        assert "stderr │ failed" in transcript_text(app)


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
        assert app.query_one("#welcome", Static).display
        assert runner.calls == []

        await pilot.press("ctrl+q")
        await pilot.pause()
        assert not app.is_running


async def case_echoed_command_is_sanitized() -> None:
    app = ReSceneTui(InstantRunner())
    async with app.run_test(size=(54, 16)) as pilot:
        await submit(pilot, app, "run \x1b[31mred")
        text = transcript_text(app)
        echoed = next(line for line in text.splitlines() if line.startswith("> "))
        assert echoed == "> run  [31mred"
        assert "\x1b" not in echoed
        assert "31mred" in text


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
        assert app._status_text == "上次退出码 0"


async def case_tab_accept_escape_help_and_quit() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        menu = app.query_one("#command-menu", CommandMenu)
        welcome = app.query_one("#welcome", Static)
        assert welcome.display

        await pilot.press("tab")
        await pilot.pause()
        await pilot.press("down")
        assert menu.highlighted == 1
        await pilot.press("tab")
        await pilot.pause()
        assert composer.value == "run "
        assert not menu.display
        assert runner.calls == []

        await pilot.press("tab")
        await pilot.pause()
        assert menu.display
        assert menu_ids(app) == ["run", "run-job"]
        await pilot.press("escape")
        await pilot.pause()
        assert not menu.display
        assert composer.value == "run "
        assert runner.calls == []

        composer.value = "/help"
        composer.cursor_position = 5
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert runner.calls == []
        text = transcript_text(app)
        assert "ReScene 命令" in text
        assert "/quit" in text
        assert "筛选" in text
        assert "填入" in text
        assert "提交" in text
        assert app._status_text == "已显示帮助"
        assert not welcome.display
        assert app.query_one("#brand-bar").display

        await pilot.press("up")
        assert composer.value == "/help"
        assert not menu.display

        composer.value = "/quit"
        composer.cursor_position = 5
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert not app.is_running


async def case_intro_and_responsive_layout() -> None:
    app = ReSceneTui(InstantRunner())
    async with app.run_test(size=(110, 30)) as pilot:
        welcome = app.query_one("#welcome", Static)
        brand_bar = app.query_one("#brand-bar")
        header_cwd = app.query_one("#header-cwd", Static)
        status_cwd = app.query_one("#status-cwd", Static)
        hints = app.query_one("#hints", Static)
        composer = app.query_one("#composer", Composer)
        assert not app._compact
        assert welcome.display
        assert not brand_bar.display
        lines = static_text(welcome).splitlines()
        assert len(lines) == 6
        assert {cell_len(line) for line in lines[:4]} == {LOGO_WIDTH}
        assert lines[4] == f"v{__version__}"
        assert lines[5] == "输入 / 搜索命令 · Tab 补全"
        assert welcome.content.spans[-1].style == "#94A3B8"
        assert len({str(span.style) for span in welcome.content.spans[:-2]}) > 8
        assert status_cwd.display
        assert static_text(status_cwd)
        assert not header_cwd.display
        assert composer.outer_size.height == 3
        assert cell_len(static_text(hints)) <= 108

        await pilot.resize_terminal(71, 24)
        await pilot.pause()
        assert app._compact
        assert not welcome.display
        assert brand_bar.display
        assert header_cwd.display
        assert static_text(header_cwd)
        assert not status_cwd.display
        assert static_text(status_cwd) == ""
        assert composer.outer_size.width == 71
        assert cell_len(static_text(hints)) <= 69

        await pilot.resize_terminal(72, 24)
        await pilot.pause()
        assert not app._compact
        assert welcome.display
        assert not brand_bar.display
        assert not header_cwd.display
        assert status_cwd.display
        assert cell_len(static_text(hints)) <= 70

        await pilot.resize_terminal(110, 21)
        await pilot.pause()
        assert app._compact
        assert not welcome.display
        assert brand_bar.display

        await pilot.resize_terminal(54, 16)
        await pilot.pause()
        assert app._compact
        assert composer.outer_size.width == 54
        assert composer.outer_size.height == 3
        assert app.query_one("#transcript").size.height > 0

        await pilot.resize_terminal(110, 30)
        await pilot.pause()
        assert welcome.display
        assert not brand_bar.display

        composer.value = "/help"
        composer.cursor_position = 5
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert not welcome.display
        assert brand_bar.display

        await pilot.resize_terminal(70, 24)
        await pilot.pause()
        assert app._compact
        assert brand_bar.display


async def case_welcome_lines_are_centered() -> None:
    app = ReSceneTui(InstantRunner())
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.pause()
        welcome = app.query_one("#welcome", Static)
        assert welcome.display
        svg = app.export_screenshot()

        def line_text(line: int) -> tuple[float, float, str]:
            match = re.search(
                rf'<text[^>]*x="([0-9.]+)"[^>]*textLength="([0-9.]+)"'
                rf'[^>]*clip-path="[^"]*-line-{line}\)"[^>]*>(.*?)</text>',
                svg,
                re.S,
            )
            assert match is not None
            return (
                float(match.group(1)),
                float(match.group(2)),
                html.unescape(match.group(3)).replace("\xa0", " "),
            )

        _, mark_length, mark = line_text(4)
        cell_width = mark_length / cell_len(mark)

        expected = [(0, LOGO_WIDTH), (4, cell_len(f"v{__version__}")), (5, cell_len("输入 / 搜索命令 · Tab 补全"))]
        for line, width in expected:
            x, _, _ = line_text(line)
            start = round(x / cell_width)
            assert start == welcome.styles.padding.left + (welcome.content_size.width - width) // 2
            assert abs((start + width / 2) - app.size.width / 2) <= 0.5


async def case_live_menu_filters_and_direct_commands() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        menu = app.query_one("#command-menu", CommandMenu)

        composer.value = "/"
        composer.cursor_position = 1
        await pilot.pause()
        assert menu.display
        assert menu_ids(app) == [name for name, _ in COMMANDS]

        composer.value = "/he"
        composer.cursor_position = 3
        await pilot.pause()
        assert menu.display
        assert menu_ids(app) == ["/help"]

        composer.value = "/报告"
        composer.cursor_position = len(composer.value)
        await pilot.pause()
        assert menu.display
        assert menu_ids(app) == ["report"]

        composer.value = "/zzz"
        composer.cursor_position = 4
        await pilot.pause()
        assert not menu.display
        assert composer.value == "/zzz"
        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls == [["zzz"]]
        assert app._status_text == "上次退出码 0"

        composer.value = "/run --help"
        composer.cursor_position = len(composer.value)
        await pilot.pause()
        assert not menu.display
        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls[1] == ["run", "--help"]

        composer.value = "report --run-id 山景"
        composer.cursor_position = len(composer.value)
        await pilot.pause()
        assert not menu.display
        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls[2] == ["report", "--run-id", "山景"]


async def case_enter_requires_explicit_selection() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        menu = app.query_one("#command-menu", CommandMenu)

        composer.value = "run"
        composer.cursor_position = 3
        await pilot.pause()
        assert not menu.display
        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls == [["run"]]

        composer.value = "/"
        composer.cursor_position = 1
        await pilot.pause()
        assert menu.display
        await pilot.press("enter")
        await pilot.pause()
        assert runner.calls == [["run"]]
        assert composer.value == "/"
        assert not menu.display

        await pilot.press("tab")
        await pilot.pause()
        assert menu.display
        await pilot.press("down")
        assert menu.highlighted == 1
        await pilot.press("enter")
        await pilot.pause()
        assert composer.value == "run "
        assert runner.calls == [["run"]]

        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert runner.calls == [["run"], ["run"]]
        assert app._status_text == "上次退出码 0"


async def case_mouse_selection_fills_command() -> None:
    runner = InstantRunner()
    app = ReSceneTui(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        composer = app.query_one("#composer", Composer)
        menu = app.query_one("#command-menu", CommandMenu)
        await pilot.press("tab")
        await pilot.pause()
        assert menu.display
        clicked = await pilot.click(menu, offset=(2, 0))
        await pilot.pause()
        assert clicked
        assert composer.value == "preprocess "
        assert not menu.display
        assert runner.calls == []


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


def test_nonzero_exit_status() -> None:
    asyncio.run(case_nonzero_exit_status())


def test_streaming_output_and_exit_status() -> None:
    asyncio.run(case_streaming_output_and_exit_status())


def test_tab_accept_escape_help_and_quit() -> None:
    asyncio.run(case_tab_accept_escape_help_and_quit())


def test_parse_error_keeps_draft_and_idle_quit() -> None:
    asyncio.run(case_parse_error_keeps_draft_and_idle_quit())


def test_echoed_command_is_sanitized() -> None:
    asyncio.run(case_echoed_command_is_sanitized())


def test_intro_and_responsive_layout() -> None:
    asyncio.run(case_intro_and_responsive_layout())


def test_welcome_lines_are_centered() -> None:
    asyncio.run(case_welcome_lines_are_centered())


def test_live_menu_filters_and_direct_commands() -> None:
    asyncio.run(case_live_menu_filters_and_direct_commands())


def test_enter_requires_explicit_selection() -> None:
    asyncio.run(case_enter_requires_explicit_selection())


def test_mouse_selection_fills_command() -> None:
    asyncio.run(case_mouse_selection_fills_command())
