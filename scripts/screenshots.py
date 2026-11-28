"""Takes the README screenshots and the demo GIF from a fresh demo.

python scripts/screenshots.py
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from PIL import Image
from playwright.sync_api import Browser, Page, sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "img"
PASSWORD = "keel-demo-2026"
LEAD = "lena@ferry.dev"


def serve(folder: Path) -> str:
    os.environ["FERRY_DATA"] = str(folder / "data")
    from keel.db import connect
    from keel.installer import Installer
    from keel.registry import Registry
    from keel.settings import Settings
    from keel.web.app import create_app, load_apps

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    settings = Settings(
        database_url=f"sqlite:///{folder / 'ferry.db'}", apps="ferry", company="Ferry", demo=True, base_url=f"http://127.0.0.1:{port}"
    )
    registry = Registry(load_apps(settings))
    Installer(connect(settings.database_url), registry).apply(demo=True)
    server = uvicorn.Server(uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return settings.base_url


def save(page: Page, name: str, full: bool = False) -> None:
    path = OUT / f"{name}.png"
    page.wait_for_timeout(400)
    page.screenshot(path=path, full_page=full)
    image = Image.open(path).convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    image.save(path, optimize=True)
    print(f"  {path.name}  {path.stat().st_size // 1024} KB")


def sign_in(page: Page, base: str, email: str) -> None:
    page.goto(f"{base}/login")
    page.fill("#email", email)
    page.fill("#password", PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_url(f"{base}/ferry")


def stills(base: str, browser: Browser) -> None:
    page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
    page.goto(f"{base}/login")
    save(page, "sign-in")
    sign_in(page, base, LEAD)
    save(page, "overview")
    page.get_by_role("link", name="Harbor legacy").first.click()
    save(page, "explorer")
    page.get_by_role("link", name="Last health check").click()
    save(page, "health")
    page.goto(f"{base}/ferry")
    page.get_by_role("link", name="Harbor onto the new model").first.click()
    save(page, "plan")
    page.get_by_role("link", name="2 · Columns").click()
    page.get_by_role("link", name="invoices").click()
    save(page, "columns")
    page.get_by_role("link", name="3 · Order").click()
    save(page, "order")
    page.goto(f"{base}/ferry/runs/1")
    save(page, "run")
    page.goto(f"{base}/ferry/doctor")
    save(page, "doctor")
    page.close()
    phone = browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    sign_in(phone, base, LEAD)
    save(phone, "phone")
    phone.close()


def gif(base: str, browser: Browser, folder: Path) -> None:
    context = browser.new_context(
        viewport={"width": 1280, "height": 760}, record_video_dir=str(folder), record_video_size={"width": 1280, "height": 760}
    )
    page = context.new_page()
    page.goto(f"{base}/login")
    page.wait_for_timeout(500)
    page.click(f"[data-demo='{LEAD}']")
    page.wait_for_timeout(400)
    page.click("button[type=submit]")
    page.wait_for_timeout(900)
    page.get_by_role("link", name="Harbor onto the new model").first.click()
    page.wait_for_timeout(900)
    page.get_by_role("link", name="2 · Columns").click()
    page.wait_for_timeout(500)
    page.get_by_role("link", name="voyages").click()
    page.wait_for_timeout(1200)
    page.get_by_role("link", name="invoices").click()
    page.wait_for_timeout(700)
    constant = page.get_by_label("Constant value")
    constant.click()
    constant.fill("")
    constant.type("USD", delay=140)
    constant.press("Tab")
    page.wait_for_timeout(900)
    page.get_by_role("link", name="3 · Order").click()
    page.wait_for_timeout(1300)
    page.get_by_role("link", name="4 · Run").click()
    page.wait_for_timeout(1200)
    page.get_by_role("button", name="Start the run").click()
    page.wait_for_timeout(500)
    page.locator("dialog#confirm").get_by_role("button", name="Continue").click()
    page.wait_for_timeout(5000)
    video = page.video.path()  # type: ignore[union-attr]
    context.close()
    target = OUT / "demo.gif"
    palette = "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vf", palette, str(target)], check=True)
    print(f"  {target.name}  {target.stat().st_size // 1024} KB")


def cover(browser: Browser) -> None:
    import keel

    fonts = (Path(keel.__file__).parent / "web" / "static" / "fonts").as_uri()
    source = Path(__file__).parent / "cover.html"
    filled = source.with_name(".cover.html")
    filled.write_text(source.read_text().replace("FONTS", fonts))
    page = browser.new_page(viewport={"width": 1600, "height": 820}, device_scale_factor=1.5)
    page.goto(filled.as_uri())
    page.wait_for_load_state("networkidle")
    path = OUT / "cover.jpg"
    page.screenshot(path=path, type="jpeg", quality=88)
    print(f"  {path.name}  {path.stat().st_size // 1024} KB")
    page.close()
    filled.unlink()


def main(only: str = "") -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp())
    try:
        base = serve(folder)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            if only in ("", "stills"):
                stills(base, browser)
            if only in ("", "cover") and (Path(__file__).parent / "cover.html").exists():
                cover(browser)
            if only in ("", "gif"):
                gif(base, browser, folder)
            browser.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    import sys

    main(sys.argv[1] if len(sys.argv) > 1 else "")
