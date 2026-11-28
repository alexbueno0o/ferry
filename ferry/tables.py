"""The tables of Ferry, declared with Keel's vocabulary."""

from __future__ import annotations

from keel import Action, Table, Through, boolean, choice, datetime, decimal, integer, longtext, ref, text

from ferry import actions
from ferry.engine.connect import ENGINES
from ferry.engine.model import TYPES

CONNECTION = "Connection"
SEVERITIES = ("critical", "warning", "info")

databases = Table(
    "fy_databases",
    "Databases",
    [
        text("name", required=True, unique=True, length=80),
        choice("engine", tuple(ENGINES), required=True, help=", ".join(f"{k}: {v}" for k, v in ENGINES.items())),
        text("host", group=CONNECTION, help="Server name or address. SQL Server named instances as SERVER\\INSTANCE"),
        integer("port", group=CONNECTION, minimum=1, maximum=65535),
        text("database", title="Database name", group=CONNECTION),
        text("file_path", title="File", group=CONNECTION, help="Access and SQLite: the path of the file as the server sees it"),
        text("username", group=CONNECTION),
        boolean(
            "windows_auth", title="Windows authentication", group=CONNECTION, help="SQL Server only: sign in as the account running Ferry"
        ),
        longtext("options", group=CONNECTION, help="Extra ODBC settings as KEY=value; for example DRIVER=ODBC Driver 18 for SQL Server"),
        text("secret", hidden=True, length=500),
        choice(
            "naming",
            ("pascal", "snake", "none"),
            required=True,
            default="pascal",
            group="Audit",
            help="pascal: Customers.IDCustomers. snake: customers.id. none: do not check names",
        ),
        text("required_columns", group="Audit", length=500, help="Columns every table should have, separated by commas"),
        longtext("notes"),
        datetime("captured_at", title="Last capture", readonly=True),
        integer("table_count", title="Tables", readonly=True),
    ],
    description="Every database Ferry reads from or writes to. Passwords are stored encrypted",
    list_columns=("name", "engine", "host", "database", "file_path", "table_count", "captured_at"),
    order_by=("name",),
    before_save=actions.check_database,
    actions=(
        Action("explore", "Explore", view="/ferry/databases/{id}", operation="R"),
        Action("test", "Test connection", run=actions.test_connection, help="Opens a read-only connection and counts the tables"),
        Action(
            "password",
            "Set password",
            run=actions.set_password,
            inputs=(text("password", required=True),),
            help="Stored encrypted. Leave Windows authentication on to use none",
        ),
        Action("browse", "Choose the file", view="/ferry/files?database={id}", help="Browse the folders Ferry may read"),
        Action(
            "capture", "Capture structure", view="/ferry/databases/{id}/capture", help="Reads tables, columns, keys, relations and indexes"
        ),
        Action("audit", "Run a health check", view="/ferry/databases/{id}/audit"),
    ),
)

captures = Table(
    "fy_captures",
    "Captures",
    [
        ref("database_id", "fy_databases", required=True, title="Database"),
        choice("status", ("ok", "failed"), required=True),
        integer("tables"),
        integer("columns"),
        integer("relations"),
        integer("indexes"),
        integer("added", title="Tables added"),
        integer("removed", title="Tables removed"),
        integer("changed", title="Tables changed"),
        decimal("seconds", scale=1),
        longtext("message"),
    ],
    description="Every time a structure was read, and what changed since the previous time",
    record_name=("database_id", "created_at"),
    list_columns=("database_id", "created_at", "status", "tables", "added", "removed", "changed", "seconds"),
    inherit=(Through("database_id"),),
    creatable=False,
    editable=False,
)

tables = Table(
    "fy_tables",
    "Tables",
    [
        ref("database_id", "fy_databases", required=True, title="Database", readonly=True),
        text("name", required=True, readonly=True),
        integer("row_count", title="Rows", readonly=True),
        integer("column_count", title="Columns", readonly=True),
        boolean("has_primary_key", readonly=True),
        longtext("comment"),
    ],
    description="Tables as they were at the last capture. Tables that disappeared are archived, not deleted",
    list_columns=("database_id", "name", "row_count", "column_count", "has_primary_key"),
    unique_together=(("database_id", "name"),),
    order_by=("database_id", "name"),
    inherit=(Through("database_id"),),
    creatable=False,
)

columns = Table(
    "fy_columns",
    "Columns",
    [
        ref("table_id", "fy_tables", required=True, title="Table", readonly=True),
        text("name", required=True, readonly=True),
        integer("position", readonly=True),
        choice(
            "data_type",
            TYPES,
            required=True,
            help="Change it when the source declares the wrong type; Ferry creates the target with this one",
        ),
        text("native_type", readonly=True),
        integer("length", minimum=1),
        integer("precision", minimum=1, maximum=38),
        integer("scale", minimum=0, maximum=38),
        boolean("nullable"),
        boolean("primary_key", readonly=True),
        boolean("autoincrement", readonly=True),
        boolean("is_unique", title="Unique"),
        text("default_value", readonly=True),
    ],
    description="Columns with the types Ferry will use. Fix a wrong type here and every plan picks it up",
    record_name=("table_id", "name"),
    list_columns=("table_id", "name", "data_type", "native_type", "length", "nullable", "primary_key", "is_unique"),
    unique_together=(("table_id", "name"),),
    order_by=("table_id", "position"),
    inherit=(Through("table_id"),),
    creatable=False,
)

relations = Table(
    "fy_relations",
    "Relations",
    [
        text("name", required=True, readonly=True),
        ref("table_id", "fy_tables", required=True, title="Child table", readonly=True),
        text("columns", required=True, readonly=True, help="Child columns, in order"),
        ref("parent_id", "fy_tables", title="Parent table", readonly=True),
        text("parent_columns", required=True, readonly=True),
        boolean("enforced", default=True, help="Off: the source never checked it. Ferry keeps an index but creates no foreign key"),
        text("on_delete", length=20, readonly=True),
        text("on_update", length=20, readonly=True),
    ],
    description="Foreign keys between tables. Turn off Enforced for relations with orphan rows you want to keep",
    record_name=("name",),
    list_columns=("table_id", "name", "columns", "parent_id", "parent_columns", "enforced"),
    order_by=("table_id", "name"),
    inherit=(Through("table_id"),),
    creatable=False,
)

indexes = Table(
    "fy_indexes",
    "Indexes",
    [
        ref("table_id", "fy_tables", required=True, title="Table", readonly=True),
        text("name", required=True, readonly=True),
        text("columns", required=True, readonly=True),
        boolean("is_unique", title="Unique", readonly=True),
    ],
    record_name=("table_id", "name"),
    list_columns=("table_id", "name", "columns", "is_unique"),
    order_by=("table_id", "name"),
    inherit=(Through("table_id"),),
    creatable=False,
    editable=False,
)

audits = Table(
    "fy_audits",
    "Health checks",
    [
        ref("database_id", "fy_databases", required=True, title="Database"),
        choice("scope", ("structure", "data"), required=True),
        integer("critical"),
        integer("warning"),
        integer("info"),
        integer("rows", title="Rows profiled"),
        decimal("seconds", scale=1),
    ],
    description="Health checks of a database, structure only or with its data",
    record_name=("database_id", "created_at"),
    list_columns=("database_id", "created_at", "scope", "critical", "warning", "info", "seconds"),
    inherit=(Through("database_id"),),
    creatable=False,
    editable=False,
    actions=(Action("report", "Open the report", view="/ferry/audits/{id}", operation="R"),),
)

findings = Table(
    "fy_findings",
    "Findings",
    [
        ref("audit_id", "fy_audits", required=True, title="Health check", readonly=True),
        choice("severity", SEVERITIES, required=True, readonly=True),
        text("category", required=True, length=20, readonly=True),
        text("table_name", readonly=True),
        text("column_name", readonly=True),
        longtext("message", readonly=True),
        longtext("fix", title="Suggestion", readonly=True),
        boolean("auto_fix", title="Ferry handles it", readonly=True),
        longtext("sample", readonly=True),
        boolean("accepted", help="Reviewed and accepted as it is"),
        longtext("note"),
    ],
    record_name=("table_name", "category"),
    list_columns=("audit_id", "severity", "category", "table_name", "column_name", "message", "accepted"),
    search=("table_name", "column_name", "message"),
    order_by=("audit_id", "id"),
    inherit=(Through("audit_id"),),
    creatable=False,
)

plans = Table(
    "fy_plans",
    "Plans",
    [
        text("name", required=True, unique=True),
        ref("source_id", "fy_databases", required=True, title="Source", readonly_on_update=True),
        ref("target_id", "fy_databases", required=True, title="Target", readonly_on_update=True),
        choice(
            "mode",
            ("mirror", "existing"),
            required=True,
            default="mirror",
            readonly_on_update=True,
            help="mirror: Ferry creates the tables in the target. existing: the target tables exist and Ferry maps onto them",
        ),
        choice("status", ("draft", "ready", "running", "done", "partial", "failed"), required=True, default="draft", readonly=True),
        boolean("drop_existing", group="Options", help="Mirror only: drop target tables with the same names first"),
        boolean(
            "bulk",
            default=True,
            group="Options",
            help="Mirror plans: create the indexes after the data, which is faster. Foreign keys always come after the data",
        ),
        boolean(
            "unenforced_keys",
            title="Create unenforced foreign keys",
            group="Options",
            help="Also create foreign keys the source never enforced",
        ),
        integer("batch_size", default=1000, minimum=50, maximum=50000, group="Options"),
        datetime("last_run_at", readonly=True),
        longtext("notes"),
    ],
    description="What moves from a source to a target, how, and in which order",
    list_columns=("name", "source_id", "target_id", "mode", "status", "last_run_at"),
    order_by=("-id",),
    new_view="/ferry/plans/new",
    parent="",
    before_save=actions.check_plan,
    actions=(
        Action("open", "Open the plan", view="/ferry/plans/{id}", operation="R"),
        Action("script", "SQL script", view="/ferry/plans/{id}/script.sql", operation="E"),
        Action("package", "Download package", view="/ferry/plans/{id}/package.zip", operation="E"),
    ),
)

plan_tables = Table(
    "fy_plan_tables",
    "Plan tables",
    [
        ref("plan_id", "fy_plans", required=True, title="Plan", readonly=True),
        ref("source_table_id", "fy_tables", title="Source table"),
        ref("target_table_id", "fy_tables", title="Target table"),
        text("target_name", help="Name in the target. Mirror plans can rename tables here"),
        choice("action", ("copy", "skip"), required=True, default="copy"),
        boolean("clear_target", help="Existing targets: delete the rows already there before copying"),
        boolean("reviewed"),
        integer("confidence", readonly=True, help="How sure the automatic match was, from 0 to 100"),
        integer("position", title="Load order"),
        longtext("comment"),
    ],
    record_name=("target_name",),
    list_columns=("plan_id", "position", "source_table_id", "target_name", "action", "confidence", "reviewed"),
    order_by=("plan_id", "position"),
    inherit=(Through("plan_id"),),
    creatable=False,
)

plan_columns = Table(
    "fy_plan_columns",
    "Plan columns",
    [
        ref("plan_table_id", "fy_plan_tables", required=True, title="Plan table", readonly=True),
        ref("source_column_id", "fy_columns", title="Source column"),
        ref("target_column_id", "fy_columns", title="Target column"),
        text("target_name"),
        choice("action", ("copy", "constant", "skip"), required=True, default="copy"),
        text("constant", help="Value for every row when the action is constant"),
        integer("confidence", readonly=True),
        text("note"),
    ],
    record_name=("target_name",),
    list_columns=("plan_table_id", "target_name", "source_column_id", "action", "constant", "confidence"),
    order_by=("plan_table_id", "id"),
    inherit=(Through("plan_table_id"),),
    creatable=False,
)

runs = Table(
    "fy_runs",
    "Runs",
    [
        ref("plan_id", "fy_plans", required=True, title="Plan"),
        choice("kind", ("full", "schema"), required=True, default="full"),
        choice(
            "status",
            ("running", "done", "partial", "failed", "stopped", "interrupted"),
            required=True,
            default="running",
            help="partial: it finished, but some rows or keys were refused; the log says which",
        ),
        datetime("started_at"),
        datetime("finished_at"),
        datetime("heartbeat_at"),
        integer("tables_total"),
        integer("tables_done"),
        integer("rows_read"),
        integer("rows_written"),
        integer("rows_failed"),
        integer("errors"),
        integer("warnings"),
        decimal("seconds", scale=1),
        boolean("stop_requested"),
        longtext("context", help="Who started it, from where, with which software"),
    ],
    description="Every execution of a plan, with its log",
    record_name=("plan_id", "started_at"),
    list_columns=("plan_id", "started_at", "status", "tables_done", "rows_written", "errors", "seconds"),
    inherit=(Through("plan_id"),),
    creatable=False,
    editable=False,
    actions=(Action("live", "Open the run", view="/ferry/runs/{id}", operation="R"),),
)

run_tables = Table(
    "fy_run_tables",
    "Run tables",
    [
        ref("run_id", "fy_runs", required=True, title="Run"),
        text("table_name", required=True),
        text("source_name"),
        integer("position"),
        choice("status", ("waiting", "running", "done", "failed"), required=True, default="waiting"),
        integer("rows_source"),
        integer("rows_read"),
        integer("rows_written"),
        integer("rows_failed"),
        decimal("seconds", scale=2),
        text("message"),
    ],
    record_name=("table_name",),
    list_columns=("run_id", "position", "table_name", "status", "rows_source", "rows_written", "rows_failed", "seconds"),
    order_by=("run_id", "position"),
    inherit=(Through("run_id"),),
    creatable=False,
    editable=False,
)

run_events = Table(
    "fy_run_events",
    "Run log",
    [
        ref("run_id", "fy_runs", required=True, title="Run"),
        choice("level", ("info", "warning", "error"), required=True),
        text("phase", length=20),
        text("table_name"),
        longtext("message"),
    ],
    record_name=("phase", "table_name"),
    list_columns=("run_id", "created_at", "level", "phase", "table_name", "message"),
    search=("table_name", "message"),
    order_by=("run_id", "id"),
    inherit=(Through("run_id"),),
    creatable=False,
    editable=False,
)

ALL = [
    databases,
    captures,
    tables,
    columns,
    relations,
    indexes,
    audits,
    findings,
    plans,
    plan_tables,
    plan_columns,
    runs,
    run_tables,
    run_events,
]
