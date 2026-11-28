"""Ferry through the browser's eyes: every screen, the permissions behind them and a run started from a page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.conftest import Kit, post, wait_for_runs

LEAD, ANALYST, VIEWER = "lena@ferry.dev", "omar@ferry.dev", "vera@ferry.dev"


def test_signing_in_shows_the_demo_people(kit: Kit) -> None:
    page = kit.client().get("/login").text
    for email in ("ada@ferry.dev", LEAD, ANALYST, VIEWER):
        assert email in page
    assert "keel@" not in page


@pytest.mark.parametrize("email", [LEAD, ANALYST, VIEWER])
def test_every_screen_opens(kit: Kit, email: str) -> None:
    client = kit.client(email)
    legacy, plan = kit.id_of("fy_databases", "Harbor legacy"), kit.id_of("fy_plans", "Harbor onto the new model")
    audit, run = kit.one("select max(id) from fy_audits"), kit.one("select max(id) from fy_runs")
    pages = [
        "/ferry",
        f"/ferry/databases/{legacy}",
        f"/ferry/audits/{audit}",
        f"/ferry/runs/{run}",
        f"/ferry/runs/{run}/live",
        f"/ferry/runs/{run}/log.txt",
        "/ferry/doctor",
        f"/ferry/plans/{plan}",
        f"/ferry/plans/{plan}?tab=columns",
        f"/ferry/plans/{plan}?tab=order",
        f"/ferry/plans/{plan}?tab=run",
        f"/ferry/plans/{plan}/script.sql",
        "/t/fy_databases",
        "/t/fy_tables",
        "/t/fy_findings",
        "/t/fy_runs",
    ]
    for url in pages:
        response = client.get(url)
        assert response.status_code == 200, (url, response.status_code)


def test_overview_tells_where_things_stand(kit: Kit) -> None:
    page = kit.client(LEAD).get("/ferry").text
    for text in ("Harbor legacy", "Harbor onto the new model", "Harbor one-to-one copy", "Connect", "Move"):
        assert text in page


def test_the_explorer_draws_the_relations(kit: Kit) -> None:
    page = kit.client(LEAD).get(f"/ferry/databases/{kit.id_of('fy_databases', 'Harbor legacy')}").text
    assert "<svg" in page and "Customers" in page and "Container Code" in page


def test_lead_only_screens(kit: Kit) -> None:
    legacy = kit.id_of("fy_databases", "Harbor legacy")
    for email, expected in ((LEAD, 200), (VIEWER, 403)):
        client = kit.client(email)
        assert client.get(f"/ferry/databases/{legacy}/capture").status_code == expected
        assert client.get("/ferry/plans/new").status_code == expected
        assert client.get(f"/ferry/databases/{legacy}/audit").status_code == expected


def test_capture_from_the_page(kit: Kit) -> None:
    client = kit.client(LEAD)
    legacy = kit.id_of("fy_databases", "Harbor legacy")
    assert "Choose at least one table" in client.get(post(client, f"/ferry/databases/{legacy}/capture").headers["location"]).text
    response = post(client, f"/ferry/databases/{legacy}/capture", {"table": ["Ports", "Customers"]})
    assert response.status_code == 303 and response.headers["location"] == f"/ferry/databases/{legacy}"
    assert "2 tables" in client.get(response.headers["location"]).text
    assert post(kit.client(VIEWER), f"/ferry/databases/{legacy}/capture", {"every": "1"}).status_code == 403


def test_health_check_from_the_page_and_accepting_a_finding(kit: Kit) -> None:
    client = kit.client(LEAD)
    legacy = kit.id_of("fy_databases", "Harbor legacy")
    response = post(client, f"/ferry/databases/{legacy}/audit", {"data": "1", "target": "postgresql"})
    audit = int(response.headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/ferry/audits/{audit}").text
    assert "Dates kept as text" in page and "Circular relations" in page
    assert "Dates kept as text" not in client.get(f"/ferry/audits/{audit}?category=naming").text
    finding = kit.one("select id from fy_findings where audit_id = :a and column_name = 'Date' and category = 'naming'", a=audit)
    assert post(client, f"/ferry/findings/{finding}/accept").status_code == 200
    assert kit.one("select accepted from fy_findings where id = :i", i=finding) in (True, 1)
    assert post(kit.client(VIEWER), f"/ferry/findings/{finding}/accept").status_code == 403


def test_new_plan_needs_captured_databases(kit: Kit) -> None:
    client = kit.client(LEAD)
    data = {
        "name": "Mirror again",
        "source_id": kit.id_of("fy_databases", "Harbor mirror"),
        "target_id": kit.id_of("fy_databases", "Harbor model"),
        "mode": "existing",
    }
    response = post(client, "/ferry/plans/new", data)
    assert response.status_code == 422 and "Capture the structure of Harbor mirror first" in response.text
    assert kit.one("select count(*) from fy_plans where name = 'Mirror again'") == 0
    same = post(client, "/ferry/plans/new", {**data, "source_id": data["target_id"]})
    assert same.status_code == 422


def test_create_and_edit_a_plan(kit: Kit) -> None:
    client = kit.client(LEAD)
    data = {
        "name": "Legacy to model, take two",
        "source_id": kit.id_of("fy_databases", "Harbor legacy"),
        "target_id": kit.id_of("fy_databases", "Harbor model"),
        "mode": "existing",
    }
    response = post(client, "/ferry/plans/new", data)
    assert response.status_code == 303
    plan = int(response.headers["location"].rsplit("/", 1)[1])
    assert "5 of 6 tables matched" in client.get(response.headers["location"]).text
    cargo = kit.plan_table(plan, "Cargo")
    items = kit.one("select id from fy_tables where name = 'cargo_items'")
    assert post(client, f"/ferry/plans/{plan}/tables/{cargo}", {"target_table_id": items, "action": "copy"}).status_code == 303
    assert kit.one("select count(*) from fy_plan_columns where plan_table_id = :p and source_column_id is not null", p=cargo) >= 5
    currency = kit.plan_column(plan, "currency")
    piece = post(client, f"/ferry/plans/{plan}/columns/{currency}", {"action": "constant", "constant": "USD"})
    assert piece.status_code == 200 and "USD" in piece.text and "<html" not in piece.text
    page = client.get(f"/ferry/plans/{plan}?tab=columns&table={cargo}").text
    assert "container_code" in page
    assert post(client, f"/ferry/plans/{plan}/order", {"table": cargo, "direction": "up"}).status_code == 303
    assert post(client, f"/ferry/plans/{plan}/order", {"recalculate": "1"}).status_code == 303
    assert post(kit.client(ANALYST), f"/ferry/plans/{plan}/columns/{currency}", {"constant": "GBP"}).status_code == 200
    assert post(kit.client(VIEWER), f"/ferry/plans/{plan}/columns/{currency}", {"constant": "JPY"}).status_code == 403


def test_script_and_package_downloads(kit: Kit) -> None:
    client = kit.client(LEAD)
    plan = kit.id_of("fy_plans", "Harbor one-to-one copy")
    sql = client.get(f"/ferry/plans/{plan}/script.sql?engine=sqlserver")
    assert sql.status_code == 200 and "NVARCHAR" in sql.text and "attachment" in sql.headers["content-disposition"]
    package = client.get(f"/ferry/plans/{plan}/package.zip")
    assert package.status_code == 200 and package.content[:2] == b"PK"


def test_analysts_prepare_but_do_not_run(kit: Kit) -> None:
    plan = kit.id_of("fy_plans", "Harbor one-to-one copy")
    assert post(kit.client(ANALYST), f"/ferry/plans/{plan}/run").status_code == 403


def test_run_from_the_page(kit: Kit) -> None:
    client = kit.client(LEAD)
    plan = kit.id_of("fy_plans", "Harbor one-to-one copy")
    response = post(client, f"/ferry/plans/{plan}/run", headers={"user-agent": "pytest-browser"})
    assert response.status_code == 303
    run = int(re.search(r"/ferry/runs/(\d+)", response.headers["location"]).group(1))  # type: ignore[union-attr]
    wait_for_runs()
    assert kit.one("select status from fy_runs where id = :r", r=run) == "done"
    assert kit.one("select rows_written from fy_runs where id = :r", r=run) > 10_000
    live = client.get(f"/ferry/runs/{run}/live").text
    assert "Cargo" in live and "hx-trigger" not in live, "a finished run stops polling"
    log = client.get(f"/ferry/runs/{run}/log.txt").text
    assert log.count("Started by: Lena Lead <lena@ferry.dev>") == 1 and "pytest-browser" in log and "Finished" in log


def test_stopping_a_run(kit: Kit) -> None:
    from ferry import runs

    client = kit.client(LEAD)
    plan = kit.id_of("fy_plans", "Harbor one-to-one copy")
    runs.stop(10_000)
    with kit.engine.begin() as conn:
        conn.execute(kit.registry.tables["fy_plans"].update().values(status="draft"))
    response = post(client, f"/ferry/plans/{plan}/run")
    run = int(response.headers["location"].rsplit("/", 1)[1])
    post(client, f"/ferry/runs/{run}/stop")
    wait_for_runs()
    assert kit.one("select status from fy_runs where id = :r", r=run) in ("stopped", "done")
    assert kit.one("select stop_requested from fy_runs where id = :r", r=run) in (True, 1)


def test_requirements_page(kit: Kit) -> None:
    page = kit.client(LEAD).get("/ferry/doctor").text
    assert "Python 3.12 or newer" in page and "Access ODBC driver" in page and "pip install pyodbc" in page


def test_file_browser_stays_inside_its_roots(kit: Kit, tmp_path: Path) -> None:
    client = kit.client(LEAD)
    mirror = kit.id_of("fy_databases", "Harbor mirror")
    root = Path(kit.one("select file_path from fy_databases where id = :i", i=mirror)).parent.parent
    listing = client.get(f"/ferry/files?database={mirror}&path={root / 'demo'}")
    assert listing.status_code == 200 and "harbor-legacy.db" in listing.text
    assert client.get(f"/ferry/files?database={mirror}&path=/etc").status_code == 403
    outside = tmp_path / "outside.db"
    outside.write_bytes(b"")
    assert post(client, "/ferry/files", {"database": mirror, "path": str(outside)}).status_code == 403
    inside = root / "demo" / "harbor-mirror.db"
    assert post(client, "/ferry/files", {"database": mirror, "path": str(inside)}).status_code == 303
    assert post(kit.client(VIEWER), "/ferry/files", {"database": mirror, "path": str(inside)}).status_code == 403


def test_passwords_are_never_shown(kit: Kit) -> None:
    client = kit.client(LEAD)
    legacy = kit.id_of("fy_databases", "Harbor legacy")
    assert post(client, f"/t/fy_databases/{legacy}/actions/password", {"password": "s3cret-pass"}).status_code in (200, 303)
    assert kit.one("select secret from fy_databases where id = :i", i=legacy) not in (None, "", "s3cret-pass")
    for url in (f"/t/fy_databases/{legacy}", "/t/fy_databases", f"/t/fy_databases/{legacy}/edit"):
        assert "s3cret-pass" not in client.get(url).text
