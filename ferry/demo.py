"""Demo data: a legacy database, the new model it moves to, two plans and a finished run."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from keel.db import new_id, now
from keel.registry import Registry
from keel.security import hash_password
from sqlalchemy.engine import Connection

from ferry import health, planning, sample, store
from ferry.config import Config
from ferry.engine.connect import open_engine
from ferry.engine.move import Migration

PASSWORD = "keel-demo-2026"
PEOPLE = [
    ("ada@ferry.dev", "Ada Admin", True, None),
    ("lena@ferry.dev", "Lena Lead", False, "Migration lead"),
    ("omar@ferry.dev", "Omar Analyst", False, "Analyst"),
    ("vera@ferry.dev", "Vera Viewer", False, "Viewer"),
]


class Recorder:
    """Keeps what a run reports, to store it afterwards in the same transaction."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, str, str | None]] = []
        self.tables: dict[str, dict[str, Any]] = {}

    def event(self, level: str, phase: str, message: str, table: str | None = None) -> None:
        self.events.append((level, phase, message, table))

    def table(self, name: str, **values: Any) -> None:
        self.tables.setdefault(name, {}).update(values)

    def cancelled(self) -> bool:
        return False


def load(conn: Connection, registry: Registry) -> None:
    t, moment = registry.tables, now()
    folder = Config.load().data / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    sample.legacy(folder / "harbor-legacy.db")
    sample.model(folder / "harbor-model.db")
    (folder / "harbor-mirror.db").unlink(missing_ok=True)
    secret = hash_password(PASSWORD)
    users = {}
    for address, name, superuser, _role in PEOPLE:
        users[address] = new_id(
            conn.execute(
                t["iam_users"]
                .insert()
                .values(email=address, name=name, password_hash=secret, status="active", is_superuser=superuser, created_at=moment)
            )
        )
    roles: dict[str, int] = dict(conn.execute(sa.select(t["iam_roles"].c.name, t["iam_roles"].c.id)).all())
    scopes = t["iam_scopes"]
    for address, _name, _superuser, role in PEOPLE:
        if role:
            everything = sa.select(scopes.c.id).where(scopes.c.role_id == roles[role], scopes.c.name == "Everything")
            scope: int = conn.execute(everything).scalar_one()
            conn.execute(t["iam_assignments"].insert().values(user_id=users[address], scope_id=scope, created_at=moment))
    lead = users["lena@ferry.dev"]
    stamp = store.stamp(lead)
    databases = {}
    for name, file, notes in (
        ("Harbor legacy", "harbor-legacy.db", "Twenty years of an Access application, copied to a file for the demo."),
        ("Harbor model", "harbor-model.db", "The new schema the team designed."),
        ("Harbor mirror", "harbor-mirror.db", "An empty database that receives a one-to-one copy."),
    ):
        databases[name] = new_id(
            conn.execute(
                t["fy_databases"]
                .insert()
                .values(
                    name=name,
                    engine="sqlite",
                    file_path=str(folder / file),
                    naming="snake" if "model" in name else "pascal",
                    notes=notes,
                    **stamp,
                )
            )
        )
    store.capture(conn, registry, databases["Harbor legacy"], lead)
    store.capture(conn, registry, databases["Harbor model"], lead)
    relations, tables = t["fy_relations"], t["fy_tables"]
    invoices = sa.select(tables.c.id).where(tables.c.database_id == databases["Harbor legacy"], tables.c.name == "Invoices")
    conn.execute(relations.update().where(relations.c.table_id.in_(invoices)).values(enforced=False))
    health.run(conn, registry, databases["Harbor legacy"], lead, with_data=True, target_engine="sqlserver")
    health.run(conn, registry, databases["Harbor model"], lead, with_data=False)

    plans = t["fy_plans"]
    mapped = new_id(
        conn.execute(
            plans.insert().values(
                name="Harbor onto the new model",
                source_id=databases["Harbor legacy"],
                target_id=databases["Harbor model"],
                mode="existing",
                status="draft",
                bulk=True,
                batch_size=1000,
                drop_existing=False,
                unenforced_keys=False,
                notes="Renamed tables and columns, flags stored as -1, dates kept as text and a new required currency.",
                **stamp,
            )
        )
    )
    planning.populate(conn, registry, mapped, lead)
    _finish_mapping(conn, registry, mapped)

    mirror = new_id(
        conn.execute(
            plans.insert().values(
                name="Harbor one-to-one copy",
                source_id=databases["Harbor legacy"],
                target_id=databases["Harbor mirror"],
                mode="mirror",
                status="draft",
                bulk=True,
                batch_size=2000,
                drop_existing=True,
                unenforced_keys=False,
                **stamp,
            )
        )
    )
    planning.populate(conn, registry, mirror, lead)
    _run(conn, registry, mirror, lead)


def _finish_mapping(conn: Connection, registry: Registry, plan_id: int) -> None:
    """What a person would do after the automatic match: one table and one constant."""
    t = registry.tables
    pts, pcs, tables = t["fy_plan_tables"], t["fy_plan_columns"], t["fy_tables"]
    target: int = conn.execute(sa.select(tables.c.id).where(tables.c.name == "cargo_items")).scalar_one()
    cargo: int = conn.execute(
        sa.select(pts.c.id).join(tables, pts.c.source_table_id == tables.c.id).where(pts.c.plan_id == plan_id, tables.c.name == "Cargo")
    ).scalar_one()
    conn.execute(pts.update().where(pts.c.id == cargo).values(target_table_id=target, action="copy", confidence=0))
    planning.remap(conn, registry, cargo, None)
    plan_tables = sa.select(pts.c.id).where(pts.c.plan_id == plan_id)
    conn.execute(
        pcs.update()
        .where(pcs.c.plan_table_id.in_(plan_tables), pcs.c.target_name == "currency")
        .values(action="constant", constant="EUR", note=None)
    )
    for target_table, target_column, source_column in (
        ("voyages", "origin_port_id", "IDPorts_From"),
        ("voyages", "destination_port_id", "IDPorts_To"),
        ("invoices", "issued_on", "Date"),
    ):
        _map(conn, registry, plan_id, target_table, target_column, source_column)
    planning.reorder(conn, registry, plan_id)


def _map(conn: Connection, registry: Registry, plan_id: int, target_table: str, target_column: str, source_column: str) -> None:
    t = registry.tables
    pts, pcs, tables, columns = t["fy_plan_tables"], t["fy_plan_columns"], t["fy_tables"], t["fy_columns"]
    pt = conn.execute(
        sa.select(pts).join(tables, pts.c.target_table_id == tables.c.id).where(pts.c.plan_id == plan_id, tables.c.name == target_table)
    ).one()
    source: int = conn.execute(
        sa.select(columns.c.id).where(columns.c.table_id == pt.source_table_id, columns.c.name == source_column)
    ).scalar_one()
    conn.execute(
        pcs.update()
        .where(pcs.c.plan_table_id == pt.id, pcs.c.target_name == target_column)
        .values(source_column_id=source, action="copy", note=None)
    )


def _run(conn: Connection, registry: Registry, plan_id: int, user: int) -> None:
    t = registry.tables
    plan = planning.build(conn, registry, plan_id)
    plan_row = store.row(conn, t["fy_plans"], plan_id)
    source = store.target_of(store.row(conn, t["fy_databases"], plan_row.source_id))
    target = store.target_of(store.row(conn, t["fy_databases"], plan_row.target_id))
    from ferry.runs import create

    run_id = create(conn, registry, plan_id, plan, user, "Started by: Lena Lead <lena@ferry.dev>\nFrom: the demo installer")
    recorder = Recorder()
    src, tgt = open_engine(source, read_only=True), open_engine(target)
    try:
        result = Migration(plan, src, tgt, recorder).run()
    finally:
        src.dispose()
        tgt.dispose()
    for level, phase, message, table in recorder.events:
        conn.execute(
            t["fy_run_events"]
            .insert()
            .values(run_id=run_id, level=level, phase=phase, message=message, table_name=table, **store.stamp(user))
        )
    rt = t["fy_run_tables"]
    for name, values in recorder.tables.items():
        conn.execute(
            rt.update().where(rt.c.run_id == run_id, rt.c.table_name == name).values(**{k: v for k, v in values.items() if k in rt.c})
        )
    conn.execute(
        t["fy_runs"]
        .update()
        .where(t["fy_runs"].c.id == run_id)
        .values(
            status=result.status,
            finished_at=now(),
            heartbeat_at=now(),
            tables_done=result.tables,
            rows_read=result.rows_read,
            rows_written=result.rows_written,
            rows_failed=result.rows_failed,
            errors=result.errors,
            warnings=result.warnings,
            seconds=result.seconds,
        )
    )
    conn.execute(t["fy_plans"].update().where(t["fy_plans"].c.id == plan_id).values(status=result.status))
