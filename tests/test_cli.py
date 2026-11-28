"""The ferry command, as it runs on a server that cannot reach Ferry itself."""

from __future__ import annotations

from pathlib import Path

import pytest

from ferry.cli import main
from ferry.engine import catalog
from ferry.engine.connect import open_url
from ferry.engine.plans import mirror
from tests.conftest import raw


def test_copy_without_a_plan(legacy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target, log, saved = tmp_path / "copy.db", tmp_path / "run.log", tmp_path / "plan.json"
    code = main(
        ["copy", "--source", f"sqlite:///{legacy}", "--target", f"sqlite:///{target}", "--log", str(log), "--save", str(saved), "--quiet"]
    )
    assert code == 2, "partial: one invoice points to a customer that does not exist"
    with raw(target) as db:
        assert db.execute("select count(*) from Cargo").fetchone()[0] == 9000
        assert db.execute("select count(*) from Customers").fetchone()[0] == 120
    text = log.read_text()
    assert text.startswith("Ferry migration log") and "From: the command line on" in text and "Finished" in text
    assert saved.read_text().startswith("{")
    assert "Log written to" in capsys.readouterr().err


def test_copy_some_tables_and_refuse_unknown_ones(legacy: Path, tmp_path: Path) -> None:
    target = tmp_path / "ports.db"
    assert (
        main(
            [
                "copy",
                "--source",
                f"sqlite:///{legacy}",
                "--target",
                f"sqlite:///{target}",
                "--tables",
                "Ports",
                "--log",
                str(tmp_path / "l"),
                "--quiet",
            ]
        )
        == 0
    )
    with raw(target) as db:
        assert [r[0] for r in db.execute("select name from sqlite_master where type = 'table'")] == ["Ports"]
    with pytest.raises(SystemExit):
        main(["copy", "--source", f"sqlite:///{legacy}", "--target", f"sqlite:///{target}", "--tables", "Nope"])


def test_run_a_plan_and_refuse_the_wrong_engine(legacy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    engine = open_url(f"sqlite:///{legacy}", read_only=True)
    try:
        plan = mirror("Harbor", "sqlite", "sqlite", catalog.read(engine))
    finally:
        engine.dispose()
    path = tmp_path / "plan.json"
    path.write_text(plan.to_json())
    target = tmp_path / "out.db"
    assert main(["run", str(path), "--source", f"sqlite:///{legacy}", "--target", f"sqlite:///{target}", "--quiet"]) == 2
    assert (tmp_path / "ferry-run.log").exists()
    with pytest.raises(SystemExit):
        main(["run", str(path), "--source", f"sqlite:///{legacy}", "--target", "postgresql+psycopg://u@h/db"])
    assert "prepared for sqlite" in capsys.readouterr().err


def test_sources_are_never_written(legacy: Path) -> None:
    import sqlalchemy as sa

    engine = open_url(f"sqlite:///{legacy}", read_only=True)
    try:
        with pytest.raises(sa.exc.OperationalError), engine.begin() as conn:
            conn.execute(sa.text("delete from Cargo"))
    finally:
        engine.dispose()


def test_schema_for_another_engine(legacy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    engine = open_url(f"sqlite:///{legacy}", read_only=True)
    try:
        plan = mirror("Harbor", "sqlite", "sqlserver", catalog.read(engine))
    finally:
        engine.dispose()
    path = tmp_path / "plan.json"
    path.write_text(plan.to_json())
    assert main(["sql", str(path), "--engine", "postgresql"]) == 0
    out = capsys.readouterr().out
    assert 'CREATE TABLE "Cargo"' in out and '"Container Code"' in out


def test_doctor(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    assert "Python 3.12 or newer" in capsys.readouterr().out
