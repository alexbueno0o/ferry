"""Rules and actions of Ferry's tables."""

from __future__ import annotations

from keel.context import ActionContext, SaveContext

from ferry.engine.connect import test
from ferry.secrets import seal
from ferry.store import target_of

FILE_ENGINES = ("sqlite", "access")


def check_database(ctx: SaveContext) -> None:
    engine = ctx.value("engine")
    if engine in FILE_ENGINES and not ctx.value("file_path"):
        ctx.fail("file_path", "Access and SQLite databases are files: give the path.")
    if engine not in FILE_ENGINES and engine and not ctx.value("host"):
        ctx.fail("host", "Give the server.")
    if engine not in FILE_ENGINES and engine and not ctx.value("database"):
        ctx.fail("database", "Give the name of the database.")
    path = ctx.value("file_path") or ""
    if "\n" in path or "\r" in path:
        ctx.fail("file_path", "The path cannot contain line breaks.")


def check_plan(ctx: SaveContext) -> None:
    source, target = ctx.value("source_id"), ctx.value("target_id")
    if source and source == target:
        ctx.fail("target_id", "The target must be another database.")
    databases = ctx.repo.registry.table("fy_databases")
    engine = ctx.repo.conn.execute(databases.select().where(databases.c.id == target)).first() if target else None
    if engine is not None and engine.engine == "access":
        ctx.fail("target_id", "Ferry reads Access databases but does not write them. Choose another target.")


def test_connection(ctx: ActionContext) -> str:
    ok, message = test(target_of(_row(ctx)))
    ctx.audit("test_connection", {"result": [None, message[:200]]})
    return message if ok else f"Not connected: {message}"


def set_password(ctx: ActionContext) -> str:
    databases = ctx.repo.registry.table("fy_databases")
    ctx.conn.execute(
        databases.update().where(databases.c.id == ctx.id).values(secret=seal(ctx.inputs["password"]), version=databases.c.version + 1)
    )
    ctx.audit("set_password")
    return "Password stored encrypted."


def _row(ctx: ActionContext):
    databases = ctx.repo.registry.table("fy_databases")
    return ctx.conn.execute(databases.select().where(databases.c.id == ctx.id)).one()
