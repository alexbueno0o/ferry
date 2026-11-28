"""Health checks stored as findings."""

from __future__ import annotations

import time

import sqlalchemy as sa
from keel.db import new_id
from keel.registry import Registry
from sqlalchemy.engine import Connection

from ferry.engine import audit
from ferry.engine.connect import open_engine
from ferry.engine.naming import Conventions
from ferry.store import row, snapshot, stamp, target_of


def run(conn: Connection, registry: Registry, database_id: int, user: int | None, with_data: bool, target_engine: str = "") -> int:
    t = registry.tables
    db = row(conn, t["fy_databases"], database_id)
    started = time.perf_counter()
    tables = snapshot(conn, registry, database_id)
    if not tables:
        raise ValueError("Capture the structure first.")
    conventions = Conventions.named(db.naming, db.required_columns or "")
    found = audit.structure(tables, conventions, target_engine)
    rows = 0
    if with_data:
        engine = open_engine(target_of(db), read_only=True)
        try:
            data, counts = audit.data(engine, tables)
        finally:
            engine.dispose()
        found += data
        rows = sum(counts.values())
    order = {"critical": 0, "warning": 1, "info": 2}
    found.sort(key=lambda f: (order[f.severity], f.table.lower(), f.column or ""))
    totals = {s: sum(1 for f in found if f.severity == s) for s in order}
    audit_id = new_id(
        conn.execute(
            t["fy_audits"]
            .insert()
            .values(
                database_id=database_id,
                scope="data" if with_data else "structure",
                rows=rows,
                seconds=round(time.perf_counter() - started, 1),
                **totals,
                **stamp(user),
            )
        )
    )
    if found:
        conn.execute(
            t["fy_findings"].insert(),
            [
                {
                    "audit_id": audit_id,
                    "severity": f.severity,
                    "category": f.category,
                    "table_name": f.table[:255],
                    "column_name": f.column,
                    "message": f.message,
                    "fix": f.fix or None,
                    "auto_fix": f.auto,
                    "sample": f.sample or None,
                    "accepted": False,
                    **stamp(user),
                }
                for f in found
            ],
        )
    return audit_id


def latest(conn: Connection, registry: Registry, database_id: int) -> sa.Row | None:
    a = registry.table("fy_audits")
    return conn.execute(sa.select(a).where(a.c.database_id == database_id).order_by(a.c.id.desc()).limit(1)).first()
