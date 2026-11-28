"""A plan as a portable package: run it on a server that cannot reach Ferry's database."""

from __future__ import annotations

import io
import zipfile
from datetime import date

from ferry.engine.model import Plan
from ferry.engine.schema import script

README = """{name}
{line}

Prepared with Ferry on {today}: {tables} tables from {source} to {target}.

On the server that can reach both databases:

    pip install "ferry[{target_extra}] @ git+https://github.com/alexbueno0o/ferry"
    ferry run plan.json --source "SOURCE_URL" --target "TARGET_URL"

SOURCE_URL and TARGET_URL are SQLAlchemy URLs, for example

    access+pyodbc:///?odbc_connect=DRIVER%3D%7BMicrosoft+Access+Driver+%28%2A.mdb%2C+%2A.accdb%29%7D%3BDBQ%3DC%3A%5Cdata%5Capp.accdb
    mssql+pyodbc:///?odbc_connect=DRIVER%3D%7BODBC+Driver+18+for+SQL+Server%7D%3BSERVER%3Dsql01%3BDATABASE%3Dapp%3BTrusted_Connection%3Dyes%3BTrustServerCertificate%3Dyes
    postgresql+psycopg://user:password@host/app

Run `ferry doctor` first to check drivers. The run writes ferry-run.log next to plan.json,
with who started it and from where at the top.

schema.sql is the target schema for a DBA to review. Ferry creates it by itself when the plan
says so; you do not need to run it by hand.
"""


def build(plan: Plan) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plan.json", plan.to_json())
        if plan.target_engine != "access":
            zf.writestr("schema.sql", script(plan))
        zf.writestr(
            "README.txt",
            README.format(
                name=plan.name,
                line="=" * len(plan.name),
                today=date.today().isoformat(),
                tables=len(plan.tables),
                source=plan.source_engine,
                target=plan.target_engine,
                target_extra=plan.target_engine,
            ),
        )
    return out.getvalue()
