"""Drive ReScene on an Android device through uiautomator2 and record screenshots per step.

The script is an acceptance aid, not part of the product: it logs in with an account given in the
environment, walks the workbench, and saves one screenshot per step under ``--out``. It never
prints the password and refuses to run when the device shows a different package version than the
one asked for.

Setup (the tooling is not a project dependency)::

    python -m pip install uiautomator2
    adb install -r app-release.apk
    export RESCENE_ANDROID_EMAIL=... RESPINE_ANDROID_PASSWORD=...

    python scripts/acceptance/android_u2.py --serial <serial> --expect-version 1.0.0 --out evidence/android
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

PACKAGE = "app.rescene.mobile"


def installed_version(device) -> str:  # noqa: ANN001 - uiautomator2 device
    """Return the installed versionName, or an empty string when the package is missing."""
    info = device.app_info(PACKAGE)
    return str(info.get("versionName", "")) if info else ""


def shot(device, out: Path, name: str) -> bool:  # noqa: ANN001
    """Save a screenshot and report whether it was written."""
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}.png"
    device.screenshot(str(path))
    print(f"screenshot {path}", flush=True)
    return path.exists()


def tap_text(device, text: str, timeout: float = 20.0) -> bool:  # noqa: ANN001
    """Tap the first element carrying ``text``; return whether it appeared."""
    element = device(text=text, className="android.widget.TextView")
    if element.wait(timeout=timeout):
        element.click()
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--serial", default=None, help="adb serial; the only connected device when omitted")
    parser.add_argument("--expect-version", default=None, help="required versionName, e.g. 1.0.0")
    parser.add_argument("--out", type=Path, required=True, help="directory for step screenshots")
    parser.add_argument("--email-env", default="RESCENE_ANDROID_EMAIL")
    parser.add_argument("--password-env", default="RESCENE_ANDROID_PASSWORD")
    parser.add_argument("--settle", type=float, default=3.0, help="seconds to wait after each step")
    args = parser.parse_args(argv)

    try:
        import uiautomator2 as u2
    except ImportError:
        print("uiautomator2 is not installed: python -m pip install uiautomator2", file=sys.stderr)
        return 2

    device = u2.connect(args.serial) if args.serial else u2.connect()
    version = installed_version(device)
    print(f"{PACKAGE} versionName={version or 'not installed'}", flush=True)
    if args.expect_version and version != args.expect_version:
        print(f"expected versionName {args.expect_version}", file=sys.stderr)
        return 1

    device.app_start(PACKAGE, stop=True)
    time.sleep(args.settle)
    shot(device, args.out, "01-launch")

    email = os.environ.get(args.email_env, "")
    password = os.environ.get(args.password_env, "")
    if email and password:
        if device(className="android.widget.EditText").wait(timeout=20):
            fields = device(className="android.widget.EditText")
            fields[0].set_text(email)
            fields[1].set_text(password)
            shot(device, args.out, "02-credentials-filled")
            if tap_text(device, "登录"):
                time.sleep(args.settle)
        shot(device, args.out, "03-signed-in")

    for name, label in (("04-projects", "项目"), ("05-notifications", "通知"), ("06-settings", "设置")):
        if tap_text(device, label):
            time.sleep(args.settle)
            shot(device, args.out, name)
    shot(device, args.out, "07-final")
    print("android walkthrough finished", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
