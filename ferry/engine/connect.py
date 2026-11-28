"""From the details of a database to a SQLAlchemy engine, with sources opened read-only."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, quote_plus

import sqlalchemy as sa
from sqlalchemy.engine import Engine

ENGINES = {
    "sqlserver": "SQL Server",
    "postgresql": "PostgreSQL",
    "mysql": "MySQL / MariaDB",
    "sqlite": "SQLite",
    "access": "Microsoft Access",
    "oracle": "Oracle",
}
DRIVERS = {
    "sqlserver": ("pyodbc", "pymssql"),
    "postgresql": ("psycopg",),
    "mysql": ("pymysql",),
    "sqlite": ("sqlite3",),
    "access": ("pyodbc", "sqlalchemy_access"),
    "oracle": ("oracledb",),
}
ACCESS_DRIVER = "Microsoft Access Driver (*.mdb, *.accdb)"


@dataclass(frozen=True)
class Target:
    """How to reach one database. The password arrives already decrypted."""

    engine: str
    host: str = ""
    port: int | None = None
    database: str = ""
    file_path: str = ""
    username: str = ""
    password: str = ""
    windows_auth: bool = False
    options: str = ""


def installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def odbc_drivers() -> list[str]:
    if not installed("pyodbc"):
        return []
    import pyodbc

    return list(pyodbc.drivers())


def sqlserver_odbc_driver() -> str | None:
    found = [d for d in odbc_drivers() if "SQL Server" in d and "ODBC Driver" in d]
    return sorted(found, reverse=True)[0] if found else None


def odbc(parts: dict[str, str]) -> str:
    """One line, always: a line break inside an ODBC connection string breaks it."""
    return ";".join(f"{k}={v}" for k, v in parts.items() if v) + ";"


def extra(options: str) -> dict[str, str]:
    pairs = (p.split("=", 1) for p in options.replace("\n", ";").split(";") if "=" in p)
    return {k.strip(): v.strip() for k, v in pairs}


def url(t: Target, read_only: bool = False) -> sa.URL | str:
    user, password = quote(t.username, safe=""), quote(t.password, safe="")
    auth = f"{user}:{password}@" if t.username else ""
    port = f":{t.port}" if t.port else ""
    match t.engine:
        case "sqlite":
            if read_only:
                return f"sqlite:///file:{quote(t.file_path)}?mode=ro&uri=true"
            return f"sqlite:///{t.file_path}"
        case "postgresql":
            return f"postgresql+psycopg://{auth}{t.host}{port}/{t.database}"
        case "mysql":
            return f"mysql+pymysql://{auth}{t.host}{port}/{t.database}?charset=utf8mb4"
        case "oracle":
            return f"oracle+oracledb://{auth}{t.host}{port}/?service_name={t.database}"
        case "access":
            parts = {"DRIVER": "{" + ACCESS_DRIVER + "}", "DBQ": t.file_path, "ExtendedAnsiSQL": "1"}
            if read_only:
                parts["ReadOnly"] = "1"
            return f"access+pyodbc:///?odbc_connect={quote_plus(odbc({**parts, **extra(t.options)}))}"
        case "sqlserver":
            driver = extra(t.options).get("DRIVER") or sqlserver_odbc_driver()
            if driver and installed("pyodbc"):
                parts = {
                    "DRIVER": "{" + driver.strip("{}") + "}",
                    "SERVER": t.host + (f",{t.port}" if t.port else ""),
                    "DATABASE": t.database,
                    "Trusted_Connection": "yes" if t.windows_auth else "",
                    "UID": "" if t.windows_auth else t.username,
                    "PWD": "" if t.windows_auth else t.password,
                    "TrustServerCertificate": "yes",
                    "ApplicationIntent": "ReadOnly" if read_only else "",
                }
                rest = {k: v for k, v in extra(t.options).items() if k != "DRIVER"}
                return f"mssql+pyodbc:///?odbc_connect={quote_plus(odbc({**parts, **rest}))}"
            return f"mssql+pymssql://{auth}{t.host}{port}/{t.database}"
    raise ValueError(f"Unknown engine {t.engine!r}")


BACKENDS = {
    "sqlite": "sqlite",
    "postgresql": "postgresql",
    "mysql": "mysql",
    "mariadb": "mysql",
    "mssql": "sqlserver",
    "access": "access",
    "oracle": "oracle",
}


def engine_of(address: str | sa.URL) -> str:
    """Ferry's name for the engine behind a SQLAlchemy URL."""
    backend = sa.make_url(address).get_backend_name()
    if backend not in BACKENDS:
        raise ValueError(f"Ferry does not work with {backend} databases.")
    return BACKENDS[backend]


def open_url(address: str | sa.URL, read_only: bool = False) -> Engine:
    """An engine for any URL. Read-only is enforced by the server where the engine allows it."""
    address = sa.make_url(address)
    engine_name = engine_of(address)
    options: dict[str, Any] = {"pool_pre_ping": engine_name not in ("sqlite", "access")}
    if address.drivername == "mssql+pyodbc":
        options["fast_executemany"] = True
    if engine_name == "postgresql" and read_only:
        options["connect_args"] = {"options": "-c default_transaction_read_only=on"}
    if engine_name == "sqlite" and read_only and address.database and not address.database.startswith("file:"):
        address = address.set(database=f"file:{quote(address.database)}?mode=ro", query={**address.query, "uri": "true"})
    engine = sa.create_engine(address, **options)
    if engine_name == "mysql" and read_only:

        @sa.event.listens_for(engine, "connect")
        def _read_only(dbapi_connection: Any, _record: Any) -> None:
            with dbapi_connection.cursor() as cursor:
                cursor.execute("SET SESSION TRANSACTION READ ONLY")

    return engine


def open_engine(t: Target, read_only: bool = False) -> Engine:
    return open_url(url(t, read_only), read_only)


def missing_driver(engine: str) -> str | None:
    if engine == "sqlserver":
        return None if installed("pyodbc") or installed("pymssql") else "Install pyodbc or pymssql: pip install 'ferry[sqlserver]'"
    absent = [m for m in DRIVERS.get(engine, ()) if not installed(m)]
    return f"Install {', '.join(absent)}: pip install 'ferry[{engine}]'" if absent else None


def test(t: Target) -> tuple[bool, str]:
    """Opens a read-only connection and asks the server who it is."""
    if problem := missing_driver(t.engine):
        return False, problem
    if t.engine in ("sqlite", "access") and t.file_path:
        from pathlib import Path

        if not Path(t.file_path).is_file():
            return False, f"The file {t.file_path} does not exist or the server cannot read it."
    engine = open_engine(t, read_only=True)
    try:
        with engine.connect() as conn:
            version = ".".join(str(p) for p in (conn.dialect.server_version_info or ()))
            tables = len(sa.inspect(conn).get_table_names())
        return True, f"Connected to {ENGINES[t.engine]} {version}".strip() + f" · {tables} tables"
    except Exception as exc:
        return False, first_line(exc)
    finally:
        engine.dispose()


def first_line(exc: BaseException) -> str:
    text = str(getattr(exc, "orig", None) or exc).strip()
    return (text.splitlines() or [type(exc).__name__])[0][:400]
