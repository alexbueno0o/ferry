"""Between Ferry's tables and the engine: captures go in, snapshots and plans come out."""

from __future__ import annotations

import time
from typing import Any

import sqlalchemy as sa
from keel.db import new_id, now
from keel.registry import Registry
from sqlalchemy.engine import Connection

from ferry.engine import catalog
from ferry.engine.connect import Target, open_engine
from ferry.engine.model import Column, ForeignKey, Index, TableInfo
from ferry.secrets import unseal


def stamp(user: int | None) -> dict[str, Any]:
    return {"created_at": now(), "created_by": user, "version": 1, "archived": False}


def touch(user: int | None) -> dict[str, Any]:
    return {"updated_at": now(), "updated_by": user}


def row(conn: Connection, table: sa.Table, record_id: int) -> Any:
    return conn.execute(sa.select(table).where(table.c.id == record_id)).one()


def target_of(db: Any) -> Target:
    return Target(
        engine=db.engine,
        host=db.host or "",
        port=db.port,
        database=db.database or "",
        file_path=db.file_path or "",
        username=db.username or "",
        password=unseal(db.secret),
        windows_auth=bool(db.windows_auth),
        options=db.options or "",
    )


def names(raw: str | None) -> list[str]:
    return [p for p in (raw or "").split(",") if p]


# Capture


def capture(conn: Connection, registry: Registry, database_id: int, user: int | None, only: list[str] | None = None) -> dict[str, Any]:
    """Reads the source and updates what Ferry knows, keeping ids so plans stay valid.

    Tables and columns are matched by name. A type someone corrected by hand is kept while the
    source declares the same native type. Relations keep the Enforced switch someone turned off.
    """
    t = registry.tables
    db = row(conn, t["fy_databases"], database_id)
    started = time.perf_counter()
    engine = open_engine(target_of(db), read_only=True)
    try:
        tables = catalog.read(engine, only)
    finally:
        engine.dispose()
    known = {r.name: r for r in conn.execute(sa.select(t["fy_tables"]).where(t["fy_tables"].c.database_id == database_id))}
    seen, added, changed = set(), 0, 0
    ids: dict[str, int] = {}
    for info in tables:
        values = {"row_count": info.rows, "column_count": len(info.columns), "has_primary_key": bool(info.primary_key)}
        existing = known.get(info.name)
        if existing is None:
            table_id = new_id(
                conn.execute(t["fy_tables"].insert().values(database_id=database_id, name=info.name, **values, **stamp(user)))
            )
            added += 1
        else:
            table_id = existing.id
            conn.execute(t["fy_tables"].update().where(t["fy_tables"].c.id == table_id).values(**values, archived=False, **touch(user)))
        ids[info.name] = table_id
        seen.add(info.name)
        changed += store_columns(conn, registry, table_id, info, user) and existing is not None
    removed = 0
    if only is None:
        for name, existing in known.items():
            if name not in seen and not existing.archived:
                conn.execute(t["fy_tables"].update().where(t["fy_tables"].c.id == existing.id).values(archived=True, **touch(user)))
                removed += 1
    for info in tables:
        store_relations(conn, registry, ids, info, user, known_ids={r.name: r.id for r in known.values()})
        store_indexes(conn, registry, ids[info.name], info, user)
    seconds = round(time.perf_counter() - started, 1)
    total = conn.execute(
        sa.select(sa.func.count())
        .select_from(t["fy_tables"])
        .where(t["fy_tables"].c.database_id == database_id, t["fy_tables"].c.archived == sa.false())
    ).scalar_one()
    conn.execute(t["fy_databases"].update().where(t["fy_databases"].c.id == database_id).values(captured_at=now(), table_count=total))
    summary = {
        "tables": len(tables),
        "columns": sum(len(i.columns) for i in tables),
        "relations": sum(len(i.foreign_keys) for i in tables),
        "indexes": sum(len(i.indexes) for i in tables),
        "added": added,
        "removed": removed,
        "changed": changed,
        "seconds": seconds,
    }
    conn.execute(t["fy_captures"].insert().values(database_id=database_id, status="ok", **summary, **stamp(user)))
    return summary


def store_columns(conn: Connection, registry: Registry, table_id: int, info: TableInfo, user: int | None) -> bool:
    c = registry.table("fy_columns")
    known = {r.name: r for r in conn.execute(sa.select(c).where(c.c.table_id == table_id))}
    changed = set(known) != {col.name for col in info.columns}
    for position, col in enumerate(info.columns, start=1):
        values = {
            "position": position,
            "native_type": col.native[:255],
            "primary_key": col.primary_key,
            "autoincrement": col.autoincrement,
            "default_value": col.default,
        }
        typed = {
            "data_type": col.type,
            "length": col.length,
            "precision": col.precision,
            "scale": col.scale,
            "nullable": col.nullable,
            "is_unique": col.unique,
        }
        existing = known.get(col.name)
        if existing is None:
            conn.execute(c.insert().values(table_id=table_id, name=col.name, **values, **typed, **stamp(user)))
        else:
            same_native = existing.native_type == values["native_type"]
            changed = changed or not same_native or existing.nullable != col.nullable
            update = {**values, **({} if same_native else typed)}
            conn.execute(c.update().where(c.c.id == existing.id).values(**update, archived=False, **touch(user)))
    for name, existing in known.items():
        if name not in {col.name for col in info.columns} and not existing.archived:
            conn.execute(c.update().where(c.c.id == existing.id).values(archived=True, **touch(user)))
    return changed


def store_relations(
    conn: Connection, registry: Registry, ids: dict[str, int], info: TableInfo, user: int | None, known_ids: dict[str, int]
) -> None:
    r = registry.table("fy_relations")
    table_id = ids[info.name]
    kept = {x.name: x for x in conn.execute(sa.select(r).where(r.c.table_id == table_id))}
    conn.execute(r.delete().where(r.c.table_id == table_id))
    lookup = {k.lower(): v for k, v in {**known_ids, **ids}.items()}
    for fk in info.foreign_keys:
        before = kept.get(fk.name)
        enforced = fk.enforced and (before is None or before.enforced)
        conn.execute(
            r.insert().values(
                name=fk.name[:255],
                table_id=table_id,
                columns=",".join(fk.columns),
                parent_id=lookup.get(fk.parent.lower()),
                parent_columns=",".join(fk.parent_columns),
                enforced=enforced,
                on_delete=fk.on_delete,
                on_update=fk.on_update,
                **stamp(user),
            )
        )


def store_indexes(conn: Connection, registry: Registry, table_id: int, info: TableInfo, user: int | None) -> None:
    i = registry.table("fy_indexes")
    conn.execute(i.delete().where(i.c.table_id == table_id))
    if info.indexes:
        conn.execute(
            i.insert(),
            [
                {"table_id": table_id, "name": ix.name[:255], "columns": ",".join(ix.columns), "is_unique": ix.unique, **stamp(user)}
                for ix in info.indexes
            ],
        )


# Snapshot


def snapshot(conn: Connection, registry: Registry, database_id: int, only_ids: set[int] | None = None) -> list[TableInfo]:
    """What Ferry knows about a database, with the corrections people made."""
    t, c, r, i = (registry.table(n) for n in ("fy_tables", "fy_columns", "fy_relations", "fy_indexes"))
    rows = conn.execute(sa.select(t).where(t.c.database_id == database_id, t.c.archived == sa.false()).order_by(t.c.name)).all()
    if only_ids is not None:
        rows = [x for x in rows if x.id in only_ids]
    by_id = {x.id: TableInfo(x.name, rows=x.row_count) for x in rows}
    if not by_id:
        return []
    for col in conn.execute(sa.select(c).where(c.c.table_id.in_(by_id), c.c.archived == sa.false()).order_by(c.c.table_id, c.c.position)):
        by_id[col.table_id].columns.append(
            Column(
                name=col.name,
                type=col.data_type,
                native=col.native_type or "",
                length=col.length,
                precision=col.precision,
                scale=col.scale,
                nullable=bool(col.nullable),
                primary_key=bool(col.primary_key),
                autoincrement=bool(col.autoincrement),
                default=col.default_value,
                unique=bool(col.is_unique),
            )
        )
    every = {x.id: x.name for x in conn.execute(sa.select(t.c.id, t.c.name).where(t.c.database_id == database_id))}
    for rel in conn.execute(sa.select(r).where(r.c.table_id.in_(by_id)).order_by(r.c.table_id, r.c.name)):
        parent = every.get(rel.parent_id) if rel.parent_id else None
        if parent:
            by_id[rel.table_id].foreign_keys.append(
                ForeignKey(
                    rel.name, names(rel.columns), parent, names(rel.parent_columns), bool(rel.enforced), rel.on_delete, rel.on_update
                )
            )
    for ix in conn.execute(sa.select(i).where(i.c.table_id.in_(by_id)).order_by(i.c.table_id, i.c.name)):
        by_id[ix.table_id].indexes.append(Index(ix.name, names(ix.columns), bool(ix.is_unique)))
    return list(by_id.values())


def table_ids(conn: Connection, registry: Registry, database_id: int) -> dict[str, int]:
    t = registry.table("fy_tables")
    return {
        x.name: x.id for x in conn.execute(sa.select(t.c.id, t.c.name).where(t.c.database_id == database_id, t.c.archived == sa.false()))
    }
