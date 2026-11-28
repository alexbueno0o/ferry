"""Runs a plan: creates the target schema, copies every table in order and checks the result.

The copy streams the source in batches and writes each batch in its own transaction. When a
batch is refused, its rows are retried one by one so a single bad row never stops a table: it is
counted, the first ones are shown with the reason, and the rest of the table goes on.

In bulk mode (the default when Ferry creates the schema) tables are created with their primary
keys only; indexes and foreign keys come after the data, which is faster and lets circular
relations load at all.
"""

from __future__ import annotations

import time
import warnings
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.schema import AddConstraint, CreateIndex, CreateTable

from ferry.engine.connect import first_line
from ferry.engine.convert import Converter
from ferry.engine.model import Plan, TableMap
from ferry.engine.schema import Schema, build

SHOWN_FAILURES = 3


class Reporter(Protocol):
    def event(self, level: str, phase: str, message: str, table: str | None = None) -> None: ...
    def table(self, name: str, **values: Any) -> None: ...
    def cancelled(self) -> bool: ...


class Cancelled(Exception):
    pass


@dataclass
class Result:
    tables: int = 0
    rows_read: int = 0
    rows_written: int = 0
    rows_failed: int = 0
    errors: int = 0
    warnings: int = 0
    seconds: float = 0.0
    fatal: bool = False
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.errors == 0

    @property
    def status(self) -> str:
        """done, partial (it finished but some rows or keys were refused) or failed (it stopped)."""
        return "failed" if self.fatal else ("done" if self.ok else "partial")


class Migration:
    def __init__(self, plan: Plan, source: Engine, target: Engine, reporter: Reporter) -> None:
        self.plan = plan
        self.source = source
        self.target = target
        self.report = reporter
        self.result = Result()
        self.engine = {"mssql": "sqlserver"}.get(target.dialect.name, target.dialect.name)
        self.schema: Schema = build(plan, self.engine)
        self.tables: dict[str, sa.Table] = {}
        self.order = sorted(plan.tables, key=lambda t: t.order)
        self.deferred = self.deferred_columns()
        self.pending: dict[str, list[tuple[Any, dict[str, Any]]]] = {}

    def deferred_columns(self) -> dict[str, list[str]]:
        """References to a table loaded later (or to the same table) cannot be inserted yet when the
        target enforces them. They are inserted empty and filled once every table is in."""
        if self.plan.create_schema:
            return {}
        position = {tm.target: tm.order for tm in self.order}
        out: dict[str, list[str]] = {}
        for tm in self.order:
            info = self.plan.target_table(tm.target)
            for fk in info.foreign_keys:
                column = info.column(fk.columns[0]) if len(fk.columns) == 1 else None
                if column and fk.parent in position and position[fk.parent] >= position[tm.target] and column.nullable:
                    out.setdefault(tm.target, []).append(column.name)
        return out

    def event(self, level: str, phase: str, message: str, table: str | None = None) -> None:
        if level == "error":
            self.result.errors += 1
            self.result.problems.append(f"{table + ': ' if table else ''}{message}")
        elif level == "warning":
            self.result.warnings += 1
        self.report.event(level, phase, message, table)

    def run(self, data: bool = True) -> Result:
        started = time.perf_counter()
        try:
            self.prepare()
            if data:
                for tm in self.order:
                    if self.report.cancelled():
                        raise Cancelled()
                    self.copy(tm)
                self.fill_deferred()
            if self.plan.create_schema:
                self.finish_schema()
            self.reset_sequences()
        except Cancelled:
            self.event("warning", "run", "Stopped on request. Tables already copied stay in the target.")
        except Exception as exc:
            self.result.fatal = True
            self.event("error", "run", f"The run stopped: {first_line(exc)}")
        self.result.seconds = round(time.perf_counter() - started, 1)
        r = self.result
        summary = f"{r.tables} tables, {r.rows_written:,} of {r.rows_read:,} rows written in {r.seconds:,} s"
        self.report.event("info", "run", f"Finished: {summary}, {r.errors} errors, {r.warnings} warnings.")
        return r

    # Schema

    def prepare(self) -> None:
        existing = set(sa.inspect(self.target).get_table_names())
        names = [tm.target for tm in self.order]
        if self.plan.create_schema:
            present = [n for n in names if n in existing]
            if present and self.plan.drop_existing:
                self.drop(present)
            elif present:
                raise RuntimeError(
                    f"{len(present)} tables already exist in the target ({', '.join(present[:5])}). Allow dropping them or map onto them."
                )
            with self.target.begin() as conn:
                for name in names + [n for n in self.schema.tables if n not in names]:
                    conn.execute(CreateTable(self.schema.tables[name]))
            self.tables = dict(self.schema.tables)
            self.event("info", "schema", f"{len(self.tables)} tables created with their primary keys.")
            if not self.plan.bulk:
                for index in self.schema.indexes:
                    self.ddl(CreateIndex(index), "index", index.table.name if index.table is not None else None, f"Index {index.name}")
        else:
            missing = [n for n in names if n not in existing]
            if missing:
                raise RuntimeError(f"Tables missing in the target: {', '.join(missing)}.")
            meta = sa.MetaData()
            meta.reflect(self.target, only=names)
            self.tables = dict(meta.tables)
        cleared = [tm.target for tm in reversed(self.order) if tm.clear and not self.plan.create_schema]
        if cleared:
            with self.loading() as conn:
                for name in cleared:
                    deleted = conn.execute(self.tables[name].delete()).rowcount
                    self.event("info", "clear", f"{deleted:,} existing rows deleted.", name)

    def drop(self, names: list[str]) -> None:
        meta = sa.MetaData()
        meta.reflect(self.target, only=names)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", sa.exc.SAWarning)
            meta.drop_all(self.target)
        self.event("warning", "schema", f"{len(names)} existing tables dropped: {', '.join(names)}.")

    def finish_schema(self) -> None:
        for index in self.schema.indexes if self.plan.bulk else []:
            self.ddl(CreateIndex(index), "index", index.table.name if index.table is not None else None, f"Index {index.name}")
        for fk in self.schema.foreign_keys:
            self.ddl(AddConstraint(fk), "keys", fk.table.name, f"Foreign key {fk.name}")
        if self.engine == "sqlite":
            self.check_sqlite_keys()
        for note in self.schema.notes:
            self.event("info", "schema", note)
        inline = sum(len(t.foreign_key_constraints) for t in self.schema.tables.values())
        self.event("info", "schema", f"{len(self.schema.indexes)} indexes and {len(self.schema.foreign_keys) + inline} foreign keys done.")

    def check_sqlite_keys(self) -> None:
        """SQLite keeps its foreign keys inline and loads with them off; this is where orphans show."""
        with self.target.connect() as conn:
            found = Counter((r[0], r[2]) for r in conn.exec_driver_sql("PRAGMA foreign_key_check"))
        for (table, parent), n in sorted(found.items()):
            if table in self.tables:
                self.event(
                    "error", "keys", f"{n:,} {'row points' if n == 1 else 'rows point'} to {parent} records that do not exist.", table
                )

    @contextmanager
    def loading(self) -> Iterator[Connection]:
        """A write transaction. New SQLite tables carry their foreign keys inline, so checking
        them is switched off while loading, as other engines do by adding the keys at the end."""
        with self.target.begin() as conn:
            if self.engine == "sqlite" and self.plan.create_schema:
                conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
            yield conn

    def ddl(self, statement: Any, phase: str, table: str | None, label: str) -> None:
        try:
            with self.target.begin() as conn:
                conn.execute(statement)
        except sa.exc.DBAPIError as exc:
            hint = " Some rows point to records that do not exist." if phase == "keys" else ""
            self.event("error", phase, f"{label} could not be created: {first_line(exc)}.{hint}", table)

    def reset_sequences(self) -> None:
        """PostgreSQL keeps counting from 1 after explicit ids were inserted; move each sequence past them."""
        if self.engine != "postgresql":
            return
        with self.target.begin() as conn:
            quote = conn.dialect.identifier_preparer.quote
            for name, table in self.tables.items():
                for col in table.primary_key.columns:
                    sequence = conn.execute(sa.text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": quote(name), "c": col.name}).scalar()
                    if sequence:
                        top = f"COALESCE((SELECT MAX({quote(col.name)}) FROM {quote(name)}), 0) + 1"
                        conn.execute(sa.text(f"SELECT setval(:s, {top}, false)"), {"s": sequence})

    # Data

    def copy(self, tm: TableMap) -> None:
        started = time.perf_counter()
        target = self.tables[tm.target]
        info = self.plan.target_table(tm.target)
        mapped = [m for m in tm.columns if m.source and m.target in target.c]
        constants = {m.target: m.constant for m in tm.columns if not m.source and m.constant not in (None, "") and m.target in target.c}
        converter = Converter([c for c in info.columns if c.name in target.c])
        source = sa.table(tm.source, *(sa.column(m.source) for m in mapped if m.source))
        query = sa.select(*(source.c[m.source].label(m.target) for m in mapped if m.source))
        with self.source.connect() as sconn:
            total = int(sconn.execute(sa.select(sa.func.count()).select_from(source)).scalar_one())
        self.report.table(tm.target, status="running", rows_source=total, source=tm.source)
        read = written = failed = 0
        shown = 0
        identity = self.identity_column(target, {m.target for m in mapped} | set(constants))
        later = [c for c in self.deferred.get(tm.target, []) if c in {m.target for m in mapped}]
        key = [c.name for c in target.primary_key.columns]
        if later and len(key) != 1:
            self.event("warning", "data", f"References in {', '.join(later)} cannot be delayed without a single-column key.", tm.target)
            later = []
        if later:
            self.event("info", "data", f"{', '.join(later)} point to a table loaded later; filled at the end.", tm.target)
        with self.source.connect() as sconn:
            result = sconn.execution_options(stream_results=True, max_row_buffer=self.plan.batch_size).execute(query)
            for batch in batches(result, self.plan.batch_size):
                if self.report.cancelled():
                    raise Cancelled()
                rows = [
                    {**converter.row(dict(r)), **{k: converter.value(k, v) if k in converter.columns else v for k, v in constants.items()}}
                    for r in batch
                ]
                read += len(rows)
                for row in rows if later else ():
                    values = {c: row[c] for c in later if row.get(c) is not None}
                    if values:
                        self.pending.setdefault(tm.target, []).append((row[key[0]], values))
                        row.update(dict.fromkeys(values))
                ok, bad = self.write(target, rows, identity)
                written += ok
                for row, error in bad:
                    failed += 1
                    if shown < SHOWN_FAILURES:
                        shown += 1
                        which = ", ".join(f"{k} {row.get(k)}" for k in (key or list(row)[:2]))
                        self.event("error", "data", f"Row with {which} refused: {error}", tm.target)
                self.report.table(tm.target, rows_read=read, rows_written=written, rows_failed=failed)
        if failed > shown:
            self.event("error", "data", f"{failed - shown:,} more rows refused for the same kind of reason.", tm.target)
        for line in converter.summary():
            self.event("warning", "data", line, tm.target)
        seconds = time.perf_counter() - started
        status = "failed" if failed else "done"
        message = f"{written:,} of {total:,} rows in {seconds:.1f} s ({written / seconds if seconds else 0:,.0f} rows/s)"
        if read != total:
            self.event("warning", "verify", f"Read {read:,} rows but the source counted {total:,}; it changed during the copy.", tm.target)
        self.report.table(
            tm.target, status=status, rows_read=read, rows_written=written, rows_failed=failed, seconds=round(seconds, 2), message=message
        )
        self.event("error" if failed else "info", "data", message, tm.target)
        r = self.result
        r.tables += 1
        r.rows_read += read
        r.rows_written += written
        r.rows_failed += failed

    def fill_deferred(self) -> None:
        for name, items in self.pending.items():
            table = self.tables[name]
            key = table.primary_key.columns.values()[0]
            failed = 0
            for column in self.deferred[name]:
                rows = [{"_key": k, "_value": v[column]} for k, v in items if column in v]
                statement = table.update().where(key == sa.bindparam("_key")).values({column: sa.bindparam("_value")})
                for start in range(0, len(rows), self.plan.batch_size):
                    chunk = rows[start : start + self.plan.batch_size]
                    try:
                        with self.loading() as conn:
                            conn.execute(statement, chunk)
                    except sa.exc.DBAPIError:
                        for one in chunk:
                            try:
                                with self.loading() as conn:
                                    conn.execute(statement, [one])
                            except sa.exc.DBAPIError:
                                failed += 1
            total = sum(len(v) for _, v in items)
            level = "error" if failed else "info"
            self.event(
                level,
                "data",
                f"{total - failed:,} delayed references filled"
                + (f", {failed:,} refused: they point to rows that do not exist." if failed else "."),
                name,
            )
        self.pending.clear()

    def identity_column(self, table: sa.Table, columns: set[str]) -> str | None:
        """SQL Server refuses explicit values in an IDENTITY column unless IDENTITY_INSERT is on."""
        if self.engine != "sqlserver":
            return None
        for col in table.primary_key.columns:
            if col.name in columns and (col.autoincrement is True or getattr(col, "identity", None) is not None):
                return col.name
        return None

    def write(self, table: sa.Table, rows: list[dict[str, Any]], identity: str | None) -> tuple[int, list[tuple[dict[str, Any], str]]]:
        if not rows:
            return 0, []
        try:
            with self.loading() as conn:
                self._identity(conn, table, identity, True)
                conn.execute(table.insert(), rows)
                self._identity(conn, table, identity, False)
            return len(rows), []
        except sa.exc.DBAPIError:
            pass
        ok, bad = 0, []
        for row in rows:
            try:
                with self.loading() as conn:
                    self._identity(conn, table, identity, True)
                    conn.execute(table.insert(), [row])
                    self._identity(conn, table, identity, False)
                ok += 1
            except sa.exc.DBAPIError as exc:
                bad.append((row, first_line(exc)))
        return ok, bad

    @staticmethod
    def _identity(conn: Connection, table: sa.Table, identity: str | None, on: bool) -> None:
        if identity:
            conn.exec_driver_sql(f"SET IDENTITY_INSERT {conn.dialect.identifier_preparer.format_table(table)} {'ON' if on else 'OFF'}")


def log_line(level: str, phase: str | None, message: str, table: str | None = None) -> str:
    """One line of a run log, the same in Ferry and on the command line."""
    return f"[{level.upper():7}] [{phase or '':6}] {table + ': ' if table else ''}{message}"


def batches(result: Any, size: int) -> Iterator[list[Any]]:
    for part in result.mappings().partitions(size):
        yield list(part)
