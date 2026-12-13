"""Check built Web/Desktop UI with isolated API fixtures and save screenshots.

``--image-edit-only`` runs the local image-preprocessing acceptance flow without
requiring a frozen task image and never contacts a production API.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import time
import zlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import Browser, Locator, Page, expect, sync_playwright


def verify_media_selection(page: Page, output: Path, client: str) -> None:
    requests = []

    def record(request):
        if "/upload-session" in request.url:
            requests.append(request.url)

    page.on("request", record)
    upload = page.get_by_label("选择图片或视频", exact=True)
    upload.set_input_files({"name": "renamed.jpg", "mimeType": "image/jpeg", "buffer": b"not a JPEG"})
    expect(page.get_by_text("内容与扩展名不符", exact=False)).to_be_visible()
    page.screenshot(path=str(output / f"{client}-material-validation.png"))
    with io.BytesIO() as raw:
        Image.new("RGB", (96, 96), (128, 128, 128)).save(raw, format="JPEG")
        photo = raw.getvalue()

    upload.set_input_files(
        [{"name": name, "mimeType": "image/jpeg", "buffer": photo} for name in ("blur.jpg", "copy.jpg")]
    )
    sheet = page.get_by_role("dialog", name="素材检查提示")
    expect(sheet).to_be_visible()
    expect(sheet).to_contain_text("可能模糊")
    expect(sheet).to_contain_text("可能重复")
    page.wait_for_timeout(600)
    page.screenshot(path=str(output / f"{client}-material-warning-sheet.png"))
    sheet.get_by_role("button", name="重新选择", exact=True).click()
    expect(sheet).to_have_count(0)
    expect(upload).to_be_enabled()
    assert not requests, requests
    page.remove_listener("request", record)


FIXTURE_EMAIL = "demo@example.test"
FIXTURE_PASSWORD = "fixture-password"


def sign_in(page: Page, base: str) -> None:
    page.goto(base, wait_until="domcontentloaded")
    page.get_by_label("邮箱", exact=False).fill(FIXTURE_EMAIL)
    page.get_by_label("密码", exact=True).fill(FIXTURE_PASSWORD)
    page.get_by_role("button", name="登录", exact=True).click()
    expect(page.get_by_role("heading", name="项目列表", exact=True)).to_be_visible()


def respond_to_login(route) -> None:
    assert route.request.method == "POST"
    assert route.request.post_data_json == {"email": FIXTURE_EMAIL, "password": FIXTURE_PASSWORD}
    route.fulfill(json={"access_token": "fixture", "token_type": "bearer"})


IMAGE_EDIT_PROJECT = {
    "id": "p-edit",
    "name": "图片编辑验收",
    "owner_id": "u1",
    "effective_role": "owner",
    "asset_count": 0,
    "job_count": 0,
    "has_active_jobs": False,
    "cover": None,
    "latest_job": None,
}
RED = (220, 35, 35)
GREEN = (35, 165, 75)
YELLOW = (225, 195, 30)
BLUE = (40, 60, 215)
MARKER = (210, 40, 40)
QUADRANT_COLORS = (RED, GREEN, YELLOW, BLUE)
QUADRANT_POINTS = ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75))


def _quadrant_image(size: tuple[int, int]) -> Image.Image:
    image = Image.new("RGB", size)
    width, height = size
    boxes = (
        (0, 0, width // 2, height // 2),
        (width // 2, 0, width, height // 2),
        (0, height // 2, width // 2, height),
        (width // 2, height // 2, width, height),
    )
    draw = ImageDraw.Draw(image)
    for box, color in zip(boxes, QUADRANT_COLORS, strict=True):
        draw.rectangle(box, fill=color)
    return image


def _write_oriented_jpeg(path: Path, size: tuple[int, int], orientation: int) -> None:
    image = _quadrant_image(size)
    exif = Image.Exif()
    exif[274] = orientation
    image.save(path, format="JPEG", quality=95, exif=exif)


def _corrupt_png_idat(source: Path, target: Path) -> None:
    """Keep a valid chunk layout and CRC while making the IDAT zlib stream invalid."""
    data = bytearray(source.read_bytes())
    offset = 8
    while offset + 12 <= len(data):
        length = int.from_bytes(data[offset : offset + 4], "big")
        kind = bytes(data[offset + 4 : offset + 8])
        payload = bytearray(data[offset + 8 : offset + 8 + length])
        if kind == b"IDAT":
            payload[0] = 0
            data[offset + 8 : offset + 8 + length] = payload
            crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
            data[offset + 8 + length : offset + 12 + length] = crc.to_bytes(4, "big")
            target.write_bytes(data)
            return
        offset += 12 + length
    raise AssertionError("PNG fixture has no IDAT chunk")


def _image_edit_fixtures(output: Path) -> dict[str, Path]:
    directory = output / "image-edit-fixtures"
    directory.mkdir(parents=True, exist_ok=True)
    orientation6 = directory / "orientation6.jpg"
    mirror5 = directory / "mirror5.jpg"
    transparent = directory / "transparent.png"
    corrupt = directory / "corrupt.png"
    clean = directory / "corrupt-source.png"
    wrong = directory / "wrong.jpg"
    _write_oriented_jpeg(orientation6, (2400, 1600), 6)
    _write_oriented_jpeg(mirror5, (1600, 1000), 5)
    image = Image.new("RGBA", (2000, 1000), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((0, 0, 600, 350), fill=(*MARKER, 255))
    image.save(transparent, format="PNG")
    Image.new("RGB", (640, 480), (20, 30, 40)).save(clean, format="PNG")
    _corrupt_png_idat(clean, corrupt)
    clean.unlink()
    wrong.write_bytes(b"this is not a JPEG file\n" * 8)
    with Image.open(orientation6) as check:
        assert check.getexif().get(274) == 6
    with Image.open(mirror5) as check:
        assert check.getexif().get(274) == 5
    with Image.open(transparent) as check:
        assert check.mode == "RGBA" and check.getpixel((1999, 999))[3] == 0
    broken = False
    try:
        with Image.open(corrupt) as check:
            check.load()
    except (OSError, SyntaxError):
        broken = True
    assert broken, "corrupt PNG fixture still decodes"
    return {
        "orientation6": orientation6,
        "mirror5": mirror5,
        "transparent": transparent,
        "corrupt": corrupt,
        "wrong": wrong,
    }


def _canvas_shape(canvas: Locator) -> list[int] | None:
    if not canvas.count():
        return None
    try:
        return canvas.evaluate("canvas => [canvas.width, canvas.height]")
    except Exception:
        return None


def _read_pixels(canvas: Locator, points) -> list[list[int]] | None:
    return canvas.evaluate(
        """(canvas, points) => {
          const context = canvas.getContext("2d");
          if (!context) return null;
          return points.map(([fx, fy]) => {
            const x = Math.min(canvas.width - 1, Math.max(0, Math.floor(canvas.width * fx)));
            const y = Math.min(canvas.height - 1, Math.max(0, Math.floor(canvas.height * fy)));
            return Array.from(context.getImageData(x, y, 1, 1).data);
          });
        }""",
        list(points),
    )


def _pixel_checks(canvas: Locator, expectations) -> bool:
    pixels = _read_pixels(canvas, [item[0] for item in expectations])
    if pixels is None or len(pixels) != len(expectations):
        return False
    for pixel, (_, rgb, alpha) in zip(pixels, expectations, strict=True):
        if alpha == 0:
            if pixel[3] > 8:
                return False
        elif pixel[3] < 247:
            return False
        if rgb is not None and any(abs(pixel[index] - rgb[index]) > 60 for index in range(3)):
            return False
    return True


def _wait_until(page: Page, predicate, description: str, *, timeout_ms: int = 90_000) -> None:
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            value = predicate()
        except Exception:
            value = None
        if value:
            return
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {description}")
        page.wait_for_timeout(100)


def _expect_pixels(page: Page, canvas: Locator, expectations) -> None:
    _wait_until(
        page,
        lambda: _pixel_checks(canvas, expectations),
        "preview canvas pixels",
        timeout_ms=45_000,
    )
    pixels = _read_pixels(canvas, [item[0] for item in expectations])
    assert pixels is not None
    for pixel, (point, rgb, alpha) in zip(pixels, expectations, strict=True):
        if alpha == 0:
            assert pixel[3] <= 8, (point, pixel)
        else:
            assert pixel[3] >= 247, (point, pixel)
        if rgb is not None:
            assert all(abs(pixel[index] - rgb[index]) <= 60 for index in range(3)), (point, pixel, rgb)


def _quadrant_expectations(colors) -> list:
    return [(point, color, 255) for point, color in zip(QUADRANT_POINTS, colors, strict=True)]


def _transparent_expectations(*, transparent: bool) -> list:
    empty_alpha = 0 if transparent else 255
    return [
        ((0.85, 0.15), MARKER, 255),
        ((0.15, 0.85), None, empty_alpha),
        ((0.15, 0.15), None, empty_alpha),
    ]


def _edit_entry(page: Page) -> Locator:
    return page.get_by_role("button", name="编辑后上传图片", exact=True)


def _edit_panel(page: Page) -> Locator:
    return page.get_by_role("region", name="编辑后上传图片", exact=True)


def _enter_edit(page: Page, paths: list[Path], *, keyboard: bool) -> tuple[Locator, Locator]:
    entry = _edit_entry(page)
    expect(entry).to_be_enabled()
    edit_input = page.get_by_label("选择要编辑的图片", exact=True)
    expect(edit_input).to_have_count(1)
    assert edit_input.evaluate("element => element.tagName") == "INPUT"
    assert edit_input.evaluate("element => element.type") == "file"
    assert edit_input.get_attribute("accept") == ".jpg,.jpeg,.png"
    with page.expect_file_chooser() as chooser:
        if keyboard:
            entry.focus()
            page.keyboard.press("Enter")
        else:
            entry.click()
    chooser.value.set_files([str(path) for path in paths])
    panel = _edit_panel(page)
    expect(panel).to_be_visible(timeout=30_000)
    expect(panel.get_by_role("heading", name="编辑后上传图片", exact=True)).to_be_visible()
    expect(page.get_by_label("选择图片或视频", exact=True)).to_be_disabled()
    return panel, entry


def _select_edit_option(page: Page, label: str, option: str) -> None:
    control = page.get_by_label(label, exact=True)
    expect(control).to_be_visible()
    assert control.evaluate("element => element.tagName") == "SELECT"
    control.select_option(label=option)


def _expect_angle(panel: Locator, degrees: int) -> None:
    expect(panel.get_by_text(f"旋转角度：{degrees}°", exact=True)).to_be_visible()


def _generate_preview(page: Page, panel: Locator, *, keyboard: bool = False) -> None:
    button = panel.get_by_role("button", name="生成预览", exact=True)
    expect(button).to_be_enabled()
    if keyboard:
        button.focus()
        page.keyboard.press("Enter")
    else:
        button.click()
    expect(panel.get_by_text("设置已更改，请重新生成预览", exact=True)).to_have_count(0, timeout=90_000)


def _show_preview_page(page: Page, panel: Locator, index: int, total: int) -> None:
    label = panel.get_by_text(re.compile(r"第\s*\d+\s*/\s*\d+\s*张")).first
    expect(label).to_be_visible(timeout=90_000)
    match = re.search(r"第\s*(\d+)", label.inner_text())
    assert match
    current = int(match.group(1))
    while current < index:
        panel.get_by_role("button", name="下一张", exact=True).click()
        current += 1
        expect(panel.get_by_text(re.compile(rf"第\s*{current}\s*/\s*{total}\s*张")).first).to_be_visible()
    while current > index:
        panel.get_by_role("button", name="上一张", exact=True).click()
        current -= 1
        expect(panel.get_by_text(re.compile(rf"第\s*{current}\s*/\s*{total}\s*张")).first).to_be_visible()
    expect(panel.get_by_text(re.compile(rf"第\s*{index}\s*/\s*{total}\s*张")).first).to_be_visible()


def _expect_format(panel: Locator, label: str) -> None:
    expect(panel.get_by_text(re.compile(rf"结果\s+\d+\s*×\s*\d+\s*·\s*{label}$"))).to_be_visible(timeout=90_000)


def _expect_preview(page: Page, panel: Locator, name: str, width: int, height: int) -> Locator:
    canvas = panel.get_by_role("img", name="图片预览", exact=True)
    expect(canvas).to_be_visible(timeout=90_000)
    scale = min(1.0, 480 / max(width, height))
    expected_size = [max(1, int(width * scale + 0.5)), max(1, int(height * scale + 0.5))]
    _wait_until(page, lambda: _canvas_shape(canvas) == expected_size, "preview canvas size")
    assert canvas.evaluate(
        """element => {
          const image = element.getBoundingClientRect();
          const frame = element.parentElement.getBoundingClientRect();
          return image.left >= frame.left && image.right <= frame.right
            && image.top >= frame.top && image.bottom <= frame.bottom
            && Math.abs(image.width - image.height * element.width / element.height) < 1;
        }"""
    ), "Preview is cropped or stretched"
    expect(panel.get_by_text(re.compile(rf"结果\s*{width}\s*[×x]\s*{height}")).first).to_be_visible()
    expect(panel.get_by_text(name, exact=True).first).to_be_visible()
    return canvas


def _expect_no_overflow(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def _assert_visible_focus(control: Locator) -> None:
    assert control.evaluate("element => element.matches(':focus-visible')")
    style = control.evaluate(
        """element => {
          const computed = getComputedStyle(element);
          return { style: computed.outlineStyle, width: parseFloat(computed.outlineWidth) };
        }"""
    )
    assert style["style"] != "none" and style["width"] >= 1.5, style


def _assert_reduced_motion(page: Page, panel: Locator) -> None:
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    _wait_until(
        page,
        lambda: panel.evaluate(
            """element => document.getAnimations().every(animation => {
              const target = animation.effect && animation.effect.target;
              return !target || !element.contains(target) || animation.playState !== "running";
            })"""
        ),
        "reduced-motion editor animations to settle",
        timeout_ms=10_000,
    )


def _cancel_edit(page: Page, panel: Locator, entry: Locator) -> None:
    panel.get_by_role("button", name="取消", exact=True).click()
    expect(panel).to_have_count(0)
    expect(entry).to_be_focused()
    expect(page.get_by_label("选择图片或视频", exact=True)).to_be_enabled()
    assert page.locator(".upload-row").count() == 0


def _image_edit_api(project: dict, sessions: list):
    project_id = project["id"]

    def api(route) -> None:
        path = urlsplit(route.request.url).path
        if path == "/v1/auth/login":
            respond_to_login(route)
        elif path == f"/v1/projects/{project_id}/assets/upload-session" and route.request.method == "POST":
            try:
                payload = route.request.post_data_json
            except Exception:
                payload = None
            sessions.append({"url": route.request.url, "body": payload})
            route.fulfill(status=503, json={"detail": "上传通道暂时不可用"})
        elif path.endswith("/events"):
            route.fulfill(body="", content_type="text/event-stream")
        elif path in {f"/v1/projects/{project_id}/assets", f"/v1/projects/{project_id}/jobs"}:
            route.fulfill(json={"items": [], "next_cursor": None})
        elif path == f"/v1/projects/{project_id}":
            route.fulfill(json=project)
        elif path == "/v1/projects":
            route.fulfill(json=[project])
        elif path == "/v1/asset-previews":
            route.fulfill(json={"items": []})
        elif path.endswith("/preview"):
            route.fulfill(status=404, json={"detail": "没有预览"})
        else:
            route.fulfill(
                json={
                    "/v1/auth/me": {"id": "u1", "email": FIXTURE_EMAIL, "is_admin": False},
                    "/v1/workers/status": {"online": False, "workers": []},
                    "/v1/notifications/count": {"unread": 0},
                }.get(path, [])
            )

    return api


def _assert_edited_payload(body, name: str, source_digests: set[str]) -> None:
    assert isinstance(body, dict), body
    assert body.get("filename") == name, body
    assert body.get("content_type") == "image/png", body
    size = body.get("size")
    assert isinstance(size, int) and size > 1000, body
    digest = body.get("sha256")
    assert isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest), body
    assert digest not in source_digests, body


def _wait_session_count(page: Page, sessions: list, count: int) -> None:
    _wait_until(page, lambda: len(sessions) == count, f"{count} upload-session request(s)")


def _start_upload(page: Page, panel: Locator, sessions: list) -> None:
    button = panel.get_by_role("button", name="上传处理后的图片", exact=True)
    expect(button).to_be_enabled()
    button.click()
    dialog = page.get_by_role("dialog", name="素材检查提示")
    _wait_until(page, lambda: dialog.is_visible() or bool(sessions), "upload preflight or session request")
    if dialog.is_visible():
        assert not sessions, "preflight made a network request before the upload was confirmed"
        dialog.get_by_role("button", name="仍然上传", exact=True).click()


def _assert_edit_chrome(panel: Locator, total: int, index: int) -> None:
    """The footer holds one primary action plus Cancel; icon buttons are 44px and the pager follows the result count."""
    footer = panel.locator(".image-edit-actions button")
    assert footer.count() == 2, footer.all_inner_texts()
    assert footer.nth(1).inner_text() == "取消"
    for name in ("向左旋转 90°", "向右旋转 90°", *(("上一张", "下一张") if total >= 2 else ())):
        button = panel.get_by_role("button", name=name, exact=True)
        box = button.bounding_box()
        assert box is not None and box["width"] >= 43.5 and box["height"] >= 43.5, (name, box)
        assert button.get_attribute("title") == name
    pager = panel.get_by_role("button", name="上一张", exact=True)
    if total < 2:
        assert pager.count() == 0
        assert panel.get_by_role("button", name="下一张", exact=True).count() == 0
        return
    previous = panel.get_by_role("button", name="上一张", exact=True)
    following = panel.get_by_role("button", name="下一张", exact=True)
    assert previous.get_attribute("aria-disabled") == ("true" if index == 1 else "false")
    assert following.get_attribute("aria-disabled") == ("true" if index == total else "false")


def _verify_wrong_signature(page: Page, output: Path, prefix: str, wrong: Path) -> None:
    panel, entry = _enter_edit(page, [wrong], keyboard=False)
    panel.get_by_role("button", name="生成预览", exact=True).click()
    expect(panel.get_by_role("alert")).to_contain_text("wrong.jpg", timeout=30_000)
    expect(panel.get_by_role("button", name="重试生成", exact=True)).to_be_visible()
    page.screenshot(path=str(output / f"{prefix}-wrong-signature.png"), full_page=True)
    _cancel_edit(page, panel, entry)


def verify_image_edit_page(
    page: Page,
    base: str,
    output: Path,
    client: str,
    width: int,
    height: int,
    appearance: str,
    fixtures: dict[str, Path],
) -> None:
    prefix = f"{client}-{width}-{appearance}-image-edit"
    sessions: list = []
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.route("**/v1/**", _image_edit_api(IMAGE_EDIT_PROJECT, sessions))
    sign_in(page, base)
    expect(page.locator("html")).to_have_attribute("data-theme", appearance)
    page.get_by_role("button", name=IMAGE_EDIT_PROJECT["name"], exact=True).click()
    expect(page.get_by_role("heading", name=IMAGE_EDIT_PROJECT["name"], exact=True)).to_be_visible()
    expect(page.locator(".upload-panel")).to_be_visible()

    with page.expect_file_chooser() as chooser:
        _edit_entry(page).click()
    chooser.value.set_files([])
    expect(_edit_panel(page)).to_have_count(0)
    expect(page.get_by_label("选择图片或视频", exact=True)).to_be_enabled()
    assert not sessions

    panel, entry = _enter_edit(page, [fixtures["orientation6"], fixtures["transparent"]], keyboard=True)
    right = panel.get_by_role("button", name="向右旋转 90°", exact=True)
    left = panel.get_by_role("button", name="向左旋转 90°", exact=True)
    left.focus()
    page.keyboard.press("Tab")
    assert panel.evaluate("element => element.contains(document.activeElement)")
    right.focus()
    page.keyboard.press("Enter")
    _assert_visible_focus(right)
    _expect_angle(panel, 90)
    left.click()
    assert panel.get_by_text("旋转角度：0°", exact=True).count() == 1
    right.click()
    assert panel.get_by_text("旋转角度：90°", exact=True).count() == 1
    _select_edit_option(page, "最长边", "1600 px")
    _select_edit_option(page, "输出格式", "PNG")
    _generate_preview(page, panel, keyboard=True)
    _expect_format(panel, "PNG")
    _show_preview_page(page, panel, 1, 2)
    canvas = _expect_preview(page, panel, "orientation6-edited.png", 1600, 1067)
    _expect_pixels(page, canvas, _quadrant_expectations((BLUE, YELLOW, GREEN, RED)))
    _expect_no_overflow(page)
    _assert_reduced_motion(page, panel)
    _show_preview_page(page, panel, 2, 2)
    canvas = _expect_preview(page, panel, "transparent-edited.png", 800, 1600)
    _expect_pixels(page, canvas, _transparent_expectations(transparent=True))
    _show_preview_page(page, panel, 1, 2)
    _expect_preview(page, panel, "orientation6-edited.png", 1600, 1067)
    page.screenshot(path=str(output / f"{prefix}-preview.png"), full_page=True)
    _assert_edit_chrome(panel, 2, 1)
    _show_preview_page(page, panel, 2, 2)
    _assert_edit_chrome(panel, 2, 2)
    _show_preview_page(page, panel, 1, 2)
    upload_primary = panel.get_by_role("button", name="上传处理后的图片", exact=True)
    expect(upload_primary).to_have_count(1)
    # Re-selecting the current value is not a change: the preview stays and nothing is requested.
    _select_edit_option(page, "最长边", "1600 px")
    expect(panel.get_by_text("设置已更改，请重新生成预览", exact=True)).to_have_count(0)
    _expect_preview(page, panel, "orientation6-edited.png", 1600, 1067)
    assert not sessions

    _select_edit_option(page, "输出格式", "JPG")
    expect(panel.get_by_role("status").filter(has_text="设置已更改，请重新生成预览")).to_be_visible()
    upload = panel.get_by_role("button", name="上传处理后的图片", exact=True)
    assert upload.count() == 0 or upload.first.is_disabled()
    _expect_no_overflow(page)
    page.screenshot(path=str(output / f"{prefix}-invalidated.png"), full_page=True)

    _generate_preview(page, panel)
    _expect_format(panel, "JPG")
    _show_preview_page(page, panel, 1, 2)
    _expect_preview(page, panel, "orientation6-edited.jpg", 1600, 1067)
    _show_preview_page(page, panel, 2, 2)
    canvas = _expect_preview(page, panel, "transparent-edited.jpg", 800, 1600)
    _expect_pixels(page, canvas, _transparent_expectations(transparent=False))
    if width == 1440 and appearance == "light":
        page.screenshot(path=str(output / f"{prefix}-jpg-conversion.png"), full_page=True)
    _cancel_edit(page, panel, entry)
    assert not sessions

    panel, entry = _enter_edit(page, [fixtures["mirror5"]], keyboard=False)
    _select_edit_option(page, "最长边", "原尺寸")
    _select_edit_option(page, "输出格式", "PNG")
    _generate_preview(page, panel)
    _expect_format(panel, "PNG")
    _show_preview_page(page, panel, 1, 1)
    canvas = _expect_preview(page, panel, "mirror5-edited.png", 1000, 1600)
    _assert_edit_chrome(panel, 1, 1)
    _expect_pixels(page, canvas, _quadrant_expectations((RED, YELLOW, GREEN, BLUE)))
    if width == 1440 and appearance == "light":
        page.screenshot(path=str(output / f"{prefix}-mirrored-exif.png"), full_page=True)
    _cancel_edit(page, panel, entry)
    assert not sessions

    panel, entry = _enter_edit(page, [fixtures["orientation6"], fixtures["corrupt"]], keyboard=False)
    _select_edit_option(page, "最长边", "1600 px")
    _select_edit_option(page, "输出格式", "PNG")
    panel.get_by_role("button", name="生成预览", exact=True).click()
    alert = panel.get_by_role("alert")
    expect(alert).to_contain_text("corrupt.png", timeout=90_000)
    expect(panel.get_by_role("button", name="重试生成", exact=True)).to_be_visible()
    upload = panel.get_by_role("button", name="上传处理后的图片", exact=True)
    assert upload.count() == 0 or upload.first.is_disabled()
    _expect_no_overflow(page)
    page.screenshot(path=str(output / f"{prefix}-error.png"), full_page=True)
    assert not sessions
    panel.evaluate(
        """element => {
          window.__imageEditRetryStarted = false;
          const observer = new MutationObserver(() => {
            if (element.textContent.includes("正在处理") || element.textContent.includes("正在生成预览")) {
              window.__imageEditRetryStarted = true;
            }
          });
          observer.observe(element, { subtree: true, childList: true, characterData: true });
        }"""
    )
    panel.get_by_role("button", name="重试生成", exact=True).click()
    page.wait_for_function("() => window.__imageEditRetryStarted === true", timeout=10_000)
    expect(alert).to_contain_text("corrupt.png", timeout=90_000)
    assert not sessions
    _cancel_edit(page, panel, entry)
    assert not sessions

    if width == 1440 and appearance == "light":
        _verify_wrong_signature(page, output, prefix, fixtures["wrong"])
        assert not sessions

    panel, entry = _enter_edit(page, [fixtures["orientation6"], fixtures["transparent"]], keyboard=False)
    right = panel.get_by_role("button", name="向右旋转 90°", exact=True)
    right.click()
    _expect_angle(panel, 90)
    _select_edit_option(page, "最长边", "1600 px")
    _select_edit_option(page, "输出格式", "PNG")
    _generate_preview(page, panel)
    _expect_format(panel, "PNG")
    _show_preview_page(page, panel, 1, 2)
    _expect_preview(page, panel, "orientation6-edited.png", 1600, 1067)
    assert not sessions
    assert page.locator(".upload-row").count() == 0
    source_digests = {
        hashlib.sha256(path.read_bytes()).hexdigest() for path in (fixtures["orientation6"], fixtures["transparent"])
    }
    _start_upload(page, panel, sessions)
    _wait_session_count(page, sessions, 2)
    payloads = [record["body"] for record in sessions]
    assert all(isinstance(payload, dict) for payload in payloads), payloads
    names = {"orientation6-edited.png", "transparent-edited.png"}
    assert {payload.get("filename") for payload in payloads} == names, payloads
    for payload in payloads:
        _assert_edited_payload(payload, payload["filename"], source_digests)
    by_name = {payload["filename"]: payload for payload in payloads}
    assert len({payload["sha256"] for payload in payloads}) == 2, payloads
    for name in ("orientation6-edited.png", "transparent-edited.png"):
        row = page.locator(".upload-row").filter(has_text=name)
        expect(row).to_be_visible()
        retry = row.get_by_role("button", name="重试上传", exact=True)
        expect(retry).to_be_enabled(timeout=90_000)
        count = len(sessions)
        retry.click()
        _wait_session_count(page, sessions, count + 1)
        body = sessions[-1]["body"]
        assert body["filename"] == name
        assert body["sha256"] == by_name[name]["sha256"]
        assert body["size"] == by_name[name]["size"]
        assert body["content_type"] == by_name[name]["content_type"]
    assert len(sessions) == 4, sessions
    page.screenshot(path=str(output / f"{prefix}-upload-retry.png"), full_page=True)
    assert not page_errors, page_errors


def verify_image_edit_only(web_url: str, desktop_url: str, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    fixtures = _image_edit_fixtures(output)
    checks = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="msedge", args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader"]
        )
        for client, base in (("web", web_url), ("windows-ui", desktop_url)):
            for width, height in ((1440, 900), (390, 844)):
                for appearance in ("light", "dark"):
                    page = browser.new_page(
                        viewport={"width": width, "height": height},
                        color_scheme=appearance,
                        reduced_motion="reduce",
                    )
                    try:
                        verify_image_edit_page(page, base, output, client, width, height, appearance, fixtures)
                    finally:
                        page.close()
                    checks.append(
                        {
                            "client": client,
                            "width": width,
                            "theme": appearance,
                            "check": "image edit preview, transparency, mirror, errors, same-bytes retry",
                            "status": "PASS",
                        }
                    )
                    print(client, width, appearance, "image edit PASS", flush=True)
        browser.close()
    (output / "results.json").write_text(
        json.dumps(
            {"data_source": "isolated API fixtures", "mode": "image edit only", "checks": checks},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def verify_project_library(browser: Browser, desktop_url: str, output: Path) -> None:
    page = browser.new_page(viewport={"width": 1180, "height": 660}, color_scheme="dark")
    projects = [
        {
            "id": f"p{i}",
            "name": f"{i:02} ReScene 长项目名称与验收记录",
            "owner_id": "u1",
            "effective_role": "owner",
            "asset_count": 0,
            "job_count": 0,
            "has_active_jobs": False,
            "cover": None,
            "latest_job": None,
        }
        for i in range(24)
    ]
    fixtures = {
        "/v1/auth/me": {"id": "u1", "email": "demo@example.test", "is_admin": True},
        "/v1/projects": projects,
        "/v1/workers/status": {"online": False, "workers": []},
        "/v1/notifications/count": {"unread": 0},
    }

    def api(route):
        path = urlsplit(route.request.url).path
        if path == "/v1/auth/login":
            respond_to_login(route)
        else:
            route.fulfill(json=fixtures.get(path, []))

    page.route("**/v1/**", api)
    sign_in(page, desktop_url)
    rows = page.locator(".project-gallery").get_by_role("button", name="ReScene 长项目名称与验收记录", exact=False)
    expect(rows).to_have_count(8)
    shortcuts = page.get_by_role("navigation", name="项目快捷列表").get_by_role("button")
    expect(shortcuts).to_have_count(6)
    expect(shortcuts.first).to_have_text(projects[0]["name"])
    expect(page.locator(".sidebar-account")).to_be_in_viewport(ratio=1)
    assert shortcuts.first.evaluate("""button => {
      const rail = button.closest('aside').getBoundingClientRect();
      const box = button.getBoundingClientRect();
      const text = document.createRange();
      text.selectNodeContents(button);
      const content = text.getBoundingClientRect();
      return box.right <= rail.right && content.right <= box.right + 0.5;
    }""")
    assert rows.evaluate_all("""items => items.every(button => {
      const bounds = button.getBoundingClientRect();
      const text = document.createRange();
      text.selectNodeContents(button);
      const content = text.getBoundingClientRect();
      return bounds.height >= 44 && content.top >= bounds.top && content.bottom <= bounds.bottom;
    })""")
    page.get_by_role("button", name="下一页", exact=True).click()
    expect(page.get_by_text("第 2 / 3 页", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name=projects[8]["name"], exact=True)).to_be_visible()
    page.screenshot(path=str(output / "windows-project-library.png"))
    page.close()


def verify_viewer(browser: Browser, web_url: str, output: Path, scene: Path) -> None:
    """Render a real SPZ after a mocked object URL expires."""
    page = browser.new_page(viewport={"width": 1280, "height": 790}, color_scheme="dark")
    project = {
        "id": "p1",
        "name": "结果验证",
        "owner_id": "u1",
        "effective_role": "owner",
        "asset_count": 0,
        "job_count": 1,
        "has_active_jobs": False,
        "cover": None,
    }
    job = {
        "id": "j1",
        "project_id": "p1",
        "profile": "balanced",
        "status": "SUCCEEDED",
        "progress": 1,
        "attempt": 1,
        "cancel_requested": False,
        "created_at": "2026-11-18T00:00:00Z",
        "updated_at": "2026-11-18T00:10:00Z",
        "reconstruction_id": "r1",
    }
    project["latest_job"] = job
    expired_requests = 0
    digest = "c0ffee12" * 8

    def api(route):
        path = urlsplit(route.request.url).path
        if path == "/v1/auth/login":
            respond_to_login(route)
            return
        if path.endswith("/manifest"):
            key = "fresh" if expired_requests else "expired"
            route.fulfill(
                json={
                    "reconstruction_id": "r1",
                    "artifacts": [
                        {"kind": kind, "url": f"https://preview.test/{key}.{kind}", "size": size, "sha256": digest}
                        for kind, size in (("spz", 2_000_000), ("ply", 200_000_000), ("metrics", 1100), ("report", 500))
                    ],
                }
            )
            return
        route.fulfill(
            json={
                "/v1/auth/me": {"id": "u1", "email": "demo@example.test", "is_admin": False},
                "/v1/projects": [project],
                "/v1/projects/p1": {
                    **project,
                    "asset_count": 0,
                    "job_count": 1,
                    "has_active_jobs": False,
                    "cover": None,
                    "latest_job": job,
                },
                "/v1/projects/p1/assets": {"items": [], "next_cursor": None},
                "/v1/projects/p1/jobs": {"items": [job], "next_cursor": None},
                "/v1/jobs/j1": job,
                "/v1/jobs/j1/logs": {"items": []},
                "/v1/workers/status": {"online": False, "workers": []},
                "/v1/notifications/count": {"unread": 0},
            }.get(path, [])
        )

    def objects(route):
        nonlocal expired_requests
        if route.request.url.endswith("expired.spz"):
            expired_requests += 1
            route.fulfill(status=403)
        else:
            route.fulfill(body=scene.read_bytes(), content_type="application/octet-stream")

    page.route("**/v1/**", api)
    page.route("https://preview.test/**", objects)
    sign_in(page, web_url)
    page.get_by_role("button", name=project["name"], exact=True).click()
    page.get_by_role("navigation", name="项目工作区").get_by_role("button", name="结果").click()
    page.get_by_role("button", name="均衡重建", exact=False).click()
    expect(page.get_by_role("heading", name="成果详情", exact=True)).to_be_visible()
    downloads_entry = page.get_by_role("button", name="下载与校验", exact=True)
    downloads_entry.click()
    downloads = page.get_by_role("region", name="产物下载")
    expect(downloads.get_by_role("link", name="METRICS 下载")).to_be_visible()
    expect(downloads.get_by_text("1.1 KiB", exact=True)).to_be_visible()
    expect(downloads.get_by_text(digest).first).to_be_hidden()
    assert downloads.locator(".artifact-list li").evaluate_all("""items => items.every((row, index) => {
      const box = row.getBoundingClientRect();
      const button = row.querySelector('a').getBoundingClientRect();
      const previous = items[index - 1]?.getBoundingClientRect();
      return button.top >= box.top && button.bottom <= box.bottom && (!previous || previous.bottom <= box.top);
    })""")
    downloads.screenshot(path=str(output / "desktop-result-layout.png"))
    page.get_by_role("button", name="← 返回成果", exact=True).click()
    page.get_by_role("button", name="打开三维场景", exact=True).click()
    dialog = page.get_by_role("dialog", name="场景查看器")
    expect(dialog.get_by_role("alert")).to_contain_text("过期", timeout=30_000)
    assert expired_requests > 0
    page.screenshot(path=str(output / "web-viewer-expired.png"))
    dialog.get_by_role("button", name="重试", exact=True).click()
    expect(dialog.locator(".viewer[data-rendered=true]")).to_be_visible(timeout=60_000)
    expect(dialog.get_by_role("link", name="下载 SPZ")).to_have_attribute("href", "https://preview.test/fresh.spz")
    page.screenshot(path=str(output / "web-viewer-recovered.png"))
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 790})
    downloads_entry.click()
    downloads.get_by_text("校验值（SHA-256）", exact=True).click()
    expect(downloads.get_by_text(digest).first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="← 返回成果", exact=True).click()
    page.get_by_role("button", name="打开三维场景", exact=True).click()
    sheet = page.get_by_role("dialog", name="场景查看器")
    expect(sheet).to_be_visible()
    grab = sheet.locator(".sheet-grab")
    expect(grab).to_be_visible()

    def sheet_offset() -> float:
        return sheet.evaluate("""dialog => {
          const transform = getComputedStyle(dialog).transform;
          return transform === 'none' ? 0 : new DOMMatrixReadOnly(transform).m42;
        }""")

    def wait_for_sheet_rest() -> None:
        page.wait_for_function("""() => {
          const dialog = document.querySelector('dialog.scene');
          if (!dialog || !dialog.open || (dialog.style.transform !== '' && dialog.style.transform !== 'none')) return false;
          const transform = getComputedStyle(dialog).transform;
          return transform === 'none' || Math.abs(new DOMMatrixReadOnly(transform).m42) < 0.01;
        }""")

    def drag_from(selector: str, distance: int, steps: int, delay: int) -> None:
        box = page.locator(selector).bounding_box()
        assert box
        x = box["x"] + box["width"] / 2
        y = box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        for step in range(1, steps + 1):
            page.mouse.move(x, y + distance * step / steps)
            page.wait_for_timeout(delay)
        page.mouse.up()

    wait_for_sheet_rest()
    grab_box = grab.bounding_box()
    assert grab_box and grab_box["height"] >= 44
    assert sheet.evaluate("""dialog => {
      const box = dialog.getBoundingClientRect();
      return getComputedStyle(dialog).position === 'fixed'
        && Math.abs(box.bottom - innerHeight) <= 1 && box.width === innerWidth;
    }""")
    page.screenshot(path=str(output / "web-viewer-sheet.png"))
    drag_from("dialog.scene .sheet-grab", 40, 8, 40)
    wait_for_sheet_rest()
    assert abs(sheet_offset()) < 0.5
    assert sheet.evaluate("dialog => dialog.open")
    drag_from("dialog.scene .scene-panel", 120, 6, 30)
    page.wait_for_timeout(300)
    assert abs(sheet_offset()) < 0.5
    assert sheet.evaluate("dialog => dialog.open")
    box = grab.bounding_box()
    assert box
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 5):
        page.mouse.move(x, y + 60 * step)
        page.wait_for_timeout(30)
    # Time the dismissal inside the page: headless WebGL starves requestAnimationFrame, so
    # rAF-polled waits measure the harness, not the sheet. A MutationObserver does not.
    sheet.evaluate("""dialog => {
      window.__flingReleasedAt = undefined;
      window.__flingClosedAt = undefined;
      dialog.addEventListener('pointerup', () => { window.__flingReleasedAt = performance.now(); }, { capture: true, once: true });
      const observer = new MutationObserver(() => {
        if (document.querySelector('dialog.scene')) return;
        window.__flingClosedAt = performance.now();
        observer.disconnect();
      });
      observer.observe(document.body, { childList: true, subtree: true });
    }""")
    page.mouse.up()
    page.wait_for_function("() => window.__flingClosedAt !== undefined", polling=100, timeout=15_000)
    elapsed = page.evaluate("window.__flingClosedAt - window.__flingReleasedAt")
    assert elapsed < 1_000, f"fling took {elapsed:.0f}ms to dismiss the viewer sheet"
    page.close()


def verify(web_url: str, desktop_url: str, output: Path, image: Path, scene: Path | None = None) -> None:
    output.mkdir(parents=True, exist_ok=True)
    project = {"id": "p1", "name": "厨房空间", "owner_id": "u1", "effective_role": "owner"}
    assets = [
        {"id": f"a{index}", "filename": f"厨房视角-{index:02}.jpg", "size": 890_000, "status": "READY"}
        for index in range(1, 7)
    ]
    assets.append(
        {"id": "pending", "filename": "正在上传的长文件名-厨房侧面.jpg", "size": 950_000, "status": "UPLOADING"}
    )
    base_job = {
        "id": "fixture-job",
        "project_id": "p1",
        "profile": "balanced",
        "status": "QUEUED",
        "progress": 0,
        "current_stage": "queued",
        "attempt": 0,
        "cancel_requested": False,
        "created_at": "2026-11-18T05:00:00Z",
        "updated_at": "2026-11-18T05:00:00Z",
    }
    project.update(
        {
            "asset_count": 500,
            "job_count": 1,
            "has_active_jobs": True,
            "cover": assets[0],
            "latest_job": base_job,
        }
    )
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="msedge", args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader"]
        )
        verify_project_library(browser, desktop_url, output)
        results.append({"client": "windows-ui", "check": "paged long project names remain readable", "status": "PASS"})
        for client, base, widths in [
            ("web", web_url, [1440, 1024, 390, 320]),
            ("windows-ui", desktop_url, [1280, 960]),
        ]:
            for width in widths:
                for appearance in ("light", "dark"):
                    page = browser.new_page(viewport={"width": width, "height": 960}, color_scheme=appearance)
                    errors = []
                    posts = []
                    attempted_pages = []
                    jobs = [base_job.copy()]
                    page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))

                    def api(route, request, *, jobs=jobs, posts=posts, attempted_pages=attempted_pages):
                        url = urlsplit(route.request.url)
                        path = url.path
                        if path == "/v1/auth/login":
                            respond_to_login(route)
                        elif path.endswith("/events"):
                            route.fulfill(body="", content_type="text/event-stream")
                        elif path.endswith("/logs"):
                            route.fulfill(json={"items": []})
                        elif path == "/v1/asset-previews":
                            requested = dict.fromkeys(parse_qs(url.query).get("ids", []))
                            route.fulfill(
                                json={
                                    "items": [
                                        {
                                            "asset_id": asset_id,
                                            "url": "https://preview.test/fixture.jpg",
                                            "expires_at": "2099-01-01T00:00:00Z",
                                        }
                                        for asset_id in requested
                                    ]
                                }
                            )
                        elif path.endswith("/preview"):
                            route.fulfill(
                                json={"url": "https://preview.test/fixture.jpg", "expires_at": "2099-01-01T00:00:00Z"}
                            )
                        elif path == "/v1/projects/p1":
                            assert url.query == "view=summary", "Workspace requested the unbounded project detail"
                            route.fulfill(
                                json={
                                    **project,
                                    "asset_count": 500,
                                    "job_count": len(jobs),
                                    "has_active_jobs": True,
                                    "cover": assets[0],
                                    "latest_job": jobs[0],
                                }
                            )
                        elif path == "/v1/projects/p1/assets":
                            page_two = parse_qs(url.query).get("cursor") == ["page2"]
                            if page_two:
                                attempted_pages.append("a7")
                                if len(attempted_pages) == 1:
                                    route.fulfill(status=503, json={"detail": "分页暂时不可用"})
                                    return
                            items = [{**assets[0], "id": "a7", "filename": "厨房视角-07.jpg"}] if page_two else assets
                            route.fulfill(json={"items": items, "next_cursor": None if page_two else "page2"})
                        elif path == "/v1/projects/p1/jobs" and route.request.method == "POST":
                            posts.append((route.request.headers.get("idempotency-key"), route.request.post_data_json))
                            if len(posts) == 1:
                                route.fulfill(status=503, json={"detail": "创建暂时不可用"})
                                return
                            job = {**base_job, "id": "new-job", "profile": posts[-1][1]["profile"]}
                            jobs.insert(0, job)
                            route.fulfill(status=201, json=job)
                        elif path == "/v1/projects/p1/jobs":
                            route.fulfill(json={"items": jobs, "next_cursor": None})
                        elif path in {f"/v1/jobs/{item['id']}" for item in jobs}:
                            route.fulfill(json=next(item for item in jobs if path.endswith(f"/{item['id']}")))
                        else:
                            route.fulfill(
                                json={
                                    "/v1/auth/me": {"id": "u1", "email": "demo@example.test", "is_admin": False},
                                    "/v1/projects": [project],
                                    "/v1/projects/p1/members": [
                                        {"user_id": "u1", "email": "demo@example.test", "role": "owner"}
                                    ],
                                    "/v1/workers/status": {"online": False, "workers": []},
                                    "/v1/notifications/count": {"unread": 0},
                                }.get(path, [])
                            )

                    page.route("**/v1/**", api)
                    page.route(
                        "https://preview.test/**",
                        lambda route: route.fulfill(body=image.read_bytes(), content_type="image/jpeg"),
                    )
                    sign_in(page, base)
                    page.screenshot(path=str(output / f"{client}-{width}-{appearance}-projects.png"), full_page=True)
                    shell = page.locator("main.shell")
                    if width <= 1024:
                        nav = page.get_by_role("navigation", name="主导航")
                        expect(nav).to_be_visible()
                        expect(shell).to_have_attribute("data-tabbar", "visible")
                        expect(nav.get_by_role("button")).to_have_count(3)
                        assert nav.evaluate("""element => {
                          const box = element.getBoundingClientRect();
                          const buttons = [...element.querySelectorAll('button')];
                          return Math.abs(box.bottom - innerHeight) <= 1 && box.height >= 48
                            && buttons.every(button => button.getBoundingClientRect().height >= 44);
                        }""")
                    page.get_by_role("button", name=project["name"], exact=True).click()
                    expect(page.get_by_role("heading", name=project["name"])).to_be_visible()
                    if width <= 1024:
                        expect(shell).to_have_attribute("data-tabbar", "hidden")
                        expect(page.get_by_role("navigation", name="主导航")).to_be_hidden()
                    panes = page.get_by_role("navigation", name="项目工作区")
                    expect(page.locator(".upload-panel")).to_have_count(1)
                    expect(page.locator(".task-detail, .result-panel")).to_have_count(0)
                    panes.get_by_role("button", name="任务", exact=True).click()
                    page.get_by_role("button", name="均衡重建", exact=False).click()
                    expect(page.get_by_role("heading", name="任务详情", exact=True)).to_be_visible()
                    expect(page.locator(".upload-panel, .route-panel, .result-panel")).to_have_count(0)
                    page.get_by_role("button", name="← 返回任务", exact=True).click()
                    panes.get_by_role("button", name="结果", exact=True).click()
                    expect(page.get_by_text("本页暂无重建结果", exact=False)).to_be_visible()
                    expect(page.locator(".upload-panel, .route-panel, .task-detail")).to_have_count(0)
                    panes.get_by_role("button", name="素材", exact=True).click()
                    expect(page.locator(".upload-panel")).to_have_count(1)
                    expect(page.locator(".task-detail, .result-panel")).to_have_count(0)
                    if width >= 1280 and appearance == "light":
                        verify_media_selection(page, output, client)
                        results.append(
                            {"client": client, "check": "format, blur, duplicate preflight", "status": "PASS"}
                        )
                    start = page.get_by_role("button", name="开始重建", exact=True)
                    expect(start).to_have_count(0)
                    expect(page.get_by_role("checkbox", name="正在上传", exact=False)).to_be_disabled()
                    page.get_by_role("button", name="全选本页图片", exact=True).click()
                    action_bar = page.locator(".material-actions")
                    config = action_bar.get_by_role("button", name="配置重建", exact=True)
                    expect(config).to_be_enabled()
                    expect(action_bar).to_contain_text("已选 6 个")
                    first_asset = page.get_by_role("checkbox", name="厨房视角-01.jpg", exact=False)
                    first_asset.uncheck()
                    expect(action_bar).to_contain_text("已选 5 个")
                    config.click()
                    expect(page.get_by_role("heading", name="配置重建", exact=True)).to_be_focused()
                    expect(panes).to_have_count(0)
                    expect(page.locator(".upload-panel")).to_have_count(0)
                    expect(page.get_by_text("计算节点离线", exact=False)).to_be_visible()
                    quality = page.get_by_role("button", name="精细重建", exact=False)
                    quality.click()
                    expect(quality).to_have_attribute("aria-pressed", "true")
                    assert page.locator(".profiles button").evaluate_all("""items => items.every((button, index) => {
                      const box = button.getBoundingClientRect();
                      return box.height >= 44 && items.slice(index + 1).every(other => {
                        const next = other.getBoundingClientRect();
                        return box.right <= next.left || next.right <= box.left
                          || box.bottom <= next.top || next.bottom <= box.top;
                      });
                    })""")
                    page.screenshot(path=str(output / f"{client}-{width}-{appearance}-configure.png"))
                    page.get_by_role("button", name="返回素材", exact=True).click()
                    expect(action_bar).to_contain_text("已选 5 个")
                    assert not posts
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    expect(page.locator("html")).to_have_attribute("data-theme", appearance)
                    if width <= 390:
                        page.evaluate("window.scrollTo(0, 0)")
                        expect(action_bar.get_by_role("button")).to_have_count(1)
                        assert action_bar.evaluate(
                            """element => Math.abs(element.getBoundingClientRect().bottom - innerHeight) <= 1"""
                        ), action_bar.evaluate("""element => ({
                            bottom: element.getBoundingClientRect().bottom,
                            top: element.getBoundingClientRect().top,
                            height: element.getBoundingClientRect().height,
                            innerHeight,
                            position: getComputedStyle(element).position,
                            gridStyle: element.parentElement.getAttribute('style'),
                            tabbar: document.querySelector('main.shell').dataset.tabbar,
                        })""")
                        page.screenshot(path=str(output / f"{client}-{width}-{appearance}-workspace.png"))
                        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                        last_asset = page.locator(".asset-row").last.bounding_box()
                        pager = page.get_by_role("navigation", name="素材分页").bounding_box()
                        bar = action_bar.bounding_box()
                        top = page.locator(".topbar").bounding_box()
                        assert last_asset and pager and bar and top
                        assert last_asset["y"] >= top["y"] + top["height"]
                        assert pager["y"] + pager["height"] < bar["y"]
                        page.screenshot(path=str(output / f"{client}-{width}-{appearance}-workspace-end.png"))
                    else:
                        page.screenshot(
                            path=str(output / f"{client}-{width}-{appearance}-workspace.png"), full_page=True
                        )
                    if width >= 1280:
                        page.get_by_role("button", name="设置", exact=True).click()
                        page.get_by_role("button", name="外观", exact=True).click()
                        opposite = "dark" if appearance == "light" else "light"
                        label = "深色" if opposite == "dark" else "浅色"
                        page.locator(".appearance-mode").filter(
                            has=page.get_by_role("radio", name=label, exact=True)
                        ).click()
                        expect(page.locator("html")).to_have_attribute("data-theme", opposite)
                        page.get_by_role("button", name="返回项目", exact=True).click()
                        expect(action_bar).to_contain_text("已选 5 个")
                    asset_pages = page.get_by_role("navigation", name="素材分页")
                    asset_pages.get_by_role("button", name="下一页").click()
                    expect(page.get_by_role("alert").filter(has_text="无法加载第 2 页")).to_be_visible()
                    expect(asset_pages.get_by_text("第 1 页", exact=True)).to_be_visible()
                    expect(first_asset).to_be_visible()
                    page.get_by_role("button", name="重试翻页", exact=True).click()
                    additional = page.get_by_role("checkbox", name="厨房视角-07.jpg", exact=False)
                    expect(additional).to_be_visible()
                    expect(asset_pages.get_by_text("第 2 页", exact=True)).to_be_visible()
                    additional.check()
                    asset_pages.get_by_role("button", name="上一页").click()
                    expect(page.get_by_role("checkbox", name="厨房视角-02.jpg", exact=False)).to_be_checked()
                    config.click()
                    expect(quality).to_have_attribute("aria-pressed", "true")
                    assert not posts
                    start.click()
                    expect(page.get_by_text("创建暂时不可用", exact=False)).to_be_visible()
                    assert len(posts) == 1
                    start.evaluate("el => { el.click(); el.click(); }")
                    expect(page.get_by_role("heading", name="任务详情", exact=True)).to_be_visible()
                    assert len(posts) == 2 and posts[0][0] and posts[0] == posts[1], posts
                    assert posts[0][1]["profile"] == "quality", posts
                    assert set(posts[0][1]["asset_ids"]) == {f"a{index}" for index in range(2, 8)}, posts
                    expect(page.locator(".job-state")).to_have_text("排队中")
                    page.screenshot(path=str(output / f"{client}-{width}-{appearance}-offline-queue.png"))
                    page.get_by_role("button", name="← 返回任务", exact=True).click()
                    expect(start).to_have_count(0)
                    expect(panes.get_by_role("button", name="任务", exact=True)).to_have_attribute(
                        "aria-pressed", "true"
                    )
                    assert not errors, errors
                    results.append({"client": client, "width": width, "theme": appearance, "status": "PASS"})
                    print(client, width, appearance, "PASS", flush=True)
                    page.close()
        if scene:
            verify_viewer(browser, web_url, output, scene)
            results.append({"client": "web", "check": "expired SPZ link refreshed and rendered", "status": "PASS"})
            print("web Viewer refresh PASS", flush=True)
        browser.close()
    (output / "results.json").write_text(
        json.dumps({"data_source": "isolated API fixtures", "checks": results}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web-url", default="http://localhost:4310")
    parser.add_argument("--desktop-url", default="http://localhost:4311")
    parser.add_argument("--output", type=Path, default=Path(".cache/ui-review-0.4.0"))
    parser.add_argument("--image", type=Path)
    parser.add_argument("--scene", type=Path, help="Optional local SPZ fixture for the Viewer recovery check")
    parser.add_argument(
        "--image-edit-only",
        action="store_true",
        help="Only run the local image edit acceptance flow (no --image needed)",
    )
    args = parser.parse_args()
    if args.image_edit_only:
        verify_image_edit_only(args.web_url, args.desktop_url, args.output)
    else:
        if args.image is None:
            parser.error("--image is required unless --image-edit-only is used")
        verify(args.web_url, args.desktop_url, args.output, args.image, args.scene)
