"""Optional interactive front end for the existing ReScene CLI."""

import argparse
import sys
from importlib.util import find_spec

_INSTALL = 'python -m pip install -e ".[tui]"'


def main(argv: list[str] | None = None) -> int:
    """Open the TUI in a terminal; keep noninteractive usage on the plain CLI."""
    parser = argparse.ArgumentParser(
        prog="rescene-tui",
        description="在交互式终端中输入 ReScene 命令并查看输出。",
        epilog=f"安装：{_INSTALL}。自动化和重定向请使用 rescene。",
    )
    parser.parse_args(argv)
    modules = ("textual", "rich", "win32job") if sys.platform == "win32" else ("textual", "rich")
    if any(find_spec(name) is None for name in modules):
        print(f"请先安装 ReScene TUI：{_INSTALL}", file=sys.stderr)
        return 2
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        print("rescene-tui 需要交互式终端；自动化和重定向请使用 rescene。", file=sys.stderr)
        return 2

    from rescene.tui.app import ReSceneTui
    from rescene.tui.process import run_cli

    ReSceneTui(run_cli).run()
    return 0
