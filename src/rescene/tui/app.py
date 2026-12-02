"""OMP-style interactive terminal front end for ReScene."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal
from textual.message import Message
from textual.widgets import Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from rescene.tui.process import CliResult, CliRunner, OutputSource, check_single_line, parse_argv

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

_HINTS_WIDE = "Tab 补全 · ↑↓ 历史 · PgUp/PgDn 滚动 · Ctrl+End 最新 · Esc 取消 · Ctrl+Q 退出"
_HINTS_NARROW = "Tab 补全 · ↑↓ 历史 · Esc 取消"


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
    #cwd {
        width: 1fr;
        color: #94A3B8;
        text-align: right;
    }
    #transcript {
        height: 1fr;
        background: #0B1120;
        padding: 0 1;
    }
    #status {
        height: 1;
        color: #94A3B8;
        padding: 0 1;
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
        height: 1;
        border: none;
        border-left: wide #1E293B;
        background: #111827;
        color: #F1F5F9;
        padding: 0 1;
    }
    #composer:focus {
        border-left: wide #93B4FF;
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
        self._width = 80
        self._status_text = "就绪"

    @property
    def _composer(self) -> Composer:
        return self.query_one("#composer", Composer)

    @property
    def _transcript(self) -> TranscriptLog:
        return self.query_one("#transcript", TranscriptLog)

    def compose(self) -> ComposeResult:
        with Horizontal(id="brand-bar"):
            yield Static("ReScene", id="brand", markup=False)
            yield Static("", id="cwd", markup=False)
        yield TranscriptLog(id="transcript", max_lines=2_000, min_width=10, wrap=True, markup=False)
        yield Static("就绪", id="status", markup=False)
        yield CommandMenu(
            *(Option(f"{name}  {description}", id=name) for name, description in COMMANDS),
            id="command-menu",
            markup=False,
            compact=True,
        )
        yield Composer(id="composer", placeholder="输入 / 查看命令…")
        yield Static("", id="hints", markup=False)

    def on_mount(self) -> None:
        self._width = self.size.width
        self._refresh_chrome()
        self._append_system("输入 / 查看 ReScene 命令。")
        self._append_system("run --help")
        self._set_status("就绪")
        self._composer.focus()

    def on_resize(self, event: events.Resize) -> None:
        self._width = event.size.width
        self._refresh_chrome()

    def _refresh_chrome(self) -> None:
        narrow = self._width < 60
        cwd = str(Path.cwd())
        self.query_one("#cwd", Static).update(Path(cwd).name if narrow else cwd)
        self.query_one("#hints", Static).update(_HINTS_NARROW if narrow else _HINTS_WIDE)

    def _append_system(self, text: str) -> None:
        self._transcript.write(Text(text, style="#94A3B8"))

    def _set_status(self, text: str) -> None:
        self._status_text = text
        self.query_one("#status", Static).update(text)

    def _running_status(self) -> str:
        return "运行中 · Esc 取消" if self._width < 60 else "运行中：命令执行中 · Esc 取消"

    def _focus_composer(self) -> None:
        self._composer.focus()

    # -- completion menu -------------------------------------------------

    def _open_menu(self) -> None:
        menu = self.query_one(CommandMenu)
        menu.add_class("visible")
        menu.highlighted = 0
        self._menu_open = True
        self._focus_composer()

    def _close_menu(self) -> None:
        self.query_one(CommandMenu).remove_class("visible")
        self._menu_open = False
        self._focus_composer()

    def _apply_option(self, option: Option) -> None:
        command = str(option.id or "")
        if not command:
            return
        self._close_menu()
        composer = self._composer
        composer.value = command
        composer.cursor_position = len(command)
        composer.focus()

    def _accept_highlighted(self) -> None:
        option = self.query_one(CommandMenu).highlighted_option
        if option is not None:
            self._apply_option(option)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._apply_option(event.option)

    def on_composer_paste_rejected(self, message: Composer.PasteRejected) -> None:
        self._set_status(f"粘贴已拒绝：{message.reason}")

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._menu_open:
            self._close_menu()

    # -- key actions -----------------------------------------------------

    def action_complete(self) -> None:
        if self._menu_open:
            self._accept_highlighted()
        else:
            self._open_menu()

    def action_history_previous(self) -> None:
        if self._menu_open:
            self.query_one(CommandMenu).action_cursor_up()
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
        composer.value = text
        composer.cursor_position = len(text)
        composer.focus()

    def action_composer_enter(self) -> None:
        if self._menu_open:
            self._accept_highlighted()
            return
        self._submit_composer()

    def action_escape(self) -> None:
        if self._menu_open:
            self._close_menu()
            return
        if self._busy and self._cancel is not None:
            self._cancel.set()
            self._set_status("正在取消…")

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
            self._set_status("命令运行中：请先按 Esc 取消，再退出。")
            return
        self.exit()

    # -- execution -------------------------------------------------------

    def _submit_composer(self) -> None:
        raw = self._composer.value.strip()
        if not raw:
            return
        if self._busy:
            self._set_status("命令运行中：按 Esc 取消后再提交。")
            return
        if raw == "/quit":
            self.exit()
            return
        if raw == "/help":
            self._record_history(raw)
            self._composer.value = ""
            self._history_index = None
            self._history_draft = ""
            self._show_help()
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
        composer = self._composer
        composer.value = ""
        composer.cursor_position = 0
        self._history_index = None
        self._history_draft = ""
        self._append_system(f"> {raw}")
        self._start(argv)

    def _record_history(self, raw: str) -> None:
        self._history.append(raw)
        if len(self._history) > 100:
            del self._history[: len(self._history) - 100]

    def _start(self, argv: list[str]) -> None:
        cancel = asyncio.Event()
        self._busy = True
        self._cancel = cancel
        self._set_status(self._running_status())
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
        self._append_system(f"退出码 {result.returncode}")
        return "就绪"

    def _show_help(self) -> None:
        self._append_system("ReScene 命令：")
        for name, description in COMMANDS[:-2]:
            self._append_system(f"  {name}  {description}")
        self._append_system("本地命令：")
        for name, description in COMMANDS[-2:]:
            self._append_system(f"  {name}  {description}")
        self._append_system("按键：Tab 补全，↑↓ 历史，PgUp/PgDn 滚动，Ctrl+End 最新，Esc 关闭/取消。")
        self._set_status("已显示帮助")

    # -- output ----------------------------------------------------------

    def _write(self, source: OutputSource, line: str) -> None:
        if source == "stderr":
            self._transcript.write(Text.assemble(("stderr │ ", "bold #F87171"), (line, "#F1F5F9")))
        else:
            self._transcript.write(Text(line))

    async def on_unmount(self) -> None:
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
