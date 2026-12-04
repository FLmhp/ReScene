"""Interactive terminal front end for ReScene."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal
from textual.message import Message
from textual.timer import Timer
from textual.widgets import Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from rescene import __version__
from rescene.tui.logo import logo_lines
from rescene.tui.process import (
    CliResult,
    CliRunner,
    OutputSource,
    check_single_line,
    parse_argv,
    sanitize_display_text,
)

COMMANDS: tuple[tuple[str, str], ...] = (
    ("preprocess", "提取帧并生成场景清单"),
    ("run", "执行完整重建流水线"),
    ("create-reuse-bundle", "从既有运行创建复用包"),
    ("run-job", "运行作业规格"),
    ("benchmark", "运行批量基准测试"),
    ("report", "生成运行报告"),
    ("evaluate", "评估重建结果"),
    ("/help", "查看命令和按键说明"),
    ("/quit", "退出 TUI"),
)

_HINTS_WIDE = "输入 / 搜索 · Tab 补全 · ↑↓ 历史 · PgUp/PgDn · Ctrl+End · Esc 取消 · Ctrl+Q 退出"
_HINTS_WIDE_SHORT = "输入 / 搜索 · Tab 补全 · ↑↓ 历史 · PgUp/PgDn · Ctrl+End · Esc · Ctrl+Q"
_HINTS_NARROW = "Tab 补全 · ↑↓ 历史 · Esc 取消"
_WIDE_MIN_WIDTH = 72
_WIDE_MIN_HEIGHT = 22


class TranscriptLog(RichLog):
    """Output log that stops following as soon as the user scrolls it."""

    def _on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        if self.max_scroll_y > 0:
            self.auto_scroll = False

    def _on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        if self.max_scroll_y > 0:
            self.auto_scroll = False


class CommandMenu(OptionList):
    """Completion list that never takes focus from the composer."""

    can_focus = False


class Composer(Input):
    """Single-line composer that rejects multiline paste before Input truncates it."""

    class PasteRejected(Message):
        """A paste that cannot be executed as one line."""

        def __init__(self, reason: str) -> None:
            self.reason = reason
            super().__init__()

    def _on_paste(self, event: events.Paste) -> None:
        try:
            check_single_line(event.text)
        except ValueError as error:
            event.stop()
            event.prevent_default()
            self.post_message(self.PasteRejected(str(error)))


class ReSceneTui(App[None]):
    """Single-column ReScene command console."""

    TITLE = "ReScene"
    AUTO_FOCUS = "#composer"
    CSS = """
    Screen {
        background: #0B1120;
        color: #F1F5F9;
    }
    #brand-bar {
        height: 1;
        background: #0B1120;
        padding: 0 1;
    }
    #brand {
        width: auto;
        color: #93B4FF;
        text-style: bold;
    }
    #header-cwd {
        width: 1fr;
        color: #94A3B8;
        text-align: right;
        overflow: hidden;
    }
    #welcome {
        height: auto;
        background: #0B1120;
        padding: 0 1;
        content-align: center middle;
        text-align: center;
    }
    #transcript {
        height: 1fr;
        min-height: 1;
        background: #0B1120;
        padding: 0 1;
    }
    #status-bar {
        height: 1;
        background: #0B1120;
        padding: 0 1;
    }
    #status {
        width: 1fr;
        height: 1;
        color: #94A3B8;
    }
    #status-cwd {
        width: auto;
        height: 1;
        color: #64748B;
        text-align: right;
    }
    #command-menu {
        display: none;
        height: auto;
        max-height: 3;
        background: #111827;
    }
    #command-menu.visible {
        display: block;
    }
    #command-menu > .option-list--option-highlighted {
        color: #0B1120;
        background: #93B4FF;
        text-style: bold;
    }
    #composer {
        height: 3;
        border: round #1E293B;
        background: #111827;
        color: #F1F5F9;
        padding: 0 1;
    }
    #composer:focus {
        border: round #93B4FF;
    }
    Screen.compact #composer {
        border: none;
        border-top: solid #1E293B;
        border-bottom: solid #1E293B;
    }
    Screen.compact #composer:focus {
        border-top: solid #93B4FF;
        border-bottom: solid #93B4FF;
    }
    #hints {
        height: 1;
        color: #64748B;
        padding: 0 1;
    }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("tab", "complete", "补全", priority=True),
        Binding("up", "history_previous", "上一条", priority=True, show=False),
        Binding("down", "history_next", "下一条", priority=True, show=False),
        Binding("enter", "composer_enter", "提交", priority=True, show=False),
        Binding("escape", "escape", "关闭/取消", priority=True, show=False),
        Binding("pageup", "page_up", "上翻", priority=True, show=False),
        Binding("pagedown", "page_down", "下翻", priority=True, show=False),
        Binding("ctrl+end", "follow_output", "回到最新", priority=True, show=False),
        Binding("ctrl+q", "quit_app", "退出", priority=True),
    ]

    def __init__(self, runner: CliRunner) -> None:
        super().__init__()
        self._runner = runner
        self._busy = False
        self._cancel: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._history: list[str] = []
        self._history_index: int | None = None
        self._history_draft = ""
        self._menu_open = False
        self._menu_explicit = False
        self._suppress_menu_value: str | None = None
        self._width = 80
        self._height = 24
        self._compact = False
        self._brand_collapsed = False
        self._status_text = "就绪"
        self._run_started: float | None = None
        self._cancel_requested = False
        self._elapsed_timer: Timer | None = None

    @property
    def _composer(self) -> Composer:
        return self.query_one("#composer", Composer)

    @property
    def _transcript(self) -> TranscriptLog:
        return self.query_one("#transcript", TranscriptLog)

    def compose(self) -> ComposeResult:
        with Horizontal(id="brand-bar"):
            yield Static("ReScene", id="brand", markup=False)
            yield Static("", id="header-cwd", markup=False)
        yield Static(self._welcome_text(), id="welcome", markup=False)
        yield TranscriptLog(id="transcript", max_lines=2_000, min_width=10, wrap=True, markup=False)
        with Horizontal(id="status-bar"):
            yield Static("就绪", id="status", markup=False)
            yield Static("", id="status-cwd", markup=False)
        yield CommandMenu(id="command-menu", markup=False, compact=True)
        yield Composer(id="composer", placeholder="输入 / 搜索命令…")
        yield Static("", id="hints", markup=False)

    @staticmethod
    def _welcome_text() -> Text:
        text = Text(no_wrap=True)
        for line in logo_lines():
            text.append_text(line)
            text.append("\n")
        text.append(f"v{__version__}", "#94A3B8")
        text.append("\n")
        text.append("输入 / 搜索命令 · Tab 补全", "#94A3B8")
        return text

    def on_mount(self) -> None:
        self._width = self.size.width
        self._height = self.size.height
        self._refresh_chrome()
        self._append_system("输入 / 筛选命令，Tab 补全，Enter 提交。")
        self._append_system("示例：run --help")
        self._set_status("就绪")
        self._composer.focus()

    def on_resize(self, event: events.Resize) -> None:
        if not self.is_mounted:
            return
        self._width = event.size.width
        self._height = event.size.height
        self._refresh_chrome()

    def _refresh_chrome(self) -> None:
        compact = self._width < _WIDE_MIN_WIDTH or self._height < _WIDE_MIN_HEIGHT
        intro = not compact and not self._brand_collapsed
        self._compact = compact
        self.screen.set_class(compact, "compact")
        self.query_one("#welcome", Static).display = intro
        self.query_one("#brand-bar", Horizontal).display = not intro
        self.query_one("#header-cwd", Static).display = compact
        self.query_one("#status-cwd", Static).display = not compact

        cwd = sanitize_display_text(str(Path.cwd()))
        if compact:
            name = cwd if self._width >= _WIDE_MIN_WIDTH else Path(cwd).name
            budget = max(8, self._width - len("ReScene") - 4)
            header = self._truncate(name, budget)
            self.query_one("#header-cwd", Static).update(header)
            self.query_one("#status-cwd", Static).update("")
        else:
            budget = max(12, self._width - 36)
            self.query_one("#header-cwd", Static).update("")
            self.query_one("#status-cwd", Static).update(self._truncate(cwd, budget))
        self.query_one("#hints", Static).update(self._hints_for_width())

    def _hints_for_width(self) -> str:
        if self._width < _WIDE_MIN_WIDTH:
            return _HINTS_NARROW
        if self._width < 82:
            return _HINTS_WIDE_SHORT
        return _HINTS_WIDE

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        return f"…{text[-(limit - 1) :]}"

    def _append_system(self, text: str) -> None:
        self._transcript.write(Text(sanitize_display_text(text), style="#94A3B8"))

    def _set_status(self, text: str) -> None:
        text = sanitize_display_text(text)
        self._status_text = text
        self.query_one("#status", Static).update(text)

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        total = max(0, int(seconds))
        return f"{total // 60:02d}:{total % 60:02d}"

    def _running_status(self) -> str:
        return f"运行中 {self._format_elapsed(0)}"

    def _refresh_elapsed(self) -> None:
        if not self._busy or self._cancel_requested or self._run_started is None:
            return
        self._set_status(f"运行中 {self._format_elapsed(time.monotonic() - self._run_started)}")

    def _stop_elapsed(self) -> None:
        if self._elapsed_timer is not None:
            self._elapsed_timer.stop()
            self._elapsed_timer = None
        self._run_started = None

    def _focus_composer(self) -> None:
        self._composer.focus()

    # -- completion menu -------------------------------------------------

    @staticmethod
    def _has_arguments(text: str) -> bool:
        parts = text.strip().split(maxsplit=1)
        return len(parts) > 1

    @staticmethod
    def _filtered_options(token: str) -> list[Option]:
        query = token.removeprefix("/").casefold()
        return [
            Option(f"{name}  {description}", id=name)
            for name, description in COMMANDS
            if not query or query in name.casefold() or query in description.casefold()
        ]

    def _open_menu(self, *, explicit: bool) -> bool:
        if self._busy:
            return False
        stripped = self._composer.value.strip()
        if self._has_arguments(stripped):
            return False
        token = stripped.split(maxsplit=1)[0] if stripped else ""
        options = self._filtered_options(token)
        if not options:
            self._close_menu()
            return False
        menu = self.query_one(CommandMenu)
        menu.clear_options()
        menu.add_options(options)
        menu.highlighted = 0
        menu.add_class("visible")
        self._menu_open = True
        self._menu_explicit = explicit
        self._focus_composer()
        return True

    def _refresh_menu(self, token: str) -> None:
        options = self._filtered_options(token)
        if not options:
            self._close_menu()
            return
        menu = self.query_one(CommandMenu)
        menu.clear_options()
        menu.add_options(options)
        menu.highlighted = 0

    def _close_menu(self) -> None:
        menu = self.query_one(CommandMenu)
        menu.remove_class("visible")
        menu.clear_options()
        self._menu_open = False
        self._menu_explicit = False
        self._focus_composer()

    def _apply_option(self, option: Option) -> None:
        command = str(option.id or "")
        if not command:
            return
        self._close_menu()
        self._set_composer(f"{command} ")
        self._focus_composer()

    def _accept_highlighted(self) -> bool:
        option = self.query_one(CommandMenu).highlighted_option
        if option is None:
            return False
        self._apply_option(option)
        return True

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._apply_option(event.option)

    def on_composer_paste_rejected(self, message: Composer.PasteRejected) -> None:
        self._set_status(f"粘贴已拒绝：{message.reason}")

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._suppress_menu_value is not None:
            expected = self._suppress_menu_value
            self._suppress_menu_value = None
            if event.value == expected:
                return
        if self._busy:
            if self._menu_open:
                self._close_menu()
            return
        stripped = event.value.strip()
        if not stripped or self._has_arguments(stripped):
            if self._menu_open:
                self._close_menu()
            return
        token = stripped.split(maxsplit=1)[0]
        if self._menu_open:
            self._menu_explicit = False
            self._refresh_menu(token)
        elif stripped.startswith("/"):
            self._open_menu(explicit=False)

    # -- key actions -----------------------------------------------------

    def action_complete(self) -> None:
        if self._busy:
            return
        if self._menu_open:
            self._accept_highlighted()
        else:
            self._open_menu(explicit=True)

    def action_history_previous(self) -> None:
        if self._menu_open:
            self.query_one(CommandMenu).action_cursor_up()
            self._menu_explicit = True
            return
        if not self._history:
            return
        if self._history_index is None:
            self._history_draft = self._composer.value
            self._history_index = len(self._history) - 1
        else:
            self._history_index = max(0, self._history_index - 1)
        self._set_composer(self._history[self._history_index])

    def action_history_next(self) -> None:
        if self._menu_open:
            self.query_one(CommandMenu).action_cursor_down()
            self._menu_explicit = True
            return
        if self._history_index is None:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self._set_composer(self._history[self._history_index])
        else:
            self._history_index = None
            self._set_composer(self._history_draft)

    def _set_composer(self, text: str) -> None:
        composer = self._composer
        if composer.value != text:
            self._suppress_menu_value = text
            composer.value = text
        composer.cursor_position = len(text)
        composer.focus()

    def action_composer_enter(self) -> None:
        if self._menu_open and not self._has_arguments(self._composer.value):
            if self._menu_explicit and self._accept_highlighted():
                return
            self._close_menu()
        self._submit_composer()

    def action_escape(self) -> None:
        if self._menu_open:
            self._close_menu()
            return
        if self._busy and self._cancel is not None and not self._cancel_requested:
            self._cancel_requested = True
            self._stop_elapsed()
            self._set_status("正在取消")
            self._cancel.set()

    def action_page_up(self) -> None:
        self._transcript.auto_scroll = False
        self._transcript.scroll_page_up(animate=False)

    def action_page_down(self) -> None:
        self._transcript.auto_scroll = False
        self._transcript.scroll_page_down(animate=False)

    def action_follow_output(self) -> None:
        self._transcript.auto_scroll = True
        self._transcript.scroll_end(animate=False)

    def action_quit_app(self) -> None:
        if self._busy:
            self._append_system("命令运行中：请先按 Esc 取消，再退出。")
            return
        self.exit()

    # -- execution -------------------------------------------------------

    def _submit_composer(self) -> None:
        raw = self._composer.value.strip()
        if not raw:
            return
        if self._busy:
            self._append_system("命令运行中：按 Esc 取消后再提交。")
            return
        if self._menu_open:
            self._close_menu()
        if raw == "/quit":
            self.exit()
            return
        if raw == "/help":
            self._record_history(raw)
            self._reset_composer()
            self._show_help()
            return
        if raw.startswith("/") and not raw[1:].strip():
            return
        try:
            argv = parse_argv(raw)
        except ValueError as error:
            self._set_status(f"无法提交：{error}")
            self._append_system(f"无法提交：{error}")
            return
        if not argv:
            return
        self._record_history(raw)
        self._reset_composer()
        self._collapse_brand()
        self._append_system(f"> {raw}")
        self._start(argv)

    def _reset_composer(self) -> None:
        self._set_composer("")
        self._history_index = None
        self._history_draft = ""
        self._focus_composer()

    def _record_history(self, raw: str) -> None:
        self._history.append(raw)
        if len(self._history) > 100:
            del self._history[: len(self._history) - 100]

    def _collapse_brand(self) -> None:
        if self._brand_collapsed:
            return
        self._brand_collapsed = True
        self._refresh_chrome()

    def _start(self, argv: list[str]) -> None:
        self._close_menu()
        cancel = asyncio.Event()
        self._busy = True
        self._cancel = cancel
        self._cancel_requested = False
        self._run_started = time.monotonic()
        self._set_status(self._running_status())
        self._elapsed_timer = self.set_interval(1.0, self._refresh_elapsed)
        self._task = asyncio.create_task(self._execute(argv, cancel))

    async def _execute(self, argv: list[str], cancel: asyncio.Event) -> None:
        try:
            result = await self._runner(argv, self._write, cancel)
        except OSError as error:
            self._append_system(f"启动失败：{error}")
            status = "启动失败"
        else:
            status = self._report_result(result)
        finally:
            self._stop_elapsed()
            self._busy = False
            self._cancel = None
            self._task = None
        self._set_status(status)
        self._focus_composer()

    def _report_result(self, result: CliResult) -> str:
        if result.cancelled:
            suffix = f"（退出码 {result.returncode}）" if result.returncode is not None else ""
            self._append_system(f"已取消{suffix}")
            return "已取消"
        if result.returncode is None:
            self._append_system("命令已结束，无退出码。")
            return "上次命令已结束"
        self._append_system(f"退出码 {result.returncode}")
        return f"上次退出码 {result.returncode}"

    def _show_help(self) -> None:
        self._collapse_brand()
        self._append_system("ReScene 命令：")
        for name, description in COMMANDS[:-2]:
            self._append_system(f"  {name}  {description}")
        self._append_system("本地命令：")
        for name, description in COMMANDS[-2:]:
            self._append_system(f"  {name}  {description}")
        self._append_system("筛选：输入 / 或按 Tab 打开补全，继续输入会实时过滤命令名和说明。")
        self._append_system("填入：↑↓ 选择后按 Enter，或直接按 Tab；只填入命令，不会自动运行。")
        self._append_system("提交：菜单关闭后再按 Enter；直接输入完整命令也可提交。")
        self._append_system("历史：菜单关闭时 ↑↓ 回看本次会话；PgUp/PgDn 滚动；Ctrl+End 最新。")
        self._append_system("退出与取消：Esc 关闭菜单或取消命令，Ctrl+Q 空闲时退出。")
        self._set_status("已显示帮助")
        self._focus_composer()

    # -- output ----------------------------------------------------------

    def _write(self, source: OutputSource, line: str) -> None:
        if source == "stderr":
            self._transcript.write(Text.assemble(("stderr │ ", "bold #F87171"), (line, "#F1F5F9")))
        else:
            self._transcript.write(Text(line))

    async def on_unmount(self) -> None:
        self._stop_elapsed()
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
