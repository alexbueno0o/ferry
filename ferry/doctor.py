"""Checks that this machine can run migrations: Python, drivers, ODBC and a folder to write in."""

from __future__ import annotations

import platform
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ferry.engine.connect import ACCESS_DRIVER, installed, odbc_drivers


@dataclass
class Requirement:
    name: str
    ok: bool
    detail: str
    fix: str = ""
    needed_for: str = ""


def check(folder: Path | None = None) -> list[Requirement]:
    drivers = odbc_drivers()
    sqlserver_odbc = sorted(d for d in drivers if "ODBC Driver" in d and "SQL Server" in d)
    items = [
        Requirement("Python 3.12 or newer", sys.version_info >= (3, 12), platform.python_version(), "Install Python 3.12 or newer."),
        Requirement("pyodbc", installed("pyodbc"), "for Access and SQL Server through ODBC", "pip install pyodbc", "Access, SQL Server"),
        Requirement(
            "SQL Server ODBC driver",
            bool(sqlserver_odbc),
            ", ".join(sqlserver_odbc) or "not found",
            "Install Microsoft ODBC Driver 18 for SQL Server.",
            "SQL Server",
        ),
        Requirement("pymssql", installed("pymssql"), "SQL Server without ODBC", "pip install pymssql", "SQL Server (alternative)"),
        Requirement(
            "Access ODBC driver",
            ACCESS_DRIVER in drivers,
            ACCESS_DRIVER if ACCESS_DRIVER in drivers else "not found",
            "Install the Microsoft Access Database Engine (same 32 or 64 bits as Python). If it crashes, repair it from the Control Panel.",
            "Access",
        ),
        Requirement(
            "sqlalchemy-access",
            installed("sqlalchemy_access"),
            "reads Access tables through SQLAlchemy",
            "pip install sqlalchemy-access",
            "Access",
        ),
        Requirement("psycopg", installed("psycopg"), "PostgreSQL driver", "pip install 'psycopg[binary]'", "PostgreSQL"),
        Requirement("PyMySQL", installed("pymysql"), "MySQL and MariaDB driver", "pip install pymysql", "MySQL"),
        Requirement("python-oracledb", installed("oracledb"), "Oracle driver", "pip install oracledb", "Oracle"),
    ]
    target = folder or Path(tempfile.gettempdir())
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".ferry-write-test"
        probe.write_text("ok")
        probe.unlink()
        items.append(Requirement("Writable data folder", True, str(target)))
    except OSError as exc:
        items.append(
            Requirement("Writable data folder", False, f"{target}: {exc.strerror}", "Give the service account write access to it.")
        )
    return items
