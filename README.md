<p align="center">
  <img src="docs/img/cover.jpg" alt="Ferry: the database explorer, the column mapping and a finished run" width="100%">
</p>

<h1 align="center">Ferry</h1>

<p align="center">
  Capture, check and move databases between engines, Microsoft Access included.<br>
  <a href="#run-it"><b>Run the demo</b></a> · <a href="docs/architecture.md">Architecture</a> · <a href="https://github.com/alexbueno0o/keel">Built on Keel</a>
</p>

<p align="center">
  <a href="https://github.com/alexbueno0o/ferry/actions/workflows/ci.yml"><img src="https://github.com/alexbueno0o/ferry/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12+-16324f" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/engines-Access_·_SQL_Server_·_PostgreSQL_·_MySQL_·_SQLite-2f7fd8" alt="Engines">
  <img src="https://img.shields.io/badge/coverage-89%25-1f7a4d" alt="Coverage">
</p>

---

Moving a database is never just the copy. It is the twenty-year-old Access file with a relation nobody enforced, yes/no stored as -1, dates kept as text, a column name with a space in it, two tables that point at each other and a text that read `CafÃ©` long before anyone noticed. Ferry finds all of that before anything moves, maps the old structure onto the new one, and then moves it table by table while you watch, with a log you can hand over at the end.

It started as an internal tool that moved a department's Access databases to SQL Server. This is a rewrite on [Keel](https://github.com/alexbueno0o/keel), so it gets people, roles, row-level access, audit and the same screens as any other Keel app, and it works between any two engines SQLAlchemy can reach.

<p align="center">
  <img src="docs/img/demo.gif" alt="A migration lead maps a column to a constant, checks the load order and starts a run that finishes live" width="100%">
</p>

## Six steps

| | Step | What happens |
| --- | --- | --- |
| 1 | **Connect** | Source and target with their engine, server or file and credentials. Passwords are stored encrypted; sources are always opened read-only. A file browser limited to the folders an administrator allows picks Access and SQLite files on the server. |
| 2 | **Capture** | Tables, columns, keys, relations and indexes, read into Ferry's catalog. Choose the tables: the ones you leave out are not even opened. Capturing again keeps ids and the types someone corrected by hand. |
| 3 | **Check** | A health report on structure and data: naming against your convention, keys, types, circular relations, orphans, duplicates, empty required values, dates kept as text, mis-encoded text, values that would be cut. Each finding says how to fix it, or that Ferry handles it. |
| 4 | **Map** | Into new tables, or onto an existing model. Ferry matches tables and columns by name, by keys, by relations and by the stems of their words, and shows the risk of every pair: text that would be cut, decimals dropped, a required column nobody feeds. |
| 5 | **Order** | Parents before children, worked out from the relations, cycles detected and handled: new tables get those foreign keys after the data, existing tables get those references filled last. |
| 6 | **Move** | In the background, in batches, with live progress per table. Values are converted on the way and counted; a refused row is shown with its id and the reason, never lost silently. |

<table>
  <tr>
    <td><img src="docs/img/explorer.png" alt="The database explorer with its relations diagram"></td>
    <td><img src="docs/img/health.png" alt="The health report grouped by table"></td>
  </tr>
  <tr>
    <td><img src="docs/img/columns.png" alt="Mapping columns onto an existing model"></td>
    <td><img src="docs/img/run.png" alt="A finished run with its log"></td>
  </tr>
</table>

## What it has learned about legacy databases

| The trap | What Ferry does |
| --- | --- |
| Access relations without *Enforce referential integrity* | Kept as unenforced: an index, no foreign key, and orphans reported as warnings |
| Unique indexes on nullable columns | Filtered unique index on SQL Server, the way Access allowed several empty values |
| Indexed long text | Shortened to what the target can index (450 on SQL Server, 768 on MySQL), with a note |
| Two tables that point at each other | Loaded first, keys after; on existing tables the references are filled once both are in |
| Yes/no as -1 and 0, dates as `31/12/2025` text | Converted by type, failures counted per column |
| Text read twice as UTF-8 | Repaired while moving, counted |
| Ids that must survive | Kept, with `IDENTITY_INSERT` on SQL Server and sequences moved past them on PostgreSQL |
| A driver that crashes on one table | Capture opens only the tables you chose, one cursor at a time, each closed at once |
| One table, ten million rows | Streamed in batches; a failed batch is retried row by row so one bad row costs one row |

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
ferry demo
```

Open http://127.0.0.1:8000 and pick a demo account. The demo builds a small shipping company's legacy database with every flaw above, the new model it moves to, a health report, a mapped plan and a finished run. Everything runs locally on SQLite.

For real databases install the drivers you need and check them:

```bash
pip install -e ".[access,sqlserver]"     # or postgresql, mysql, oracle
ferry doctor
```

Settings are `FERRY_*` and `KEEL_*` environment variables or a `.env` file; see [`.env.example`](.env.example). Ferry's own database can be any engine Keel supports.

## From the command line

Some servers cannot be reached from where Ferry runs. Export the plan as a package (plan, schema for the DBA, instructions) and run it there:

```bash
ferry run plan.json --source "access+pyodbc:///?odbc_connect=..." --target "mssql+pyodbc:///?odbc_connect=..."
ferry copy --source sqlite:///legacy.db --target postgresql+psycopg://user:pw@host/new --drop-existing
ferry sql plan.json --engine sqlserver
ferry doctor
```

`run` and `copy` write a log with who ran them and from where at the top, and exit with 0 when everything moved, 2 when some rows or keys were refused and 1 when the run failed.

## How it is built

```
ferry/
  engine/        works without Ferry's database: usable as a library
    connect.py   URLs for every engine, read-only sources
    catalog.py   reading structure, including Access catalog quirks
    audit.py     the health check: structure and data
    mapping.py   matching names and judging the risk of each pair
    order.py     load order with cycles (strongly connected components)
    schema.py    target schema rules per engine
    convert.py   values from one engine to another, counted
    move.py      the run: batches, fallbacks, deferred references, keys after data
  store.py       capture into Ferry's catalog, keeping ids and corrections
  planning.py    plans from the catalog and the checks before a run
  runs.py        background runs reported live
  tables.py      Ferry's tables, declared with Keel
  pages.py       the screens on top of Keel's
tests/           engine, planning, web, command line, every engine as a target, Playwright
```

## Tests

```bash
pip install -e ".[dev]" && playwright install chromium
pytest                       # 63 tests on SQLite
pytest -m e2e                # the flow in Chromium, and every screen at four sizes
FERRY_TEST_DATABASE_URL=postgresql+psycopg://… FERRY_TEST_TARGETS=postgresql+psycopg://… pytest
```

CI runs the suite with PostgreSQL and MySQL both as Ferry's own database and as migration targets, and SQL Server as a target.

## License

© 2026 Alejandro Bueno. All rights reserved: you can read the code and run the demo to evaluate it, but not copy or redistribute it without permission. The company and data in the demo are invented.
