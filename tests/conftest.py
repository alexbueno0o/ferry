"""Fixtures: sample databases on disk and a Ferry installation with the demo, signed in as anyone."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from keel.db import connect
from keel.installer import Installer
from keel.registry import Registry
from keel.settings import Settings
from keel.web.app import create_app, load_apps

from ferry import sample

PASSWORD = "keel-demo-2026"


@pytest.fixture(scope="session")
def legacy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return sample.legacy(tmp_path_factory.mktemp("legacy") / "legacy.db")


class Kit:
    def __init__(self, folder: Path) -> None:
        os.environ["FERRY_DATA"] = str(folder / "data")
        os.environ["FERRY_BROWSE_ROOTS"] = str(folder / "data")
        url = os.environ.get("FERRY_TEST_DATABASE_URL") or f"sqlite:///{folder / 'ferry.db'}"
        self.settings = Settings(database_url=url, apps="ferry", demo=True, timing=False, company="Ferry")
        self.registry = Registry(load_apps(self.settings))
        self.engine = connect(url)
        self.registry.metadata.drop_all(self.engine)
        Installer(self.engine, self.registry).apply(demo=True)
        self.app = create_app(self.settings)
        self.folder = folder

    def client(self, email: str | None = None) -> TestClient:
        client = TestClient(self.app)
        client.get("/login")
        if email:
            response = client.post(
                "/login", data={"email": email, "password": PASSWORD, "csrf": client.cookies["keel_csrf"]}, follow_redirects=False
            )
            assert response.status_code == 303, response.text
        return client

    def one(self, sql: str, **params: Any) -> Any:
        with self.engine.connect() as conn:
            return conn.execute(sa.text(sql), params).scalar()

    def id_of(self, table: str, name: str) -> int:
        return int(self.one(f"select id from {table} where name = :n", n=name))

    def plan_table(self, plan: int, source: str) -> int:
        sql = "select pt.id from fy_plan_tables pt join fy_tables s on s.id = pt.source_table_id where pt.plan_id = :p and s.name = :n"
        return int(self.one(sql, p=plan, n=source))

    def plan_column(self, plan: int, target: str) -> int:
        sql = "select c.id from fy_plan_columns c join fy_plan_tables t on t.id = c.plan_table_id where t.plan_id = :p and c.target_name=:n"
        return int(self.one(sql, p=plan, n=target))


@contextmanager
def raw(path: str | Path) -> Iterator[sqlite3.Connection]:
    """A plain SQLite connection that is closed afterwards, committing what it changed."""
    with closing(sqlite3.connect(path)) as conn, conn:
        yield conn


def post(client: TestClient, url: str, data: dict[str, Any] | None = None, **kw: Any) -> Any:
    return client.post(url, data={**(data or {}), "csrf": client.cookies["keel_csrf"]}, follow_redirects=False, **kw)


def wait_for_runs() -> None:
    for thread in threading.enumerate():
        if thread.name.startswith("ferry-run-"):
            thread.join(timeout=60)


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Kit]:
    kit = Kit(tmp_path_factory.mktemp("ferry"))
    yield kit
    wait_for_runs()
    kit.engine.dispose()
    kit.app.state.kernel.engine.dispose()
