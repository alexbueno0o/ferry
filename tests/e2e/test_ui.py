"""Ferry in a real browser: the flow a migration lead follows, from the overview to a finished run."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import Session

pytestmark = pytest.mark.e2e
LEAD = "lena@ferry.dev"


def test_sign_in_lands_on_the_overview(ui: Session) -> None:
    page = ui.sign_in(LEAD)
    expect(page).to_have_url(re.compile(r"/ferry$"))
    expect(page.get_by_role("link", name="Harbor legacy").first).to_be_visible()
    expect(page.get_by_text("Harbor onto the new model").first).to_be_visible()


def test_the_capture_picker(ui: Session) -> None:
    page = ui.sign_in(LEAD)
    page.get_by_role("link", name="Harbor legacy").first.click()
    page.get_by_role("link", name="Capture again").click()
    count = page.locator("[data-picker-count]")
    expect(count).to_have_text("6 selected")
    page.locator("[data-picker-all]").uncheck()
    expect(count).to_have_text("0 selected")
    page.locator("[data-picker-filter]").fill("port")
    expect(page.locator("[data-picker] li:visible")).to_have_count(1)
    page.locator("[data-picker-all]").check()
    expect(count).to_have_text("1 selected")
    page.get_by_role("button", name="Read the structure").click()
    expect(page.get_by_text(re.compile(r"1 tables, \d+ columns"))).to_be_visible()


def test_mapping_a_column_swaps_only_its_row(ui: Session) -> None:
    page = ui.sign_in(LEAD)
    page.get_by_role("link", name="Harbor onto the new model").first.click()
    page.get_by_role("link", name=re.compile(r"2 · Columns")).click()
    page.get_by_role("link", name=re.compile("^invoices")).click()
    row = page.locator("tr", has=page.get_by_text("currency", exact=True))
    constant = row.get_by_label("Constant value")
    expect(constant).to_have_value("EUR")
    constant.fill("USD")
    constant.dispatch_event("change")
    expect(page.locator("tr", has=page.get_by_text("currency", exact=True)).get_by_label("Constant value")).to_have_value("USD")
    expect(page.get_by_text("Always USD")).to_be_visible()


def test_run_and_watch_it_finish(ui: Session) -> None:
    page = ui.sign_in(LEAD)
    page.get_by_role("link", name="Harbor one-to-one copy").first.click()
    page.get_by_role("link", name="4 · Run").click()
    page.get_by_role("button", name="Start the run").click()
    dialog = page.locator("dialog#confirm")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Continue").click()
    expect(page).to_have_url(re.compile(r"/ferry/runs/\d+"))
    expect(page.locator(".status, .pill").filter(has_text=re.compile("^done$", re.I)).first).to_be_visible(timeout=30_000)
    expect(page.get_by_text(re.compile("Finished: 6 tables"))).to_be_visible()


def test_health_report_filters(ui: Session) -> None:
    page = ui.sign_in(LEAD)
    page.get_by_role("link", name="Harbor legacy").first.click()
    page.get_by_role("link", name=re.compile("Last health check")).click()
    expect(page.get_by_text("Dates kept as text").first).to_be_visible()
    page.get_by_role("link", name=re.compile("Notes$")).click()
    expect(page.get_by_text("Dates kept as text")).to_have_count(0)
    expect(page.get_by_text("Yes/No kept as -1 and 0").first).to_be_visible()
    page.get_by_role("button", name="Accept").first.click()
    expect(page.get_by_role("button", name="Undo").first).to_be_visible()


def test_phone_layout_has_no_sideways_scroll(phone: Session) -> None:
    page = phone.sign_in(LEAD)
    for path in ("/ferry", "/ferry/doctor"):
        phone.go(path)
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= 390, f"{path} is {width} px wide"
