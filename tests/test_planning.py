"""Ferry's own data: capturing a database, health checks, plans built from it and runs."""

from __future__ import annotations

import io
import json
import shutil
import zipfile
from pathlib import Path

import pytest
import sqlalchemy as sa

from ferry import health, package, planning, store
from ferry.demo import Recorder
from ferry.engine.connect import Target, open_engine
from ferry.engine.move import Migration
from tests.conftest import Kit, raw


@pytest.fixture
def copy_of_legacy(kit: Kit, legacy: Path, tmp_path: Path) -> int:
    path = tmp_path / "copy.db"
    shutil.copy(legacy, path)
    with kit.engine.begin() as conn:
        t = kit.registry.tables["fy_databases"]
        database_id = int(
            conn.execute(
                t.insert().values(name=f"Copy {tmp_path.name}", engine="sqlite", file_path=str(path), naming="pascal", **store.stamp(None))
            ).inserted_primary_key[0]
        )
        store.capture(conn, kit.registry, database_id, None)
    return database_id


def test_the_demo_captured_both_sides(kit: Kit) -> None:
    assert kit.one("select table_count from fy_databases where name = 'Harbor legacy'") == 6
    assert (
        kit.one(
            "select count(*) from fy_relations r join fy_tables t on t.id = r.table_id where t.name = 'Invoices' and r.enforced = :f",
            f=False,
        )
        == 1
    )
    assert (
        kit.one(
            "select count(*) from fy_columns c join fy_tables t on t.id = c.table_id where t.name = 'Cargo' and c.name = 'Container Code'"
        )
        == 1
    )


def test_recapture_keeps_ids_and_hand_corrections(kit: Kit, copy_of_legacy: int) -> None:
    db = copy_of_legacy
    column = kit.one(
        "select c.id from fy_columns c join fy_tables t on t.id = c.table_id where t.database_id = :d and c.name = 'Built'", d=db
    )
    with kit.engine.begin() as conn:
        conn.execute(sa.text("update fy_columns set data_type = 'date' where id = :i"), {"i": column})
        path = Path(store.row(conn, kit.registry.tables["fy_databases"], db).file_path)
    with raw(path) as legacy_file:
        legacy_file.execute("create table Berths (IDBerths integer primary key, Name text)")
        legacy_file.execute("drop table Cargo")
    with kit.engine.begin() as conn:
        summary = store.capture(conn, kit.registry, db, None)
    assert summary["added"] == 1 and summary["removed"] == 1
    assert kit.one("select data_type from fy_columns where id = :i", i=column) == "date"
    assert kit.one("select archived from fy_tables where database_id = :d and name = 'Cargo'", d=db) in (True, 1)
    assert kit.one("select count(*) from fy_captures where database_id = :d", d=db) == 2


def test_partial_capture_only_touches_what_was_chosen(kit: Kit, copy_of_legacy: int) -> None:
    with kit.engine.begin() as conn:
        summary = store.capture(conn, kit.registry, copy_of_legacy, None, only=["Ports"])
    assert summary["tables"] == 1 and summary["removed"] == 0
    assert kit.one("select table_count from fy_databases where id = :d", d=copy_of_legacy) == 6


def test_health_report_finds_the_known_flaws(kit: Kit) -> None:
    audit = kit.one("select max(a.id) from fy_audits a join fy_databases d on d.id = a.database_id where d.name = 'Harbor legacy'")
    with kit.engine.connect() as conn:
        found = conn.execute(
            sa.text("select category, table_name, column_name, message from fy_findings where audit_id = :a"), {"a": audit}
        ).all()
    text = " | ".join(f"{c} {t} {col} {m}" for c, t, col, m in found)
    for expected in (
        "IMport_Date Column name breaks the pascal convention at IMport",
        "Container Code Column name has spaces",
        "Date is an SQL reserved word",
        "Circular relations: Customers → Ports",
        "Hazardous Yes/No kept as -1",
        "Notes 189 of the first 1000 values look mis-encoded",
        "CreationDate Dates kept as text",
        "IMport_Date Dates kept as text; 10 of the first 1000",
        "1 row points to a Customers",
    ):
        assert expected in text, expected


def test_health_without_data_skips_profiling(kit: Kit, copy_of_legacy: int) -> None:
    with kit.engine.begin() as conn:
        audit = health.run(conn, kit.registry, copy_of_legacy, None, with_data=False)
        categories = set(conn.execute(sa.text("select distinct category from fy_findings where audit_id = :a"), {"a": audit}).scalars())
    assert "data" not in categories and "naming" in categories


def test_automatic_mapping_of_the_demo(kit: Kit) -> None:
    with kit.engine.connect() as conn:
        plan = planning.build(conn, kit.registry, kit.id_of("fy_plans", "Harbor onto the new model"))
    pairs = {tm.source: tm.target for tm in plan.tables}
    assert pairs == {
        "Customers": "customers",
        "Ports": "ports",
        "Invoices": "invoices",
        "Vessels": "vessels",
        "Voyages": "voyages",
        "Cargo": "cargo_items",
    }
    customers = {c.target: c.source for c in plan.table("customers").columns}
    assert customers == {
        "id": "IDCustomers",
        "name": "IDCustomers_Desc",
        "country": "Country",
        "is_vip": "VIPClient",
        "home_port_id": "IDPorts_Home",
        "created_on": "CreationDate",
    }
    assert {c.target: c.constant for c in plan.table("invoices").columns if c.source is None} == {"currency": "EUR"}
    assert [tm.source for tm in plan.tables][:3] == ["Customers", "Ports", "Invoices"]


def test_checks_rank_errors_first_and_explain_cycles(kit: Kit) -> None:
    with kit.engine.begin() as conn:
        plan_id = kit.id_of("fy_plans", "Harbor onto the new model")
        found = planning.checks(conn, kit.registry, plan_id)
        assert all(c.level != "error" for c in found)
        assert found[-1].level == "info" and "filled once every table is in" in found[-1].message
        pcs = kit.registry.tables["fy_plan_columns"]
        conn.execute(pcs.update().where(pcs.c.target_name == "currency").values(action="skip"))
        found = planning.checks(conn, kit.registry, plan_id)
        conn.execute(pcs.update().where(pcs.c.target_name == "currency").values(action="constant"))
    assert found[0].level == "error" and found[0].column == "currency"


def test_remap_after_choosing_another_target(kit: Kit) -> None:
    t = kit.registry.tables
    with kit.engine.begin() as conn:
        plan_id = kit.id_of("fy_plans", "Harbor onto the new model")
        pt = kit.plan_table(plan_id, "Ports")
        before = conn.execute(
            sa.select(sa.func.count()).select_from(t["fy_plan_columns"]).where(t["fy_plan_columns"].c.plan_table_id == pt)
        ).scalar()
        planning.remap(conn, kit.registry, pt, None)
        after = conn.execute(
            sa.select(t["fy_plan_columns"].c.target_name, t["fy_plan_columns"].c.confidence).where(
                t["fy_plan_columns"].c.plan_table_id == pt
            )
        ).all()
    assert len(after) == before and dict(after)["id"] >= 90


def test_mirror_plan_follows_renames(kit: Kit) -> None:
    t = kit.registry.tables
    with kit.engine.begin() as conn:
        plan_id = kit.id_of("fy_plans", "Harbor one-to-one copy")
        pts = t["fy_plan_tables"]
        pt = kit.plan_table(plan_id, "Customers")
        conn.execute(pts.update().where(pts.c.id == pt).values(target_name="Clients"))
        plan = planning.build(conn, kit.registry, plan_id)
        conn.execute(pts.update().where(pts.c.id == pt).values(target_name="Customers"))
    assert plan.table("Clients").source == "Customers"
    assert any(fk.parent == "Clients" for fk in plan.target_table("Invoices").foreign_keys)
    assert plan.create_schema and plan.drop_existing


def test_the_demo_run_copied_everything(kit: Kit) -> None:
    run = kit.one("select r.status from fy_runs r join fy_plans p on p.id = r.plan_id where p.name = 'Harbor one-to-one copy'")
    assert run == "done"
    mirror = kit.one("select file_path from fy_databases where name = 'Harbor mirror'")
    with raw(mirror) as db:
        assert db.execute("select count(*) from Cargo").fetchone()[0] > 1000
        assert db.execute('select count(*) from "Invoices"').fetchone()[0] > 0


def test_existing_mode_run_converts_and_reports(kit: Kit, tmp_path: Path) -> None:
    with kit.engine.connect() as conn:
        plan = planning.build(conn, kit.registry, kit.id_of("fy_plans", "Harbor onto the new model"))
        model = store.row(conn, kit.registry.tables["fy_databases"], kit.id_of("fy_databases", "Harbor model")).file_path
        legacy = store.row(conn, kit.registry.tables["fy_databases"], kit.id_of("fy_databases", "Harbor legacy")).file_path
    target = tmp_path / "model.db"
    shutil.copy(model, target)
    recorder = Recorder()
    src, tgt = open_engine(Target("sqlite", file_path=legacy), read_only=True), open_engine(Target("sqlite", file_path=str(target)))
    try:
        result = Migration(plan, src, tgt, recorder).run()
    finally:
        src.dispose()
        tgt.dispose()
    assert result.status == "partial" and result.rows_failed > 0
    messages = " | ".join(m for _, _, m, _ in recorder.events)
    assert "refused" in messages and "repaired" in messages.lower()
    with raw(target) as db:
        assert db.execute("select count(*) from invoices where currency = 'EUR'").fetchone()[0] > 0
        assert db.execute("select count(*) from customers where home_port_id is not null").fetchone()[0] > 0
        assert db.execute("select count(*) from ports where owner_id is not null").fetchone()[0] > 0


def test_package_holds_plan_schema_and_instructions(kit: Kit) -> None:
    with kit.engine.connect() as conn:
        plan = planning.build(conn, kit.registry, kit.id_of("fy_plans", "Harbor one-to-one copy"))
    with zipfile.ZipFile(io.BytesIO(package.build(plan))) as zf:
        assert sorted(zf.namelist()) == ["README.txt", "plan.json", "schema.sql"]
        assert json.loads(zf.read("plan.json"))["format"] == "ferry-plan/1"
        assert "ferry run plan.json" in zf.read("README.txt").decode()
        assert "CREATE TABLE" in zf.read("schema.sql").decode()
