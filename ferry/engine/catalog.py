"""Reads the structure of a database: tables, columns, keys, relations and indexes.

Every engine goes through SQLAlchemy's inspector. Microsoft Access needs two extras the
inspector does not give: relations (with whether Access enforced them) and indexes. They come
from the ODBC catalog, and every cursor is closed as soon as it is read, because Access has a
small limit of open client tasks and fails in the middle of a capture when it is exceeded.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import partial
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from ferry.engine.model import Column, ForeignKey, Index, TableInfo

SYSTEM_PREFIXES = ("msys", "~", "sys", "sqlite_")


def generic(type_: Any) -> str:
    """The family of a reflected type, from SQLAlchemy's classes first and its name second."""
    t = type_
    if isinstance(t, sa.Boolean) or (type(t).__name__ == "TINYINT" and getattr(t, "display_width", None) == 1):
        return "bool"  # MySQL keeps BOOLEAN as TINYINT(1)
    if isinstance(t, sa.BigInteger):
        return "bigint"
    if isinstance(t, sa.SmallInteger):
        return "smallint"
    if isinstance(t, sa.Integer):
        return "int"
    if isinstance(t, sa.Float):
        return "float"
    if isinstance(t, sa.Numeric):
        return "decimal"
    if isinstance(t, sa.DateTime):
        return "datetime"
    if isinstance(t, sa.Date):
        return "date"
    if isinstance(t, sa.Time):
        return "time"
    if isinstance(t, sa.Uuid):
        return "guid"
    if isinstance(t, (sa.Text, sa.UnicodeText)):
        return "longtext"
    if isinstance(t, sa.String):
        length = getattr(t, "length", None)
        return "longtext" if length is None or length > 4000 else "text"
    if isinstance(t, sa.LargeBinary | sa.types._Binary):
        return "binary"
    return by_name(str(t))


def by_name(native: str) -> str:
    n = native.upper()
    rules = [
        (("BIT", "YESNO", "BOOL", "LOGICAL"), "bool"),
        (("BIGINT", "INT8"), "bigint"),
        (("SMALLINT", "TINYINT", "BYTE", "INT2"), "smallint"),
        (("COUNTER", "AUTOINCREMENT", "INTEGER", "INT", "LONG"), "int"),
        (("CURRENCY", "MONEY", "DECIMAL", "NUMERIC"), "decimal"),
        (("DOUBLE", "FLOAT", "REAL", "SINGLE"), "float"),
        (("DATETIME", "TIMESTAMP", "SMALLDATETIME"), "datetime"),
        (("DATE",), "date"),
        (("TIME",), "time"),
        (("GUID", "UNIQUEIDENTIFIER", "UUID"), "guid"),
        (("MEMO", "LONGCHAR", "LONGTEXT", "NTEXT", "TEXT", "CLOB", "MAX"), "longtext"),
        (("CHAR", "STRING"), "text"),
        (("BINARY", "BLOB", "IMAGE", "OLE", "BYTEA"), "binary"),
    ]
    for names, family in rules:
        if any(name in n for name in names):
            return family
    return "other"


def column_from(raw: dict[str, Any], primary: set[str]) -> Column:
    t = raw["type"]
    length = getattr(t, "length", None)
    family = generic(t)
    return Column(
        name=raw["name"],
        type=family,
        native=str(t),
        length=length if family == "text" else None,
        precision=getattr(t, "precision", None) if family == "decimal" else None,
        scale=getattr(t, "scale", None) if family == "decimal" else None,
        nullable=bool(raw.get("nullable", True)) and raw["name"] not in primary,
        primary_key=raw["name"] in primary,
        autoincrement=raw.get("autoincrement") is True or "COUNTER" in str(t).upper(),
        default=str(raw["default"])[:255] if raw.get("default") is not None else None,
    )


def is_system(name: str) -> bool:
    return name.lower().startswith(SYSTEM_PREFIXES)


def table_names(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        return sorted(n for n in sa.inspect(conn).get_table_names() if not is_system(n))


def read(
    engine: Engine,
    only: Iterable[str] | None = None,
    count_rows: bool = True,
    progress: Callable[[str], None] | None = None,
) -> list[TableInfo]:
    """The structure of the chosen tables. Tables not chosen are never touched, not even read."""
    wanted = {n.lower() for n in only} if only is not None else None
    with engine.connect() as conn:
        inspector = sa.inspect(conn)
        names = [n for n in sorted(inspector.get_table_names()) if not is_system(n)]
        names = [n for n in names if wanted is None or n.lower() in wanted]
        access = engine.dialect.name == "access"
        relations = access_relations(conn) if access else {}
        indexes = access_indexes(conn, names) if access else {}
        tables = []
        for name in names:
            if progress:
                progress(name)
            primary = set(_safe(partial(primary_key, inspector, name), []))
            columns = [column_from(dict(c), primary) for c in inspector.get_columns(name)]
            table = TableInfo(name, columns)
            if access:
                table.foreign_keys = relations.get(name, [])
                table.indexes = indexes.get(name, [])
            else:
                table.foreign_keys = [
                    ForeignKey(
                        name=fk.get("name") or f"fk_{name}_{'_'.join(fk['constrained_columns'])}",
                        columns=fk["constrained_columns"],
                        parent=fk["referred_table"],
                        parent_columns=fk["referred_columns"],
                        on_delete=(fk.get("options") or {}).get("ondelete"),
                        on_update=(fk.get("options") or {}).get("onupdate"),
                    )
                    for fk in inspector.get_foreign_keys(name)
                    if fk.get("referred_table")
                ]
                table.indexes = [
                    Index(ix["name"] or f"ix_{name}_{n}", [c for c in ix["column_names"] if c], bool(ix["unique"]))
                    for n, ix in enumerate(inspector.get_indexes(name))
                    if ix.get("column_names") and all(ix["column_names"])
                ]
                table.indexes += [
                    Index(uq["name"] or f"uq_{name}_{n}", uq["column_names"], True)
                    for n, uq in enumerate(_safe(partial(inspector.get_unique_constraints, name), []))
                    if uq["column_names"] and not any(i.columns == uq["column_names"] for i in table.indexes)
                ]
            table.indexes = [i for i in table.indexes if i.columns != table.primary_key]
            for ix in table.indexes:
                if ix.unique and len(ix.columns) == 1 and (col := table.column(ix.columns[0])):
                    col.unique = True
            if count_rows:
                table.rows = count(conn, name)
            tables.append(table)
    return tables


def count(conn: Connection, name: str) -> int | None:
    try:
        return int(conn.execute(sa.select(sa.func.count()).select_from(sa.table(name))).scalar_one())
    except sa.exc.DBAPIError:
        return None


def primary_key(inspector: Any, table: str) -> list[str]:
    return list(inspector.get_pk_constraint(table)["constrained_columns"])


def _safe(read_: Callable[[], Any], fallback: Any) -> Any:
    try:
        return read_()
    except (NotImplementedError, sa.exc.DBAPIError):
        return fallback


# Microsoft Access extras. MSysRelationships needs read permission on system tables; when it is
# missing the capture goes on without relations and says so.

REL_UNIQUE, REL_NOT_ENFORCED, REL_CASCADE_UPDATE, REL_CASCADE_DELETE = 0x1, 0x2, 0x100, 0x1000


def relation_rows_to_keys(rows: Iterable[tuple[Any, ...]]) -> dict[str, list[ForeignKey]]:
    """Rows of MSysRelationships (szRelationship, szObject, szColumn, szReferencedObject,
    szReferencedColumn, grbit, icolumn) grouped into foreign keys per child table."""
    grouped: dict[str, ForeignKey] = {}
    children: dict[str, str] = {}
    for name, child, column, parent, parent_column, grbit, _position in sorted(rows, key=lambda r: (r[0], r[6])):
        key = grouped.get(name)
        if key is None:
            flags = int(grbit or 0)
            key = grouped[name] = ForeignKey(
                name=name,
                columns=[],
                parent=parent,
                parent_columns=[],
                enforced=not flags & REL_NOT_ENFORCED,
                on_delete="CASCADE" if flags & REL_CASCADE_DELETE else None,
                on_update="CASCADE" if flags & REL_CASCADE_UPDATE else None,
            )
            children[name] = child
        key.columns.append(column)
        key.parent_columns.append(parent_column)
    out: dict[str, list[ForeignKey]] = {}
    for name, key in grouped.items():
        out.setdefault(children[name], []).append(key)
    return out


def access_relations(conn: Connection) -> dict[str, list[ForeignKey]]:
    cursor = conn.connection.dbapi_connection.cursor()  # type: ignore[union-attr]
    try:
        cursor.execute(
            "SELECT szRelationship, szObject, szColumn, szReferencedObject, szReferencedColumn, grbit, icolumn FROM MSysRelationships"
        )
        return relation_rows_to_keys(cursor.fetchall())
    except Exception:
        return {}
    finally:
        cursor.close()


def access_indexes(conn: Connection, tables: list[str]) -> dict[str, list[Index]]:
    out: dict[str, list[Index]] = {}
    for table in tables:
        cursor = conn.connection.dbapi_connection.cursor()  # type: ignore[union-attr]
        try:
            rows = cursor.statistics(table).fetchall()
        except Exception:
            rows = []
        finally:
            cursor.close()
        out[table] = index_rows(rows)
    return out


def index_rows(rows: Iterable[Any]) -> list[Index]:
    """ODBC SQLStatistics rows: non_unique at 3, index_name at 5, ordinal at 7, column at 8."""
    grouped: dict[str, Index] = {}
    for row in sorted((r for r in rows if r[5] and r[8]), key=lambda r: (r[5], r[7])):
        index = grouped.setdefault(row[5], Index(row[5], [], not bool(row[3])))
        index.columns.append(row[8])
    return [i for i in grouped.values() if i.name.lower() != "primarykey"]
