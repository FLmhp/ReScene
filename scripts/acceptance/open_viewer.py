"""Open the finished job's 3D result and capture the canvas (works for Web or the desktop app).

Uses force clicks because the result actions sit in a sticky bar that Playwright cannot
scroll into view reliably.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


def click(page, label: str, exact: bool = False, last: bool = False) -> bool:
    loc = page.get_by_role("button", name=re.compile(label) if not exact else label)
    if not loc.count():
        loc = page.get_by_text(label, exact=exact)
    if not loc.count():
        return False
    target = loc.last if last else loc.first
    try:
        target.click(force=True, timeout=8000)
    except Exception:
        target.evaluate("el => el.click()")
    page.wait_for_timeout(1500)
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--cdp")
    ap.add_argument("--email")
    ap.add_argument("--password-env", default="RESCENE_ACCEPT_PASSWORD")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(args.cdp) if args.cdp else pw.chromium.launch()
        if args.cdp:
            page = browser.contexts[0].pages[0]
        else:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
            page = ctx.new_page()
            page.goto("https://app.rescene.xyz", wait_until="networkidle")
            if page.get_by_label("邮箱或用户名").count():
                page.get_by_label("邮箱或用户名").fill(args.email)
                page.get_by_label("密码", exact=True).fill(os.environ[args.password_env])
                page.get_by_role("button", name="登录", exact=True).click(force=True)
            page.wait_for_timeout(4000)

        if click(page, args.project):
            page.wait_for_timeout(2500)
        click(page, r"^任务")
        page.wait_for_timeout(1200)
        click(page, "已完成")
        page.wait_for_timeout(2000)
        click(page, "查看结果")
        page.wait_for_timeout(2000)
        shot = out / "viewer-result.png"
        page.screenshot(path=str(shot))
        click(page, "打开三维场景")
        page.wait_for_timeout(20000)
        page.screenshot(path=str(out / "viewer-3d.png"))
        info = {
            "url": page.url,
            "canvas": page.locator("canvas").count(),
            "webgl": page.evaluate(
                "(() => { const c = document.querySelector('canvas');"
                " if (!c) return null; return !!(c.getContext('webgl2') || c.getContext('webgl')); })()"
            ),
        }
        (out / "viewer-info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(info, ensure_ascii=False), flush=True)
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
