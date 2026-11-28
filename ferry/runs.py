"""Runs of a plan in the background, reported live into Ferry's tables."""

from __future__ import annotations

import platform
import socket
import threading
import time
from datetime import timedelta
from importlib import metadata
from typing import Any

import sqlalchemy as sa
from keel.db import new_id, now
from keel.registry import Registry
from sqlalchemy.engine import Engine

from ferry.engine.connect import Target, open_engine
from ferry.engine.model import Plan
from ferry.engine.move import Migration, log_line

STALE = timedelta(minutes=3)
_stops: dict[int, float] = {}


def version() -> str:
    try:
        return metadata.version("ferry")
    except metadata.PackageNotFoundError:
        return "development"


def context(user: Any, ip: str, agent: str, plan: Plan) -> str:
    """Who started the run and from where. Written once at the top of the log, not on every line."""
    try:
        client = socket.gethostbyaddr(ip)[0] if ip else ""
    except OSError:
        client = ""
    host = socket.gethostname()
    try:
        server_ip = socket.gethostbyname(host)
    except OSError:
        server_ip = ""
    lines = [
        f"Started by: {user.name} <{user.email}>",
        f"From: {ip}{f' ({client})' if client else ''}",
        f"Browser: {agent[:200]}",
        f"Server: {host} {server_ip}".rstrip(),
        f"Software: Ferry {version()}, Python {platform.python_version()}, SQLAlchemy {sa.__version__}",
        f"Plan: {plan.name}, {plan.source_engine} to {plan.target_engine}, {len(plan.tables)} tables, batches of {plan.batch_size}",
    ]
    return "\n".join(lines)


def create(conn: sa.Connection, registry: Registry, plan_id: int, plan: Plan, user: int, info: str) -> int:
    t = registry.tables
    moment = now()
    run_id = new_id(
        conn.execute(
            t["fy_runs"]
            .insert()
            .values(
                plan_id=plan_id,
                kind="full",
                status="running",
                started_at=moment,
                heartbeat_at=moment,
                tables_total=len(plan.tables),
                tables_done=0,
                rows_read=0,
                rows_written=0,
                rows_failed=0,
                errors=0,
                warnings=0,
                stop_requested=False,
                context=info,
                created_at=moment,
                created_by=user,
                version=1,
                archived=False,
            )
        )
    )
    conn.execute(
        t["fy_run_tables"].insert(),
        [
            {
                "run_id": run_id,
                "table_name": tm.target,
                "source_name": tm.source,
                "position": tm.order,
                "status": "waiting",
                "rows_read": 0,
                "rows_written": 0,
                "rows_failed": 0,
                "created_at": moment,
                "created_by": user,
                "version": 1,
                "archived": False,
            }
            for tm in plan.tables
        ],
    )
    conn.execute(t["fy_plans"].update().where(t["fy_plans"].c.id == plan_id).values(status="running", last_run_at=moment))
    return run_id


class DatabaseReporter:
    """Writes progress through its own connections, so the page can read it while the run goes on."""

    def __init__(self, engine: Engine, registry: Registry, run_id: int, user: int) -> None:
        self.engine = engine
        self.registry = registry
        self.run_id = run_id
        self.user = user
        self._checked = 0.0
        self._stop = False

    def _write(self, statement: Any) -> None:
        """Short transactions with a retry: the page may be reading the same tables on SQLite."""
        for attempt in range(5):
            try:
                with self.engine.begin() as conn:
                    conn.execute(statement)
                return
            except sa.exc.OperationalError:
                time.sleep(0.2 * (attempt + 1))

    def event(self, level: str, phase: str, message: str, table: str | None = None) -> None:
        t = self.registry.tables
        self._write(
            t["fy_run_events"]
            .insert()
            .values(
                run_id=self.run_id,
                level=level,
                phase=phase,
                table_name=table,
                message=message,
                created_at=now(),
                created_by=self.user,
                version=1,
                archived=False,
            )
        )
        if level in ("error", "warning"):
            column = t["fy_runs"].c.errors if level == "error" else t["fy_runs"].c.warnings
            self._write(t["fy_runs"].update().where(t["fy_runs"].c.id == self.run_id).values({column.name: column + 1}))

    def table(self, name: str, **values: Any) -> None:
        t = self.registry.tables
        rt = t["fy_run_tables"]
        self._write(
            rt.update().where(rt.c.run_id == self.run_id, rt.c.table_name == name).values(**{k: v for k, v in values.items() if k in rt.c})
        )
        runs = t["fy_runs"]
        update: dict[str, Any] = {"heartbeat_at": now()}
        if values.get("status") in ("done", "failed"):
            update["tables_done"] = runs.c.tables_done + 1
            update["rows_read"] = runs.c.rows_read + values.get("rows_read", 0)
            update["rows_written"] = runs.c.rows_written + values.get("rows_written", 0)
            update["rows_failed"] = runs.c.rows_failed + values.get("rows_failed", 0)
        self._write(runs.update().where(runs.c.id == self.run_id).values(**update))

    def cancelled(self) -> bool:
        if self._stop or self.run_id in _stops:
            return True
        if time.monotonic() - self._checked > 1:
            self._checked = time.monotonic()
            runs = self.registry.table("fy_runs")
            with self.engine.connect() as conn:
                self._stop = bool(conn.execute(sa.select(runs.c.stop_requested).where(runs.c.id == self.run_id)).scalar())
        return self._stop


def execute(engine: Engine, registry: Registry, run_id: int, plan_id: int, plan: Plan, source: Target, target: Target, user: int) -> None:
    """The body of the background thread."""
    reporter = DatabaseReporter(engine, registry, run_id, user)
    src = tgt = None
    status = "failed"
    try:
        src, tgt = open_engine(source, read_only=True), open_engine(target)
        result = Migration(plan, src, tgt, reporter).run()
        status = "stopped" if reporter.cancelled() else result.status
        seconds = result.seconds
    except Exception as exc:
        reporter.event("error", "run", f"The run could not start: {exc}")
        seconds = 0
    finally:
        for e in (src, tgt):
            if e is not None:
                e.dispose()
        _stops.pop(run_id, None)
    t = registry.tables
    reporter._write(
        t["fy_runs"]
        .update()
        .where(t["fy_runs"].c.id == run_id)
        .values(status=status, finished_at=now(), heartbeat_at=now(), seconds=seconds)
    )
    reporter._write(
        t["fy_plans"].update().where(t["fy_plans"].c.id == plan_id).values(status=status if status in ("done", "partial") else "failed")
    )


def start(
    engine: Engine, registry: Registry, run_id: int, plan_id: int, plan: Plan, source: Target, target: Target, user: int
) -> threading.Thread:
    thread = threading.Thread(
        target=execute, args=(engine, registry, run_id, plan_id, plan, source, target, user), name=f"ferry-run-{run_id}", daemon=True
    )
    thread.start()
    return thread


def stop(run_id: int) -> None:
    _stops[run_id] = time.monotonic()


def settle(conn: sa.Connection, registry: Registry, run: Any) -> str:
    """A run whose thread died with the server is marked interrupted instead of running forever."""
    if run.status == "running" and run.heartbeat_at and now() - run.heartbeat_at > STALE and run.id not in _stops:
        alive = any(th.name == f"ferry-run-{run.id}" for th in threading.enumerate())
        if not alive:
            runs = registry.table("fy_runs")
            conn.execute(runs.update().where(runs.c.id == run.id).values(status="interrupted", finished_at=now()))
            return "interrupted"
    return str(run.status)


def log_text(conn: sa.Connection, registry: Registry, run: Any) -> str:
    events = registry.table("fy_run_events")
    rows = conn.execute(sa.select(events).where(events.c.run_id == run.id).order_by(events.c.id)).all()
    header = ["Ferry migration log", "=" * 60, run.context or "", "=" * 60, ""]
    lines = [f"[{e.created_at:%Y-%m-%d %H:%M:%S}] {log_line(e.level, e.phase, e.message, e.table_name)}" for e in rows]
    return "\n".join(header + lines) + "\n"
