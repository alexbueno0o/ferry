# Architecture

Ferry has two halves. The **engine** (`ferry/engine/`) knows nothing about Ferry's own database: it reads a source, describes it with plain dataclasses, builds a target schema, checks and moves data. The **app** stores what the engine sees in Keel tables, lets people review and change it, and runs the engine in the background. The command line uses only the engine.

```mermaid
flowchart LR
  S[(Source)] -->|catalog.read, read-only| C[TableInfo]
  C -->|store.capture| K[(Ferry catalog)]
  K -->|health.run| A[Findings]
  K -->|planning.populate| P[Plan in tables]
  P -->|planning.build| J[Plan JSON]
  J -->|Migration.run| T[(Target)]
  J -->|package.build| Z[plan.json, schema.sql]
```

## The engine

| Module | Job |
| --- | --- |
| `model.py` | `Column`, `Index`, `ForeignKey`, `TableInfo`, `TableMap` and `Plan`, the only things that cross module boundaries. A plan serialises to JSON (`ferry-plan/1`) and back. |
| `connect.py` | One function from a `Target` to a SQLAlchemy URL per engine; ODBC strings are built on one line, because a line break inside one breaks the connection. `open_url` enforces read-only where the engine allows it: SQLite `mode=ro`, PostgreSQL `default_transaction_read_only`, MySQL `SET SESSION TRANSACTION READ ONLY`, SQL Server `ApplicationIntent=ReadOnly`, Access `ReadOnly=1`. |
| `catalog.py` | Reads tables, columns, keys, relations and indexes through the SQLAlchemy inspector. For Access it reads `MSysRelationships` (whether a relation was enforced, its cascades) and `SQLStatistics` (indexes), closing every cursor at once: Access runs out of client tasks otherwise, and fails always on the same table. Only the chosen tables are touched. |
| `naming.py` | Checks names against a convention. The PascalCase scanner reads names character by character, so `IDCustomers_Desc`, `OEMs` and `CO2` pass and `IMport` fails at the right token. |
| `audit.py` | Structure findings from the catalog; data findings from one aggregate query per table (one count per check on Access, which has no `CASE`), one query per relation for orphans, and a look at the first thousand rows for dates kept as text, mis-encoded text and yes/no stored as -1. |
| `mapping.py` | Matches names (exact, then similar) and judges each source-to-target pair. |
| `order.py` | Tarjan's strongly connected components: a cycle becomes one block, the blocks are sorted, so tables in a cycle load together and everything else follows its parents. |
| `schema.py` | The target schema per engine. Indexed text is shortened to what the engine can index; a unique index on nullable columns is filtered on SQL Server; indexes that repeat the primary key or each other are dropped; unenforced relations get an index and no foreign key. Foreign keys live on a copy of the metadata so they can be added after the data with `ALTER TABLE`; SQLite, which cannot do that, gets them inline and loads with them switched off. |
| `convert.py` | Every value to the target type, counting what was cut, repaired or could not be read. |
| `move.py` | The run. Rows stream in batches with `executemany`; a batch that fails is retried row by row and the first refused rows are reported with their id. On existing tables, references to tables loaded later are inserted empty and filled at the end. IDs are kept (`IDENTITY_INSERT` on SQL Server, sequences moved past them on PostgreSQL). It reports through a small protocol, so the same run writes to the console, to Ferry's tables or to a test. |

## The app

- **Tables** (`tables.py`) are Keel declarations: databases, captures, the catalog (tables, columns, relations, indexes), audits and findings, plans with their tables and columns, runs with their tables and events. Keel gives them lists, records, permissions, history and exports.
- **Capture** (`store.py`) updates the catalog by name, so ids stay and plans keep pointing at the right rows. A type corrected by hand survives while the source still declares the same native type, and a relation someone marked as not enforced stays that way.
- **Plans** (`planning.py`) are filled from the catalog: every source table matched to a target table, column by column, with a score for each match (same name, a reference to the matched parent, keys, the describing column, word stems). `build` turns the rows back into an engine `Plan`; `checks` lists what would fail before anything runs.
- **Runs** (`runs.py`) execute in a background thread and report through their own short transactions, so the page can poll them every second. A heartbeat marks runs whose server stopped as interrupted. The log starts with who started the run, from which machine and with which software, once.
- **Screens** (`pages.py`) are Keel views reached from records: the explorer and the capture of a database, the workspace of a plan, the report of a health check, the page of a run. They use Keel's head, path and layout, so they look and behave like every other screen.

## Security

Sources are opened read-only. Passwords are encrypted with Fernet (`FERRY_SECRET`, or a key created beside the data with owner-only permissions) and never shown back. The file browser only lists folders under `FERRY_BROWSE_ROOTS`. Who may capture, check, map or run is plain Keel access: the demo has a migration lead, an analyst who prepares plans but cannot run them, and a viewer.

## Tests

`tests/test_engine.py` covers the engine pieces with no database at all; `test_move.py` moves the sample into SQLite and into every engine listed in `FERRY_TEST_TARGETS`, with foreign keys enforced; `test_planning.py` and `test_web.py` run against a full Ferry installation on SQLite or `FERRY_TEST_DATABASE_URL`; `test_cli.py` runs the command line; `tests/e2e` drives the app in Chromium and checks every screen at four sizes.
