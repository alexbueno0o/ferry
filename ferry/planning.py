"""Plans in the database: matching a source to a target, and turning a plan into what the engine runs."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from keel.db import new_id
from keel.registry import Registry
from sqlalchemy.engine import Connection

from ferry.engine.mapping import TABLE_PREFIXES, Risk, describes, match, normalize, risk, similarity, stems
from ferry.engine.model import ColumnMap, ForeignKey, Index, Plan, TableInfo, TableMap
from ferry.engine.order import load_order
from ferry.store import row, snapshot, stamp, table_ids


@dataclass
class Check:
    level: str
    message: str
    table: str = ""
    column: str = ""


def _plan(conn: Connection, registry: Registry, plan_id: int) -> tuple[Any, Any, Any]:
    t = registry.tables
    plan = row(conn, t["fy_plans"], plan_id)
    return plan, row(conn, t["fy_databases"], plan.source_id), row(conn, t["fy_databases"], plan.target_id)


def populate(conn: Connection, registry: Registry, plan_id: int, user: int | None) -> dict[str, int]:
    """Fills a new plan: every source table, matched to a target table and column by column."""
    plan, source, target = _plan(conn, registry, plan_id)
    t = registry.tables
    src = snapshot(conn, registry, source.id)
    src_ids = table_ids(conn, registry, source.id)
    if plan.mode == "mirror":
        pairs = {s.name: (s.name, 100) for s in src}
        tgt: list[TableInfo] = []
        tgt_ids: dict[str, int] = {}
    else:
        tgt = snapshot(conn, registry, target.id)
        tgt_ids = table_ids(conn, registry, target.id)
        pairs = {m.source: (m.target, m.confidence) for m in match([s.name for s in src], [x.name for x in tgt], prefixes=TABLE_PREFIXES)}
    edges = [(s.name, fk.parent) for s in src for fk in s.foreign_keys]
    order = load_order([s.name for s in src], edges)
    position = {name: n for n, name in enumerate(order.sequence)}
    matched = 0
    for info in src:
        target_name, confidence = pairs.get(info.name, (None, 0))
        matched += target_name is not None
        plan_table_id = new_id(
            conn.execute(
                t["fy_plan_tables"]
                .insert()
                .values(
                    plan_id=plan_id,
                    source_table_id=src_ids[info.name],
                    target_table_id=tgt_ids.get(target_name) if target_name else None,
                    target_name=target_name or info.name,
                    action="copy" if target_name else "skip",
                    confidence=confidence,
                    reviewed=confidence == 100 and plan.mode == "mirror",
                    position=position[info.name],
                    **stamp(user),
                )
            )
        )
        target_info = next((x for x in tgt if x.name == target_name), None)
        map_columns(conn, registry, plan_table_id, info, target_info, pairs, user)
    reorder(conn, registry, plan_id)
    return {"tables": len(src), "matched": matched}


def map_columns(
    conn: Connection,
    registry: Registry,
    plan_table_id: int,
    source: TableInfo,
    target: TableInfo | None,
    table_pairs: dict[str, tuple[str, int]],
    user: int | None,
) -> None:
    t = registry.tables
    pt = row(conn, t["fy_plan_tables"], plan_table_id)
    conn.execute(t["fy_plan_columns"].delete().where(t["fy_plan_columns"].c.plan_table_id == plan_table_id))
    source_cols = column_ids(conn, registry, pt.source_table_id)
    rows: list[dict[str, Any]] = []
    if target is None:
        rows = [
            {"source_column_id": source_cols.get(c.name), "target_name": c.name, "action": "copy", "confidence": 100}
            for c in source.columns
        ]
    else:
        target_cols = column_ids(conn, registry, pt.target_table_id)
        chosen = match_columns(source, target, table_pairs)
        for c in target.columns:
            found = chosen.get(c.name)
            if found:
                rows.append(
                    {
                        "source_column_id": source_cols.get(found[0]),
                        "target_column_id": target_cols.get(c.name),
                        "target_name": c.name,
                        "action": "copy",
                        "confidence": found[1],
                    }
                )
            else:
                required = not c.nullable and not c.default and not c.autoincrement
                rows.append(
                    {
                        "target_column_id": target_cols.get(c.name),
                        "target_name": c.name,
                        "action": "constant" if required else "skip",
                        "confidence": 0,
                        "note": "Required: map a column or set a constant" if required else "",
                    }
                )
    if rows:
        conn.execute(
            t["fy_plan_columns"].insert(),
            [
                {
                    "plan_table_id": plan_table_id,
                    "source_column_id": None,
                    "target_column_id": None,
                    "constant": None,
                    **r,
                    "note": r.get("note") or None,
                    **stamp(user),
                }
                for r in rows
            ],
        )


def match_columns(source: TableInfo, target: TableInfo, table_pairs: dict[str, tuple[str, int]]) -> dict[str, tuple[str, int]]:
    """Target column -> (source column, confidence), one to one, best evidence first.

    Same name 100, a relation to the same mapped table 95, the primary keys 90, the describing
    column of each side 85, the same words in another style 85 (CreationDate and created_on),
    one name inside the other 80, most words in common 78, then plain similarity from 75.
    """
    scores: list[tuple[int, str, str]] = []
    source_fk = {fk.columns[0]: fk.parent for fk in source.foreign_keys if len(fk.columns) == 1}
    target_fk = {fk.columns[0]: fk.parent for fk in target.foreign_keys if len(fk.columns) == 1}
    for tc in target.columns:
        for sc in source.columns:
            scores.append((column_score(sc, tc, source, target, source_fk, target_fk, table_pairs), tc.name, sc.name))
    chosen: dict[str, tuple[str, int]] = {}
    used: set[str] = set()
    for score, target_name, source_name in sorted(scores, key=lambda x: (-x[0], x[1], x[2])):
        if score < 75 or target_name in chosen or source_name in used:
            continue
        chosen[target_name] = (source_name, score)
        used.add(source_name)
    return chosen


def column_score(
    sc: Any,
    tc: Any,
    source: TableInfo,
    target: TableInfo,
    source_fk: dict[str, str],
    target_fk: dict[str, str],
    table_pairs: dict[str, tuple[str, int]],
) -> int:
    ns, nt = normalize(sc.name), normalize(tc.name)
    if ns == nt:
        return 100
    if tc.name in target_fk and sc.name in source_fk and table_pairs.get(source_fk[sc.name], ("",))[0] == target_fk[tc.name]:
        siblings = sum(1 for parent in source_fk.values() if parent == source_fk[sc.name])
        if siblings == 1:
            return 95
    if tc.primary_key and sc.primary_key and len(source.primary_key) == len(target.primary_key) == 1:
        return 90
    if describes(tc.name) and describes(sc.name) and sc.type in ("text", "longtext"):
        return 85
    a, b = stems(sc.name), stems(tc.name)
    if a and b and (a <= b or b <= a):
        return 85 if a == b else 80
    if ns and nt and (ns in nt or nt in ns) and min(len(ns), len(nt)) >= 4:
        return 80
    if a and b and len(a & b) * 2 >= min(len(a), len(b)) + 1:
        return 78
    return similarity(ns, nt)


def column_ids(conn: Connection, registry: Registry, table_id: int | None) -> dict[str, int]:
    if table_id is None:
        return {}
    c = registry.table("fy_columns")
    return {x.name: x.id for x in conn.execute(sa.select(c.c.id, c.c.name).where(c.c.table_id == table_id, c.c.archived == sa.false()))}


def remap(conn: Connection, registry: Registry, plan_table_id: int, user: int | None) -> None:
    """After someone points a plan table at another target table, its columns are matched again."""
    t = registry.tables
    pt = row(conn, t["fy_plan_tables"], plan_table_id)
    plan, source, target = _plan(conn, registry, pt.plan_id)
    src = snapshot(conn, registry, source.id)
    tgt = snapshot(conn, registry, target.id) if plan.mode == "existing" else []
    names = {x.id: x.name for x in conn.execute(sa.select(t["fy_tables"].c.id, t["fy_tables"].c.name))}
    pairs = {
        names[p.source_table_id]: (names[p.target_table_id], 100)
        for p in conn.execute(sa.select(t["fy_plan_tables"]).where(t["fy_plan_tables"].c.plan_id == plan.id))
        if p.source_table_id and p.target_table_id
    }
    source_info = next(s for s in src if s.name == names[pt.source_table_id])
    target_info = next((x for x in tgt if pt.target_table_id and x.name == names[pt.target_table_id]), None)
    if target_info is not None:
        conn.execute(
            t["fy_plan_tables"].update().where(t["fy_plan_tables"].c.id == pt.id).values(target_name=target_info.name, action="copy")
        )
    map_columns(conn, registry, pt.id, source_info, target_info, pairs, user)


def reorder(conn: Connection, registry: Registry, plan_id: int) -> list[list[str]]:
    """Positions from the relations of what is being loaded. Returns the cycles found."""
    built = build(conn, registry, plan_id, strict=False)
    pts = registry.table("fy_plan_tables")
    by_target = {tm.target: tm for tm in built.tables}
    order = load_order(by_target, ((x.name, fk.parent) for x in built.target if x.name in by_target for fk in x.foreign_keys))
    for n, name in enumerate(order.sequence):
        conn.execute(pts.update().where(pts.c.plan_id == plan_id, pts.c.target_name == name, pts.c.action == "copy").values(position=n))
    skipped: list[int] = list(
        conn.execute(sa.select(pts.c.id).where(pts.c.plan_id == plan_id, pts.c.action == "skip").order_by(pts.c.target_name))
        .scalars()
        .all()
    )
    for n, pt_id in enumerate(skipped, start=len(order.sequence)):
        conn.execute(pts.update().where(pts.c.id == pt_id).values(position=n))
    return order.cycles


def build(conn: Connection, registry: Registry, plan_id: int, strict: bool = True) -> Plan:
    """The plan as the engine runs it."""
    t = registry.tables
    plan, source, target = _plan(conn, registry, plan_id)
    pts = conn.execute(
        sa.select(t["fy_plan_tables"])
        .where(t["fy_plan_tables"].c.plan_id == plan_id, t["fy_plan_tables"].c.action == "copy")
        .order_by(t["fy_plan_tables"].c.position)
    ).all()
    tables = {
        x.id: x.name
        for x in conn.execute(
            sa.select(t["fy_tables"].c.id, t["fy_tables"].c.name).where(t["fy_tables"].c.database_id.in_([source.id, target.id]))
        )
    }
    columns = {
        x.id: x.name
        for x in conn.execute(
            sa.select(t["fy_columns"].c.id, t["fy_columns"].c.name)
            .join(t["fy_tables"])
            .where(t["fy_tables"].c.database_id.in_([source.id, target.id]))
        )
    }
    pcs = conn.execute(
        sa.select(t["fy_plan_columns"])
        .where(t["fy_plan_columns"].c.plan_table_id.in_([p.id for p in pts]))
        .order_by(t["fy_plan_columns"].c.id)
    ).all()
    by_table: dict[int, list[Any]] = {}
    for pc in pcs:
        by_table.setdefault(pc.plan_table_id, []).append(pc)
    maps: list[TableMap] = []
    for n, p in enumerate(pts):
        if p.source_table_id is None or (plan.mode == "existing" and p.target_table_id is None):
            if strict:
                raise ValueError(f"{p.target_name}: choose its source and target tables first.")
            continue
        column_maps = []
        for pc in by_table.get(p.id, []):
            name: str = columns[pc.target_column_id] if plan.mode == "existing" and pc.target_column_id else pc.target_name
            if pc.action == "copy" and pc.source_column_id:
                column_maps.append(ColumnMap(name, columns[pc.source_column_id]))
            elif pc.action == "constant":
                column_maps.append(ColumnMap(name, None, pc.constant))
        target_name = tables[p.target_table_id] if plan.mode == "existing" else (p.target_name or tables[p.source_table_id])
        maps.append(TableMap(tables[p.source_table_id], target_name, column_maps, bool(p.clear_target), n))
    if plan.mode == "existing":
        wanted = {p.target_table_id for p in pts if p.target_table_id}
        schema = snapshot(conn, registry, target.id, wanted)
    else:
        schema = mirrored(snapshot(conn, registry, source.id), maps)
    return Plan(
        plan.name,
        source.engine,
        target.engine,
        maps,
        schema,
        create_schema=plan.mode == "mirror",
        drop_existing=bool(plan.drop_existing),
        bulk=bool(plan.bulk),
        batch_size=plan.batch_size or 1000,
        unenforced_foreign_keys=bool(plan.unenforced_keys),
    )


def mirrored(source: list[TableInfo], maps: list[TableMap]) -> list[TableInfo]:
    """The target of a mirror plan: the source tables that are copied, with their new names."""
    renames = {m.source: m.target for m in maps}
    out = []
    for m in maps:
        info = copy.deepcopy(next(s for s in source if s.name == m.source))
        columns = {c.source: c.target for c in m.columns if c.source}
        info.name = m.target
        info.columns = [c for c in info.columns if c.name in columns]
        for c in info.columns:
            c.name = columns[c.name]
        info.foreign_keys = [
            ForeignKey(
                fk.name, [columns[c] for c in fk.columns], renames[fk.parent], fk.parent_columns, fk.enforced, fk.on_delete, fk.on_update
            )
            for fk in info.foreign_keys
            if fk.parent in renames and all(c in columns for c in fk.columns)
        ]
        info.indexes = [
            Index(ix.name, [columns[c] for c in ix.columns], ix.unique) for ix in info.indexes if all(c in columns for c in ix.columns)
        ]
        out.append(info)
    parents = {m.target: {c.source: c.target for c in m.columns if c.source} for m in maps}
    for info in out:
        for fk in info.foreign_keys:
            fk.parent_columns = [parents[fk.parent].get(c, c) for c in fk.parent_columns]
    return out


def checks(conn: Connection, registry: Registry, plan_id: int) -> list[Check]:
    """Everything that would make a run fail or lose data, before it starts."""
    plan, source, target = _plan(conn, registry, plan_id)
    found: list[Check] = []
    if source.captured_at is None:
        return [Check("error", f"Capture the structure of {source.name} first.")]
    if plan.mode == "existing" and target.captured_at is None:
        return [Check("error", f"Capture the structure of {target.name} first.")]
    try:
        built = build(conn, registry, plan_id)
    except ValueError as exc:
        return [Check("error", str(exc))]
    if not built.tables:
        return [Check("error", "No table is copied. Set at least one table to copy.")]
    src = {s.name: s for s in snapshot(conn, registry, source.id)}
    for tm in built.tables:
        target_info = built.target_table(tm.target)
        feeds = {m.target: m for m in tm.columns}
        for column in target_info.columns:
            m = feeds.get(column.name)
            source_column = src[tm.source].column(m.source) if m and m.source else None
            r: Risk = risk(source_column, column, m.constant if m else None)
            if r.level in ("error", "warning"):
                found.append(Check(r.level, r.message, tm.target, column.name))
    order = load_order([t.name for t in built.target], ((t.name, fk.parent) for t in built.target for fk in t.foreign_keys))
    for cycle in order.cycles:
        how = (
            "their foreign keys are created after the data" if built.create_schema else "their references are filled once every table is in"
        )
        found.append(Check("info", f"Circular relations: {' → '.join(cycle)}; {how}.", cycle[0]))
    rank = {"error": 0, "warning": 1, "info": 2}
    return sorted(found, key=lambda c: rank[c.level])
