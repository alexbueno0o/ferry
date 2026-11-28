"""The ferry command: run a plan package anywhere, check requirements, start the demo."""

from __future__ import annotations

import argparse
import getpass
import os
import platform
import socket
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

import sqlalchemy as sa

from ferry.doctor import check
from ferry.engine import catalog
from ferry.engine.connect import engine_of, open_url
from ferry.engine.model import Plan
from ferry.engine.move import Migration, log_line
from ferry.engine.plans import mirror
from ferry.engine.schema import DIALECTS, script
from ferry.runs import version


class ConsoleReporter:
    """Prints progress and writes the same lines to a log file, with who ran it at the top."""

    def __init__(self, log: TextIO, quiet: bool = False) -> None:
        self.log = log
        self.quiet = quiet

    def line(self, text: str) -> None:
        stamped = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {text}"
        self.log.write(stamped + "\n")
        self.log.flush()
        if not self.quiet:
            print(stamped)

    def event(self, level: str, phase: str, message: str, table: str | None = None) -> None:
        self.line(log_line(level, phase, message, table))

    def table(self, name: str, **values: Any) -> None:
        if values.get("status") == "running":
            self.line(log_line("info", "data", f"{values.get('rows_source', 0):,} rows to copy from {values.get('source', name)}", name))

    def cancelled(self) -> bool:
        return False


def header(plan: Plan) -> str:
    host = socket.gethostname()
    return "\n".join(
        [
            "Ferry migration log",
            "=" * 60,
            f"Started by: {getpass.getuser()}",
            f"From: the command line on {host}",
            f"Software: Ferry {version()}, Python {platform.python_version()}, SQLAlchemy {sa.__version__}",
            f"Plan: {plan.name}, {plan.source_engine} to {plan.target_engine}, {len(plan.tables)} tables, batches of {plan.batch_size}",
            "=" * 60,
            "",
        ]
    )


def engines_match(parser: argparse.ArgumentParser, plan: Plan, source: str, target: str) -> None:
    for side, address, expected in (("source", source, plan.source_engine), ("target", target, plan.target_engine)):
        try:
            found = engine_of(address)
        except (ValueError, sa.exc.ArgumentError) as exc:
            parser.error(f"--{side}: {exc}")
        if found != expected:
            parser.error(f"--{side} is a {found} database, but the plan was prepared for {expected}.")


def execute(plan: Plan, source_url: str, target_url: str, log_path: Path, quiet: bool) -> int:
    with log_path.open("a", encoding="utf-8") as log:
        log.write(header(plan))
        source, target = open_url(source_url, read_only=True), open_url(target_url)
        try:
            result = Migration(plan, source, target, ConsoleReporter(log, quiet)).run()
        finally:
            source.dispose()
            target.dispose()
    print(f"Log written to {log_path}", file=sys.stderr)
    return {"done": 0, "partial": 2}.get(result.status, 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ferry",
        description="Capture, check and move databases.",
        epilog="run and copy exit with 0 when everything moved, 2 when some rows or keys were refused, 1 when the run failed.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run a plan exported from Ferry")
    run.add_argument("plan", type=Path)
    copy = sub.add_parser("copy", help="Copy a database one to one into another engine, without a plan")
    for command in (run, copy):
        command.add_argument("--source", required=True, help="SQLAlchemy URL of the source, opened read-only where the engine allows it")
        command.add_argument("--target", required=True, help="SQLAlchemy URL of the target")
        command.add_argument("--log", type=Path, help="Log file (default: ferry-run.log)")
        command.add_argument("--quiet", action="store_true")
    copy.add_argument("--tables", nargs="+", metavar="NAME", help="Only these tables")
    copy.add_argument("--drop-existing", action="store_true", help="Drop target tables with the same names first")
    copy.add_argument("--save", type=Path, metavar="PLAN", help="Also write the plan, to review or run it again")
    sql = sub.add_parser("sql", help="Print the target schema of a plan for one engine")
    sql.add_argument("plan", type=Path)
    sql.add_argument("--engine", choices=sorted(DIALECTS))
    sub.add_parser("doctor", help="Check drivers and requirements on this machine")
    demo = sub.add_parser("demo", help="Install the demo on a local SQLite file and start the server")
    demo.add_argument("--port", type=int, default=8000)
    demo.add_argument("--fresh", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "doctor":
        for item in check():
            mark = "ok " if item.ok else "-- "
            print(f"  {mark} {item.name:<28} {item.detail}{'' if item.ok or not item.fix else '  → ' + item.fix}")
        return 0
    if args.command == "demo":
        os.environ.setdefault("KEEL_APPS", "ferry")
        os.environ.setdefault("KEEL_COMPANY", "Ferry")
        from keel.cli import main as keel

        return keel(["demo", "--port", str(args.port), *(["--fresh"] if args.fresh else [])])
    if args.command == "copy":
        try:
            source_engine, target_engine = engine_of(args.source), engine_of(args.target)
        except (ValueError, sa.exc.ArgumentError) as exc:
            parser.error(str(exc))
        reader = open_url(args.source, read_only=True)
        try:
            tables = catalog.read(reader, args.tables, count_rows=False)
        finally:
            reader.dispose()
        if args.tables and (missing := set(args.tables) - {t.name for t in tables}):
            parser.error(f"Not in the source: {', '.join(sorted(missing))}")
        plan = mirror("Copy", source_engine, target_engine, tables, drop_existing=args.drop_existing)
        if args.save:
            args.save.write_text(plan.to_json(), encoding="utf-8")
        return execute(plan, args.source, args.target, args.log or Path("ferry-run.log"), args.quiet)
    plan = Plan.from_json(args.plan.read_text(encoding="utf-8"))
    if args.command == "sql":
        print(script(plan, args.engine))
        return 0
    engines_match(parser, plan, args.source, args.target)
    return execute(plan, args.source, args.target, args.log or args.plan.with_name("ferry-run.log"), args.quiet)


if __name__ == "__main__":
    raise SystemExit(main())
