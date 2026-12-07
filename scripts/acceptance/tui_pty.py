"""Drive rescene-tui in a real Windows pseudo console and assert on the rendered screen.

The script starts ``rescene-tui`` under ``pywinpty`` at a fixed size, feeds keys, parses the
output with ``pyte`` and checks that each scenario leaves the expected text on screen. It writes
one text snapshot per step so the run can be reviewed afterwards.

Dependencies (pywinpty, pyte, psutil) are acceptance-only and are not part of pyproject.toml::

    python -m pip install pywinpty pyte psutil
    python scripts/acceptance/tui_pty.py --out <evidence dir> --input <image dir>
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

KEYS = {
    "tab": "\t",
    "enter": "\r",
    "esc": "\x1b",
    "up": "\x1b[A",
    "down": "\x1b[B",
    "pgup": "\x1b[5~",
    "pgdn": "\x1b[6~",
    "ctrl_end": "\x1b[1;5F",
    "ctrl_q": "\x11",
    "backspace": "\x7f",
}


@dataclass
class Step:
    name: str
    passed: bool
    detail: str
    snapshot: str


@dataclass
class Session:
    command: list[str]
    cols: int
    rows: int
    cwd: Path
    out: Path
    steps: list[Step] = field(default_factory=list)

    def __post_init__(self) -> None:
        import pyte
        from winpty import PtyProcess

        self.screen = pyte.Screen(self.cols, self.rows)
        self.stream = pyte.Stream(self.screen)
        self.proc = PtyProcess.spawn(self.command, cwd=str(self.cwd), dimensions=(self.rows, self.cols))

    def pump(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.proc.isalive():
                break
            try:
                data = self.proc.read(65536)
            except EOFError:
                break
            if data:
                self.stream.feed(data)
            else:
                time.sleep(0.05)

    def text(self) -> str:
        return "\n".join(line.rstrip() for line in self.screen.display)

    def send(self, keys: str, settle: float = 0.6) -> None:
        self.proc.write(KEYS.get(keys, keys))
        self.pump(settle)

    def type(self, text: str, settle: float = 0.6) -> None:
        for char in text:
            self.proc.write(char)
            self.pump(0.05)
        self.pump(settle)

    def wait_for(self, predicate: Callable[[str], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate(self.text()):
                return True
            self.pump(0.25)
        return predicate(self.text())

    def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows
        self.proc.setwinsize(rows, cols)
        self.screen.resize(rows, cols)
        self.pump(1.0)

    def check(self, name: str, passed: bool, detail: str) -> bool:
        snapshot = self.out / f"{name}.txt"
        snapshot.write_text(self.text() + "\n", encoding="utf-8")
        self.steps.append(Step(name, passed, detail, snapshot.name))
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}", flush=True)
        return passed

    def close(self) -> int | None:
        if self.proc.isalive():
            self.proc.terminate(force=True)
        return self.proc.exitstatus


def _descendants(pid: int) -> list[int]:
    """Every process under the pty host except the TUI itself, which stays alive by design."""
    import psutil

    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return []
    keep = []
    for child in children:
        try:
            if "rescene.tui" in " ".join(child.cmdline()):
                continue
        except psutil.NoSuchProcess:
            continue
        keep.append(child.pid)
    return keep


def _alive(pids: list[int]) -> list[str]:
    import psutil

    out = []
    for pid in pids:
        try:
            process = psutil.Process(pid)
            if process.status() == psutil.STATUS_ZOMBIE:
                continue
            out.append(f"{pid}:{' '.join(process.cmdline())[:120]}")
        except psutil.NoSuchProcess:
            continue
    return out


def clear(s: Session, count: int = 80) -> None:
    for _ in range(count):
        s.proc.write(KEYS["backspace"])
    s.pump(0.6)


COMMAND_NAMES = (
    "preprocess",
    "run",
    "create-reuse-bundle",
    "run-job",
    "benchmark",
    "report",
    "evaluate",
    "/help",
    "/quit",
)


def _composer_top(lines: list[str]) -> int:
    """Index of the composer box's top border (wide: ╭…╮, narrow: a rule above and below)."""
    borders = [i for i, line in enumerate(lines) if line.lstrip().startswith(("╭", "╰", "─"))]
    return borders[-2] if len(borders) >= 2 else len(lines)


def menu_rows(text: str) -> list[str]:
    """Command names on the menu rows directly above the composer box."""
    lines = text.splitlines()
    top = _composer_top(lines)
    rows = []
    for line in reversed(lines[:top]):
        name = line.strip().split("  ", 1)[0]
        if name not in COMMAND_NAMES:
            break
        rows.append(name)
    return rows


def _menu_rows_clean(text: str) -> bool:
    """Every menu row holds exactly one command and its description, nothing from the transcript."""
    lines = text.splitlines()
    top = _composer_top(lines)
    rows = menu_rows(text)
    block = lines[top - len(rows) : top]
    return bool(rows) and all(len(line.strip().split("  ")) == 2 for line in block)


def scenario_wide(args: argparse.Namespace, out: Path) -> list[Step]:
    s = Session(args.command, 120, 30, args.cwd, out)
    s.pump(4.0)
    s.check("T2-brand", "v1.0.0" in s.text() and "Ctrl+Q 退出" in s.text(), "品牌栏（字符画 + 版本）与按键提示可见")
    s.type("/")
    names = ["preprocess", "run", "create-reuse-bundle", "run-job", "benchmark", "report", "evaluate", "/help", "/quit"]
    seen = set(menu_rows(s.text()))
    for _ in range(len(names)):
        s.send("down", 0.3)
        seen |= set(menu_rows(s.text()))
    missing = [name for name in names if name not in seen]
    s.check("T2-menu", not missing, f"/ 菜单可滚动列出 9 项；缺失 {missing}")
    clear(s)
    s.type("/ru")
    rows = menu_rows(s.text())
    s.check("T2-filter", rows and set(rows) <= {"run", "run-job"} and "run" in rows, f"输入 /ru 后菜单只剩 {rows}")
    s.send("esc")
    clear(s)

    # T3: Tab completion, explicit selection fills without running, /help runs directly.
    s.type("pre")
    s.send("tab")
    s.send("tab")
    s.check(
        "T3-tab",
        "preprocess " in s.text() and "> preprocess" not in s.text(),
        "Tab 打开建议并补全为 preprocess，不执行",
    )
    clear(s)
    s.type("/")
    s.send("down")
    s.send("enter")
    s.check("T3-enter-fill", "> run" not in s.text() and "run " in s.text(), "↓ 选中 run 后 Enter 只填入，不执行")
    clear(s)
    s.type("/help")
    s.send("enter", 1.0)
    s.check("T3-help", "ReScene 命令" in s.text(), "手输 /help 直接执行")
    s.type("draft text")
    s.send("up")
    s.check("T3-history-up", "/help" in s.text().splitlines()[-3:].__repr__(), "↑ 调出历史 /help")
    s.send("down")
    s.check("T3-history-draft", "draft text" in s.text(), "↓ 回到未提交草稿")
    clear(s)

    # T4: run preprocess and stream output, then report the real exit code.
    s.type(f'preprocess --input "{args.input}" --scene v100-tui --profile fast')
    s.send("enter", 0.3)
    running = s.wait_for(lambda t: "运行中" in t, 5)
    finished = s.wait_for(lambda t: "退出码 0" in t, 120)
    s.check("T4-stream", running and finished and '"selected"' in s.text(), "运行中计时、JSON 计数流入、退出码 0")

    # T7: scroll back with PgUp, keep the draft, return with Ctrl+End.
    for _ in range(3):
        s.type("/help")
        s.send("enter", 0.8)
    s.type("keep me")
    s.send("pgup", 1.0)
    paged = s.text()
    s.send("pgdn", 0.6)
    s.send("ctrl_end", 0.8)
    s.check("T7-scroll", "keep me" in paged and "keep me" in s.text(), "PgUp/PgDn/Ctrl+End 翻页时草稿保留")
    for _ in range(8):
        s.send("backspace", 0.02)

    # T8: Ctrl+Q exits when idle.
    s.send("ctrl_q", 2.0)
    s.pump(2.0)
    exited = not s.proc.isalive()
    s.check("T8-idle", exited and s.proc.exitstatus == 0, f"空闲 Ctrl+Q 退出，退出码 {s.proc.exitstatus}")
    s.close()

    q = Session(args.command, 120, 30, args.cwd, out)
    q.pump(3.0)
    q.type("/quit")
    q.send("enter", 2.0)
    q.pump(1.0)
    q.check("T8-quit", not q.proc.isalive(), f"/quit 退出，退出码 {q.proc.exitstatus}")
    q.close()
    return s.steps + q.steps


def scenario_cancel(args: argparse.Namespace, out: Path) -> list[Step]:
    """T5 and T8-busy: cancel a long `run` and refuse Ctrl+Q while it runs."""
    s = Session(args.command, 120, 30, args.cwd, out)
    s.pump(6.0)
    s.type(f"preprocess --input {args.input} --scene v100-tui-cancel")
    s.send("enter", 0.5)
    started = s.wait_for(lambda t: "运行中" in t, 60)
    local = _descendants(s.proc.pid)
    s.send("ctrl_q", 1.5)
    s.check("T8-busy", s.proc.isalive() and "请先按 Esc 取消" in s.text(), "运行中 Ctrl+Q 不退出并提示先取消")
    s.send("esc", 0.5)
    cancelled = s.wait_for(lambda t: "已取消" in t, 60)
    time.sleep(3.0)
    # the job object terminates the tree asynchronously: poll until every descendant is gone
    left = _alive(local)
    for _ in range(30):
        if not left:
            break
        time.sleep(1.0)
        left = _alive(local)
    remote = ""
    if args.remote_probe:
        import subprocess

        remote = subprocess.run(
            [*args.remote_probe, args.run_id], capture_output=True, text=True, timeout=60
        ).stdout.strip()
    s.check(
        "T5-cancel",
        started and cancelled and not left and not remote,
        f"Esc 取消；本机后代 {len(local)} 个、残留 {left}；远端残留进程 {remote or '无'}",
    )
    s.type("/help")
    s.send("enter", 1.0)
    s.check("T5-reuse", "ReScene 命令" in s.text(), "取消后输入区可再用")
    s.send("ctrl_q", 2.0)
    s.close()
    return s.steps


def scenario_narrow(args: argparse.Namespace, out: Path) -> list[Step]:
    s = Session(args.command, 54, 16, args.cwd, out)
    s.pump(4.0)
    s.check("T6-hints", "Tab 补全 · ↑↓ 历史 · Esc 取消" in s.text(), "54×16 切换为窄版提示")
    s.type("/help")
    s.send("enter", 1.0)
    s.type("/")
    s.check("T6-overlap", _menu_rows_clean(s.text()), f"菜单行 {menu_rows(s.text())} 各自独占一行，不与输出重叠")
    s.send("esc")
    s.send("backspace")
    s.resize(40, 12)
    s.resize(140, 40)
    s.resize(54, 16)
    s.check("T6-resize", s.proc.isalive(), "缩放窗口后进程仍在运行")
    s.close()
    return s.steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="directory for snapshots and results.json")
    parser.add_argument("--input", type=Path, required=True, help="image directory used for preprocess/run")
    parser.add_argument("--cwd", type=Path, default=Path.cwd(), help="working directory for rescene-tui")
    parser.add_argument("--scenario", choices=("all", "wide", "narrow", "cancel"), default="all")
    parser.add_argument("--run-id", default="v100-tui-cancel", help="run id used by the cancel scenario")
    parser.add_argument(
        "--remote-probe",
        nargs="+",
        default=None,
        help="command that prints processes still matching the run id (run id appended), e.g. ssh host pgrep -f",
    )
    parser.add_argument(
        "--command", nargs="+", default=[sys.executable, "-c", "from rescene.tui import main; raise SystemExit(main())"]
    )
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    steps: list[Step] = []
    if args.scenario in ("all", "wide"):
        steps += scenario_wide(args, args.out)
    if args.scenario in ("all", "narrow"):
        steps += scenario_narrow(args, args.out)
    if args.scenario == "cancel":
        steps += scenario_cancel(args, args.out)
    (args.out / "results.json").write_text(
        json.dumps([step.__dict__ for step in steps], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    failed = [step.name for step in steps if not step.passed]
    print(f"{len(steps) - len(failed)}/{len(steps)} passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
