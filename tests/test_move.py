"""Moving data into every engine available: a one-to-one copy, and onto a model that enforces its keys.

SQLite always runs. Other targets come from FERRY_TEST_TARGETS, a space separated list of URLs."""

from __future__ import annotations

import os
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from ferry import sample
from ferry.engine import catalog
from ferry.engine.connect import open_url
from ferry.engine.model import ColumnMap, Plan, TableMap
from ferry.engine.move import Migration
from ferry.engine.plans import mirror

TARGETS = ["sqlite", *os.environ.get("FERRY_TEST_TARGETS", "").split()]


class Notes:
    def __init__(self, stop_after: str | None = None) -> None:
        self.events: list[tuple[str, str, str, str | None]] = []
        self.tables: dict[str, dict[str, Any]] = {}
        self.stop_after = stop_after

    def event(self, level: str, phase: str, message: str, table: str | None = None) -> None:
        self.events.append((level, phase, message, table))

    def table(self, name: str, **values: Any) -> None:
        self.tables.setdefault(name, {}).update(values)

    def cancelled(self) -> bool:
        return self.stop_after is not None and self.tables.get(self.stop_after, {}).get("status") == "done"

    def text(self, level: str | None = None) -> str:
        return " | ".join(m for lv, _, m, _ in self.events if level in (None, lv))


@pytest.fixture(params=TARGETS)
def target(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[sa.Engine]:
    address = f"sqlite:///{tmp_path / 'target.db'}" if request.param == "sqlite" else request.param
    engine = open_url(address)
    if engine.dialect.name == "sqlite":

        @sa.event.listens_for(engine, "connect")
        def _enforce(dbapi_connection: Any, _record: Any) -> None:
            dbapi_connection.execute("PRAGMA foreign_keys = ON")

    yield engine
    if engine.dialect.name == "sqlite":
        engine.dispose()
        return
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", sa.exc.SAWarning)
        existing = sa.MetaData()
        existing.reflect(engine)
        existing.drop_all(engine)
    engine.dispose()


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Iterator[sa.Engine]:
    path = sample.legacy(tmp_path_factory.mktemp("move") / "legacy.db")
    engine = open_url(f"sqlite:///{path}", read_only=True)
    yield engine
    engine.dispose()


def count(engine: sa.Engine, table: str, where: str = "", **params: Any) -> int:
    query = sa.select(sa.func.count()).select_from(sa.table(table))
    with engine.connect() as conn:
        return int(conn.execute(query.where(sa.text(where)) if where else query, params).scalar_one())


def test_one_to_one_copy(source: sa.Engine, target: sa.Engine) -> None:
    engine = {"mssql": "sqlserver"}.get(target.dialect.name, target.dialect.name)
    plan = mirror("Copy", "sqlite", engine, catalog.read(source), drop_existing=True, batch_size=700)
    notes = Notes()
    result = Migration(plan, source, target, notes).run()
    assert result.tables == 6 and result.rows_written == result.rows_read - result.rows_failed
    assert count(target, "Cargo") == 9000 and count(target, "Voyages") == 1500
    inspector = sa.inspect(target)
    keys = {fk["referred_table"] for fk in inspector.get_foreign_keys("Cargo")}
    assert {k.lower() for k in keys} == {"voyages"}
    # one invoice points to a customer that does not exist: every engine says so, and only that
    errors = [m for lv, _, m, t in notes.events if lv == "error"]
    assert len(errors) == 1 and result.status == "partial", errors
    assert ("fk_Invoices_IDCustomers" if engine != "sqlite" else "1 row points to Customers") in errors[0]


def test_onto_a_model_with_enforced_keys(source: sa.Engine, target: sa.Engine) -> None:
    url = target.url.render_as_string(hide_password=False)
    sample.install(url, sample.MODEL).dispose()
    engine = {"mssql": "sqlserver"}.get(target.dialect.name, target.dialect.name)
    model = catalog.read(target)
    cols = lambda *pairs: [ColumnMap(t, s) for s, t in pairs]  # noqa: E731
    maps = [
        TableMap(
            "Customers",
            "customers",
            cols(
                ("IDCustomers", "id"),
                ("IDCustomers_Desc", "name"),
                ("VIPClient", "is_vip"),
                ("IDPorts_Home", "home_port_id"),
                ("CreationDate", "created_on"),
            ),
            order=0,
        ),
        TableMap(
            "Ports",
            "ports",
            cols(("IDPorts", "id"), ("IDPorts_Desc", "name"), ("UNLocode", "unlocode"), ("IDCustomers_Owner", "owner_id")),
            order=1,
        ),
        TableMap(
            "Invoices",
            "invoices",
            [
                *cols(
                    ("IDInvoices", "id"), ("IDCustomers", "customer_id"), ("Amount", "amount"), ("Date", "issued_on"), ("Paid", "is_paid")
                ),
                ColumnMap("currency", None, "EUR"),
            ],
            order=2,
        ),
    ]
    plan = Plan(
        "Model",
        "sqlite",
        engine,
        maps,
        [t for t in model if t.name in ("customers", "ports", "invoices")],
        create_schema=False,
        batch_size=50,
    )
    notes = Notes()
    result = Migration(plan, source, target, notes).run()
    assert result.status == "partial"
    assert count(target, "customers") == 120 - 3, "three customers have no name and the model requires one"
    homes = count(target, "customers", "home_port_id is not null")
    owners = count(target, "ports", "owner_id is not null")
    vip = count(target, "customers", "is_vip = :t", t=True)
    euros = count(target, "invoices", "currency = 'EUR'")
    assert homes == 117 and owners > 0, "references to tables loaded later are filled at the end"
    assert 0 < vip < 117 and euros > 1000
    assert "Row with id 37 refused" in notes.text()


def test_stopping_between_tables(source: sa.Engine, target: sa.Engine) -> None:
    engine = {"mssql": "sqlserver"}.get(target.dialect.name, target.dialect.name)
    plan = mirror("Copy", "sqlite", engine, catalog.read(source), drop_existing=True)
    notes = Notes(stop_after=plan.tables[0].target)
    result = Migration(plan, source, target, notes).run()
    assert result.tables == 1
    assert "stopped" in notes.text().lower()
