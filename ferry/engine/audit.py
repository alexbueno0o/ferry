"""Health check of a database before it moves: its structure, and what is really in its rows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from ferry.engine.convert import Unconvertible, repair_text, to_datetime
from ferry.engine.model import INTEGERS, TEXTS, TableInfo
from ferry.engine.naming import Conventions, has_spaces, is_reserved
from ferry.engine.order import load_order

CRITICAL, WARNING, INFO = "critical", "warning", "info"
LARGE_TABLE = 100_000
SHAPE_ROWS = 1000


@dataclass
class Finding:
    severity: str
    category: str
    table: str
    message: str
    column: str | None = None
    fix: str = ""
    auto: bool = False
    sample: str = ""


def structure(tables: list[TableInfo], conventions: Conventions, target_engine: str = "") -> list[Finding]:
    found: list[Finding] = []
    add = lambda *a, **k: found.append(Finding(*a, **k))  # noqa: E731
    by_name = {t.name.lower(): t for t in tables}
    for t in tables:
        for kind, name, column in [("Table", t.name, None), *(("Column", c.name, c.name) for c in t.columns)]:
            if has_spaces(name):
                add(WARNING, "naming", t.name, f"{kind} name has spaces.", column, fix=conventions.suggest(name))
            if is_reserved(name):
                add(WARNING, "naming", t.name, f"{kind} name {name} is an SQL reserved word.", column, fix="Rename it or always quote it.")
            if (bad := conventions.bad_tokens(name)) and not has_spaces(name):
                add(
                    WARNING,
                    "naming",
                    t.name,
                    f"{kind} name breaks the {conventions.style} convention at {', '.join(bad)}.",
                    column,
                    fix=conventions.suggest(name),
                )
        pk = t.primary_key
        if not pk:
            add(WARNING, "keys", t.name, "No primary key. Rows cannot be told apart and the copy cannot be checked row by row.")
        elif len(pk) > 1:
            add(INFO, "keys", t.name, f"Composite primary key ({', '.join(pk)}).")
        else:
            key = t.column(pk[0])
            expected = conventions.expected_pk(t.name)
            if expected and pk[0] != expected:
                add(WARNING, "naming", t.name, f"Primary key should be named {expected}.", pk[0], fix=expected)
            if key and key.type not in INTEGERS:
                add(
                    WARNING,
                    "types",
                    t.name,
                    f"Primary key is {key.native or key.type}, not an integer.",
                    pk[0],
                    fix="Ferry creates it as an integer when every value is a whole number.",
                    auto=key.type in ("decimal", "float"),
                )
        names = {c.name for c in t.columns}
        for required in conventions.required_columns:
            if required not in names:
                add(WARNING, "naming", t.name, f"Missing the house column {required}.", fix=f"Add {required}.")
        for c in t.columns:
            if c.type == "other":
                add(WARNING, "types", t.name, f"Type {c.native} is unknown; it will be copied as long text.", c.name)
            if c.unique and c.nullable:
                add(
                    INFO,
                    "keys",
                    t.name,
                    "Unique but nullable: several empty values are allowed, as in Access.",
                    c.name,
                    fix="Ferry creates a filtered unique index on SQL Server to keep that behaviour.",
                    auto=True,
                )
        indexed = {col for ix in t.indexes for col in ix.columns}
        for c in t.columns:
            if c.name in indexed and c.type == "longtext" and target_engine in ("sqlserver", "mysql"):
                add(
                    WARNING,
                    "types",
                    t.name,
                    "Long text in an index: SQL Server and MySQL cannot index it.",
                    c.name,
                    fix="Ferry shortens the column to the longest length the index allows.",
                    auto=True,
                )
        for fk in t.foreign_keys:
            parent = by_name.get(fk.parent.lower())
            column = fk.columns[0] if len(fk.columns) == 1 else None
            if parent is None:
                add(CRITICAL, "integrity", t.name, f"Relation {fk.name} points to {fk.parent}, which is not in the database.", column)
                continue
            if fk.parent_columns != parent.primary_key:
                add(
                    WARNING,
                    "integrity",
                    t.name,
                    f"Relation {fk.name} points to {fk.parent}.{', '.join(fk.parent_columns)}, not to its primary key.",
                    column,
                )
            if not fk.enforced:
                add(
                    INFO,
                    "integrity",
                    t.name,
                    f"Relation {fk.name} was not enforced, so orphan rows are possible.",
                    column,
                    fix="Ferry keeps the index but does not create the foreign key unless you ask for it.",
                    auto=True,
                )
            if column and len(parent.primary_key) == 1:
                expected = conventions.expected_fk(parent.name, parent.primary_key[0])
                if expected and column != expected and not column.startswith(expected):
                    add(WARNING, "naming", t.name, f"Foreign key to {parent.name} should be named {expected}.", column, fix=expected)
                child_col, parent_col = t.column(column), parent.column(parent.primary_key[0])
                if (
                    child_col
                    and parent_col
                    and child_col.type != parent_col.type
                    and not (child_col.type in INTEGERS and parent_col.type in INTEGERS)
                ):
                    add(
                        WARNING,
                        "types",
                        t.name,
                        f"Type {child_col.native} differs from {parent.name}.{parent_col.name} ({parent_col.native}).",
                        column,
                    )
    order = load_order([t.name for t in tables], ((t.name, fk.parent) for t in tables for fk in t.foreign_keys))
    for cycle in order.cycles:
        add(
            WARNING,
            "integrity",
            cycle[0],
            f"Circular relations: {' → '.join(cycle)}.",
            fix="Ferry handles them: new tables get these foreign keys after the data, existing tables get these references filled last.",
            auto=True,
        )
    return found


def data(
    engine: Engine,
    tables: list[TableInfo],
    progress: Callable[[str], None] | None = None,
    sample_size: int = 5,
) -> tuple[list[Finding], dict[str, int]]:
    """Profiles every table with one aggregate query, plus one query per relation for orphans."""
    found: list[Finding] = []
    counts: dict[str, int] = {}
    with engine.connect() as conn:
        for t in tables:
            if progress:
                progress(t.name)
            try:
                rows, table_findings = profile(conn, t, tables, sample_size, engine.dialect.name)
            except sa.exc.DBAPIError as exc:
                found.append(Finding(CRITICAL, "data", t.name, f"The table cannot be read: {str(exc.orig)[:200]}"))
                continue
            counts[t.name] = rows
            found += table_findings
    return found, counts


def _table(t: TableInfo) -> sa.TableClause:
    return sa.table(t.name, *(sa.column(c.name) for c in t.columns))


def profile(conn: Connection, t: TableInfo, everything: list[TableInfo], sample_size: int, dialect: str) -> tuple[int, list[Finding]]:
    table = _table(t)
    col = table.c
    checks: dict[str, Any] = {"rows": sa.func.count()}
    pk = t.primary_key[0] if len(t.primary_key) == 1 else None
    if pk:
        checks["pk_null"] = col[pk].is_(None)
        if t.column(pk) and t.column(pk).type in INTEGERS:  # type: ignore[union-attr]
            checks["pk_zero"] = col[pk] == 0
    fk_columns = {fk.columns[0] for fk in t.foreign_keys if len(fk.columns) == 1}
    for c in t.columns:
        name = c.name
        checks[f"null:{name}"] = col[name].is_(None)
        if c.type in TEXTS:
            checks[f"spaces:{name}"] = sa.or_(col[name].like(" %"), col[name].like("% "))
            checks[f"empty:{name}"] = col[name] == ""
            if c.length:
                checks[f"full:{name}"] = sa.func.char_length(col[name]) >= c.length
        if name in fk_columns and c.type in INTEGERS:
            checks[f"zero:{name}"] = col[name] == 0
    values = aggregate(conn, table, checks, dialect)
    rows = int(values.pop("rows") or 0)
    found: list[Finding] = []
    add = lambda *a, **k: found.append(Finding(*a, **k))  # noqa: E731
    if rows == 0:
        add(INFO, "data", t.name, "The table is empty.")
        return 0, found
    if pk:
        if n := values.get("pk_null"):
            add(CRITICAL, "data", t.name, f"{n:,} rows without a primary key value.", pk)
        if n := values.get("pk_zero"):
            add(WARNING, "data", t.name, f"{n:,} rows with primary key 0.", pk)
        dupes = duplicates(conn, table, pk, sample_size)
        if dupes:
            add(CRITICAL, "data", t.name, f"Repeated primary key values: {len(dupes)} found.", pk, sample=", ".join(map(str, dupes)))
    for c in t.columns:
        nulls = values.get(f"null:{c.name}", 0)
        if nulls == rows and not c.primary_key:
            add(INFO, "data", t.name, "Always empty: the column may be unused.", c.name)
        elif nulls and not c.nullable and not c.primary_key:
            add(CRITICAL, "data", t.name, f"{nulls:,} empty values in a required column.", c.name)
        if n := values.get(f"spaces:{c.name}"):
            add(WARNING, "data", t.name, f"{n:,} values start or end with spaces.", c.name, fix="Trim them before or after moving.")
        if (n := values.get(f"empty:{c.name}")) and not c.nullable:
            add(WARNING, "data", t.name, f"{n:,} empty strings in a required column.", c.name)
        filled = values.get(f"full:{c.name}", 0)
        if filled and filled < (rows - nulls) / 2:
            add(WARNING, "data", t.name, f"{filled:,} values fill all {c.length} characters; they may have been cut already.", c.name)
        if n := values.get(f"zero:{c.name}"):
            add(
                WARNING,
                "data",
                t.name,
                f"{n:,} references with value 0 instead of empty.",
                c.name,
                fix="Ferry can leave them as they are; set them to empty if 0 means none.",
            )
    by_name = {x.name.lower(): x for x in everything}
    for fk in t.foreign_keys:
        parent = by_name.get(fk.parent.lower())
        if parent is None or len(fk.columns) != 1:
            continue
        orphans = orphan_values(conn, table, fk.columns[0], _table(parent), fk.parent_columns[0], sample_size)
        if orphans:
            total, sample = orphans
            severity = CRITICAL if fk.enforced else WARNING
            add(
                severity,
                "integrity",
                t.name,
                f"{rows_text(total)} to a {parent.name} that does not exist.",
                fk.columns[0],
                fix="Fix them in the source, or leave the relation unenforced.",
                sample=", ".join(map(str, sample)),
            )
    found += shapes(conn, t, table)
    if rows >= LARGE_TABLE and not t.indexes:
        add(
            WARNING,
            "performance",
            t.name,
            f"{rows:,} rows and no index besides the primary key.",
            fix="Add indexes on the columns used to search.",
        )
    return rows, found


def rows_text(n: int) -> str:
    return "1 row points" if n == 1 else f"{n:,} rows point"


def _reads(convert: Callable[[Any], Any], value: Any) -> bool:
    try:
        convert(value)
    except (Unconvertible, ValueError, TypeError, ArithmeticError):
        return False
    return True


def shapes(conn: Connection, t: TableInfo, table: sa.TableClause) -> list[Finding]:
    """What the values look like, from the first rows: dates kept as text, mis-encoded text, Yes/No as -1."""
    columns = [c for c in t.columns if (c.type in TEXTS or c.type in INTEGERS) and not c.primary_key]
    if not columns:
        return []
    rows = conn.execute(sa.select(*(table.c[c.name] for c in columns)).limit(SHAPE_ROWS)).all()
    found: list[Finding] = []
    for n, c in enumerate(columns):
        values = [r[n] for r in rows if r[n] not in (None, "")]
        if not values:
            continue
        if c.type in INTEGERS:
            if -1 in values and set(values) <= {-1, 0}:
                found.append(
                    Finding(
                        INFO,
                        "data",
                        t.name,
                        "Yes/No kept as -1 and 0, the Access way.",
                        c.name,
                        fix="Map it to a boolean column; Ferry reads -1 as yes.",
                        auto=True,
                    )
                )
            continue
        texts = [str(v) for v in values]
        if broken := [v for v in texts if repair_text(v) != v]:
            found.append(
                Finding(
                    WARNING,
                    "data",
                    t.name,
                    f"{len(broken)} of the first {len(rows)} values look mis-encoded.",
                    c.name,
                    fix="Ferry repairs them while moving.",
                    auto=True,
                    sample=broken[0][:60],
                )
            )
        if c.type == "text" and any(ch.isdigit() for ch in texts[0]):
            misses = [v for v in texts if not _reads(to_datetime, v)]
            if len(misses) <= len(texts) * 0.1:
                tail = f"; {len(misses)} of the first {len(texts)} do not read as a date" if misses else ""
                found.append(
                    Finding(
                        WARNING,
                        "types",
                        t.name,
                        f"Dates kept as text{tail}.",
                        c.name,
                        fix="Map it to a date column; Ferry converts what reads and counts the rest.",
                        sample=", ".join(list(dict.fromkeys(misses))[:3]),
                    )
                )
    return found


def aggregate(conn: Connection, table: sa.TableClause, checks: dict[str, Any], dialect: str) -> dict[str, int]:
    """One query on most engines. Access does not know CASE, so it gets one count per check."""
    if dialect == "access":
        out = {"rows": conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one()}
        for key, condition in checks.items():
            if key != "rows":
                out[key] = conn.execute(sa.select(sa.func.count()).select_from(table).where(condition)).scalar_one()
        return {k: int(v or 0) for k, v in out.items()}
    columns = [checks["rows"].label("rows")]
    labels = {}
    for n, (key, condition) in enumerate(checks.items()):
        if key != "rows":
            labels[f"c{n}"] = key
            columns.append(sa.func.sum(sa.case((condition, 1), else_=0)).label(f"c{n}"))
    row = conn.execute(sa.select(*columns).select_from(table)).one()._mapping
    return {"rows": int(row["rows"] or 0), **{key: int(row[label] or 0) for label, key in labels.items()}}


def duplicates(conn: Connection, table: sa.TableClause, pk: str, limit: int) -> list[Any]:
    query = sa.select(table.c[pk]).where(table.c[pk].is_not(None)).group_by(table.c[pk]).having(sa.func.count() > 1)
    return list(conn.execute(query.limit(limit)).scalars())


def orphan_values(
    conn: Connection, child: sa.TableClause, column: str, parent: sa.TableClause, key: str, limit: int
) -> tuple[int, list[Any]] | None:
    missing = sa.and_(child.c[column].is_not(None), ~sa.exists().where(parent.c[key] == child.c[column]))
    total = int(conn.execute(sa.select(sa.func.count()).select_from(child).where(missing)).scalar_one())
    if not total:
        return None
    sample: list[Any] = list(conn.execute(sa.select(child.c[column]).where(missing).distinct().limit(limit)).scalars())
    return total, sample
