"""Serves the Ferry demo on a free port and gives each test a fresh browser page."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from playwright.sync_api import Browser, Page, sync_playwright

from tests.conftest import PASSWORD, Kit


@pytest.fixture(scope="session")
def base_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    kit = Kit(tmp_path_factory.mktemp("e2e"))
    server = uvicorn.Server(uvicorn.Config(kit.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)
    kit.engine.dispose()


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


class Session:
    def __init__(self, page: Page, base_url: str) -> None:
        self.page = page
        self.base_url = base_url
        page.set_default_timeout(8000)
        self.errors: list[str] = []
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.errors.append(str(e)))

    def go(self, path: str) -> Page:
        self.page.goto(self.base_url + path)
        return self.page

    def sign_in(self, email: str) -> Page:
        page = self.go("/login")
        page.fill("#email", email)
        page.fill("#password", PASSWORD)
        page.click("button[type=submit]")
        page.wait_for_load_state()
        return page


@pytest.fixture(params=[{"width": 1440, "height": 900}])
def ui(browser: Browser, base_url: str, request: pytest.FixtureRequest) -> Iterator[Session]:
    context = browser.new_context(viewport=request.param)
    session = Session(context.new_page(), base_url)
    yield session
    context.close()
    assert session.errors == [], "the browser reported errors"


@pytest.fixture
def phone(browser: Browser, base_url: str) -> Iterator[Session]:
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    session = Session(context.new_page(), base_url)
    yield session
    context.close()
    assert session.errors == [], "the browser reported errors"
