"""The target schema as SQLAlchemy objects, with the rules each engine needs.

Lessons from moving real Access databases to SQL Server are encoded here:
text in an index is shortened to what the engine can index, unique columns that allow empty
values become filtered unique indexes on SQL Server (Access allows many empty values, SQL Server
only one), unique indexes that repeat the primary key are dropped, identical indexes are created
once, relations Access did not enforce get an index but no foreign key, and every foreign key gets
an index of its own.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import mssql, mysql, oracle, postgresql, sqlite
from sqlalchemy.schema import AddConstraint, CreateIndex, CreateTable

from ferry.engine.model import Column, Index, Plan, TableInfo

DIALECTS = {"sqlserver": mssql, "postgresql": postgresql, "mysql": mysql, "sqlite": sqlite, "oracle": oracle}
INDEX_TEXT_LIMIT = {"sqlserver": 450, "mysql": 768}
NAME_LIMIT = 60


@dataclass
class Schema:
    metadata: sa.MetaData
    tables: dict[str, sa.Table]
    indexes: list[sa.Index] = field(default_factory=list)
    foreign_keys: list[sa.ForeignKeyConstraint] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    copies: dict[str, sa.Table] = field(default_factory=dict)


def short(name: str) -> str:
    if len(name) <= NAME_LIMIT:
        return name
    return f"{name[: NAME_LIMIT - 9]}_{hashlib.sha1(name.encode()).hexdigest()[:8]}"


def column_type(c: Column, engine: str, indexed: bool, notes: list[str], table: str) -> sa.types.TypeEngine:
    family = c.type
    if family in ("text", "longtext", "other"):
        length = c.length if family == "text" else None
        limit = INDEX_TEXT_LIMIT.get(engine)
        if indexed and limit and (length is None or length > limit):
            notes.append(f"{table}.{c.name} is indexed, so it is created as text of {limit} characters.")
            return sa.Unicode(limit)
        if length and length <= 4000:
            return sa.Unicode(length)
        return sa.UnicodeText()
    datetime_type = sa.DateTime().with_variant(mssql.DATETIME2(), "mssql")
    types: dict[str, sa.types.TypeEngine[Any]] = {
        "int": sa.Integer(),
        "bigint": sa.BigInteger(),
        "smallint": sa.SmallInteger(),
        "decimal": sa.Numeric(c.precision or 19, c.scale if c.scale is not None else 4),
        "float": sa.Float(),
        "bool": sa.Boolean(),
        "date": sa.Date(),
        "datetime": datetime_type,
        "time": sa.Time(),
        "binary": sa.LargeBinary(),
        "guid": sa.Uuid(as_uuid=False),
    }
    return types[family]


def build(plan: Plan, engine: str | None = None) -> Schema:
    engine = engine or plan.target_engine
    metadata = sa.MetaData()
    schema = Schema(metadata, {})
    for info in plan.target:
        schema.tables[info.name] = build_table(info, metadata, engine, schema)
    copies = sa.MetaData()
    schema.copies = {name: table.to_metadata(copies) for name, table in schema.tables.items()}
    for info in plan.target:
        add_foreign_keys(info, schema, engine, plan.unenforced_foreign_keys)
    return schema


def build_table(info: TableInfo, metadata: sa.MetaData, engine: str, schema: Schema) -> sa.Table:
    indexed = {c for ix in info.indexes for c in ix.columns} | {c for fk in info.foreign_keys for c in fk.columns}
    single_pk = len(info.primary_key) == 1
    columns = [
        sa.Column(
            c.name,
            column_type(c, engine, c.name in indexed, schema.notes, info.name),
            primary_key=c.primary_key,
            nullable=c.nullable and not c.primary_key,
            autoincrement=bool(c.autoincrement and single_pk and c.primary_key and c.type in ("int", "bigint")),
        )
        for c in info.columns
    ]
    table = sa.Table(info.name, metadata, *columns)
    seen: set[tuple[tuple[str, ...], bool]] = set()
    pk = tuple(info.primary_key)
    wanted = [*info.indexes, *(Index(f"ix_{info.name}_{'_'.join(fk.columns)}", list(fk.columns)) for fk in info.foreign_keys)]
    for ix in wanted:
        key = (tuple(ix.columns), ix.unique)
        if tuple(ix.columns) == pk or key in seen or (tuple(ix.columns), True) in seen:
            continue
        if not all(name in table.c for name in ix.columns):
            schema.notes.append(f"Index {ix.name} on {info.name} skipped: a column is not in the target.")
            continue
        seen.add(key)
        cols = [table.c[name] for name in ix.columns]
        options: dict[str, Any] = {}
        if ix.unique and engine == "sqlserver" and any(col.nullable for col in cols):
            options["mssql_where"] = sa.and_(*(col.is_not(None) for col in cols))
            schema.notes.append(f"{info.name}: unique index on {', '.join(ix.columns)} ignores empty values, as Access did.")
        schema.indexes.append(
            sa.Index(short(f"{'uq' if ix.unique else 'ix'}_{info.name}_{'_'.join(ix.columns)}"), *cols, unique=ix.unique, **options)
        )
    return table


def add_foreign_keys(info: TableInfo, schema: Schema, engine: str, unenforced: bool) -> None:
    table = schema.tables[info.name]
    for fk in info.foreign_keys:
        parent = schema.tables.get(fk.parent)
        if parent is None:
            schema.notes.append(f"{info.name}: relation to {fk.parent} skipped, that table is not migrated.")
            continue
        if not fk.enforced and not unenforced:
            continue
        if not all(c in table.c for c in fk.columns) or not all(c in parent.c for c in fk.parent_columns):
            schema.notes.append(f"{info.name}: relation {fk.name} skipped, a column is not in the target.")
            continue
        # SQLite cannot add a foreign key later, so it gets them inline; it does not enforce them while loading.
        # Elsewhere they live on a copy of the table, to be added with ALTER TABLE once the data is in.
        home, referred = (table, parent) if engine == "sqlite" else (schema.copies[info.name], schema.copies[fk.parent])
        constraint = sa.ForeignKeyConstraint(
            fk.columns,
            [referred.c[c] for c in fk.parent_columns],
            name=short(f"fk_{info.name}_{'_'.join(fk.columns)}"),
            ondelete=fk.on_delete,
            onupdate=fk.on_update,
        )
        home.append_constraint(constraint)
        if engine != "sqlite":
            schema.foreign_keys.append(constraint)


def script(plan: Plan, engine: str | None = None) -> str:
    """The whole target schema as SQL for one engine: tables, then indexes, then foreign keys."""
    engine = engine or plan.target_engine
    schema = build(plan, engine)
    dialect = DIALECTS[engine].dialect()
    order = [t.target for t in sorted(plan.tables, key=lambda t: t.order)]
    names = order + [n for n in schema.tables if n not in order]
    header = "\n".join([f"-- {plan.name}: schema for {engine}, generated by Ferry", *(f"-- {n}" for n in schema.notes)])
    parts = [str(CreateTable(schema.tables[n]).compile(dialect=dialect)).strip() for n in names]
    parts += [str(CreateIndex(ix).compile(dialect=dialect)).strip() for ix in schema.indexes]
    parts += [str(AddConstraint(fk).compile(dialect=dialect)).strip() for fk in schema.foreign_keys]
    return header + "\n\n" + ";\n\n".join(parts) + ";\n"
