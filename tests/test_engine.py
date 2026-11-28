"""The engine on its own: names, order, matching, conversion, schema rules and Access helpers."""

from datetime import date, datetime
from decimal import Decimal
from urllib.parse import unquote_plus

import pytest

from ferry.engine.catalog import by_name, index_rows, relation_rows_to_keys
from ferry.engine.connect import Target, url
from ferry.engine.convert import Converter, repair_text, to_bool
from ferry.engine.mapping import match, normalize, risk, stems
from ferry.engine.model import Column, ColumnMap, ForeignKey, Index, Plan, TableInfo, TableMap
from ferry.engine.naming import Conventions, valid_pascal_token
from ferry.engine.order import load_order
from ferry.engine.schema import script


@pytest.mark.parametrize(
    ("token", "ok"),
    [
        ("Capture", True),
        ("OEMs", True),
        ("VPRegion", True),
        ("CO2", True),
        ("IncrementoX", True),
        ("mdm", True),
        ("PLant", False),
        ("MDm", False),
        ("IMport", False),
    ],
)
def test_pascal_tokens(token: str, ok: bool) -> None:
    assert valid_pascal_token(token) is ok


def test_conventions_point_at_the_broken_part() -> None:
    pascal = Conventions()
    assert pascal.bad_tokens("IDCustomers_Desc") == []
    assert pascal.bad_tokens("IMport_Date") == ["IMport"]
    assert pascal.suggest("IMport_Date") == "Import_Date"
    assert pascal.suggest("Container Code") == "Container_Code"
    snake = Conventions.named("snake")
    assert snake.bad_tokens("customer_id") == [] and snake.bad_tokens("CustomerId") == ["CustomerId"]
    assert snake.suggest("CustomerId") == "customer_id"
    assert snake.expected_pk("orders") == "id" and pascal.expected_pk("Orders") == "IDOrders"


def test_load_order_parents_first_and_cycles_as_a_block() -> None:
    order = load_order(
        ["Invoices", "Customers", "Ports", "Vessels", "Cargo"],
        [
            ("Invoices", "Customers"),
            ("Customers", "Ports"),
            ("Ports", "Customers"),
            ("Vessels", "Customers"),
            ("Cargo", "Vessels"),
            ("Cargo", "Cargo"),
        ],
    )
    assert order.sequence == ["Customers", "Ports", "Invoices", "Vessels", "Cargo"]
    assert order.cycles == [["Customers", "Ports"]]
    assert order.levels["Customers"] == order.levels["Ports"] == 0 and order.levels["Cargo"] == 2


def test_table_matching() -> None:
    pairs = {
        (m.source, m.target): m.confidence
        for m in match(
            ["tblCustomers", "Orders", "OrderLines", "Misc"], ["customers", "orders", "order_lines", "invoices"], prefixes=("tbl",)
        )
    }
    assert pairs == {("tblCustomers", "customers"): 100, ("Orders", "orders"): 100, ("OrderLines", "order_lines"): 100}


def test_stems_see_through_styles() -> None:
    assert stems("CreationDate") >= stems("created_on")
    assert stems("IDPorts_Home") == stems("home_port_id")
    assert normalize("Container Code") == normalize("container_code")


def test_risks() -> None:
    text = Column("t", "text", length=80)
    assert risk(Column("s", "text", length=200), text).level == "warning"
    assert risk(None, Column("r", "int", nullable=False)).level == "error"
    assert risk(None, Column("r", "text", nullable=False), "EUR").level == "ok"
    assert risk(Column("s", "float"), Column("t", "int")).message.startswith("Decimals")
    assert risk(Column("s", "binary"), Column("t", "int")).level == "error"
    assert risk(Column("s", "int"), Column("t", "bigint")).level == "ok"


def test_conversions_count_what_changed() -> None:
    converter = Converter(
        [Column("name", "text", length=5), Column("flag", "bool"), Column("n", "int"), Column("d", "date"), Column("x", "decimal")]
    )
    row = converter.row({"name": "CafÃ© au lait", "flag": -1, "n": "12.0", "d": "31/12/2025", "x": 1.1})
    assert row == {"name": "Café ", "flag": True, "n": 12, "d": date(2025, 12, 31), "x": Decimal("1.1")}
    assert converter.row({"n": "twelve", "flag": "maybe"}) == {"n": None, "flag": None}
    assert converter.failed == {"n": 1, "flag": 1}
    assert converter.truncated == {"name": 1} and converter.repaired == {"name": 1}
    assert any("cut to fit: name (1)" in line for line in converter.summary())


def test_text_repair_leaves_good_text_alone() -> None:
    assert repair_text("Gdańsk") == "Gdańsk"
    assert repair_text("Montr\u00c3\u00a9al") == "Montréal"
    assert to_bool("Sí") is True and to_bool(0) is False


def plan_for(engine: str) -> Plan:
    parent = TableInfo(
        "Parent",
        [Column("IDParent", "int", primary_key=True, nullable=False), Column("Name", "longtext", unique=True)],
        indexes=[Index("by_name", ["Name"], True), Index("pk_twin", ["IDParent"], True)],
    )
    child = TableInfo(
        "Child",
        [
            Column("IDChild", "int", primary_key=True, nullable=False),
            Column("IDParent", "int"),
            Column("IDOther", "int"),
            Column("Stamp", "datetime"),
        ],
        foreign_keys=[
            ForeignKey("r1", ["IDParent"], "Parent", ["IDParent"]),
            ForeignKey("loose", ["IDOther"], "Parent", ["IDParent"], enforced=False),
        ],
        indexes=[Index("dup1", ["IDParent"]), Index("dup2", ["IDParent"])],
    )
    maps = [TableMap("Parent", "Parent", [ColumnMap("IDParent", "IDParent")], order=0), TableMap("Child", "Child", [], order=1)]
    return Plan("p", "access", engine, maps, [parent, child])


def test_sql_server_rules() -> None:
    sql = script(plan_for("sqlserver"))
    assert "[Name] NVARCHAR(450)" in sql, "indexed text is shortened to what SQL Server can index"
    assert "WHERE [Name] IS NOT NULL" in sql, "nullable unique becomes a filtered index, like Access"
    assert "pk_twin" not in sql and sql.count("ON [Child] ([IDParent])") == 1, "no index repeating the key, no duplicates"
    assert "fk_Child_IDParent" in sql and "fk_Child_IDOther" not in sql, "unenforced relations get no foreign key"
    assert "ix_Child_IDOther" in sql, "but they keep an index"
    assert "DATETIME2" in sql


def test_other_engines() -> None:
    assert "VARCHAR(768)" in script(plan_for("mysql"))
    sqlite = script(plan_for("sqlite"))
    assert 'CONSTRAINT "fk_Child_IDParent" FOREIGN KEY' in sqlite and "ALTER TABLE" not in sqlite
    assert "WHERE" not in script(plan_for("postgresql"))


def test_plans_travel_as_json() -> None:
    plan = plan_for("postgresql")
    again = Plan.from_json(plan.to_json())
    assert again == plan
    with pytest.raises(ValueError):
        Plan.from_json('{"format": "something else"}')


def test_access_relations_and_indexes_from_catalog_rows() -> None:
    rows = [
        ("CustomersOrders", "Orders", "IDCustomers", "Customers", "IDCustomers", 0, 0),
        ("Loose", "Orders", "IDRegion", "Regions", "IDRegions", 2, 0),
        ("Cascade", "Lines", "IDOrders", "Orders", "IDOrders", 0x1000 | 0x100, 0),
    ]
    keys = relation_rows_to_keys(rows)
    assert [fk.enforced for fk in keys["Orders"]] == [True, False]
    assert keys["Lines"][0].on_delete == "CASCADE" and keys["Lines"][0].on_update == "CASCADE"
    stats = [
        (None, None, "Orders", None, None, None, 0, None, None),
        (None, None, "Orders", 0, None, "PrimaryKey", 3, 1, "IDOrders"),
        (None, None, "Orders", 1, None, "ByDate", 3, 1, "OrderDate"),
        (None, None, "Orders", 0, None, "Code", 3, 2, "Line"),
        (None, None, "Orders", 0, None, "Code", 3, 1, "Series"),
    ]
    assert [(i.name, i.columns, i.unique) for i in index_rows(stats)] == [
        ("ByDate", ["OrderDate"], False),
        ("Code", ["Series", "Line"], True),
    ]


def test_native_type_names() -> None:
    assert by_name("YESNO") == "bool" and by_name("COUNTER") == "int" and by_name("MEMO") == "longtext"
    assert by_name("CURRENCY") == "decimal" and by_name("NVARCHAR(50)") == "text" and by_name("GEOGRAPHY") == "other"


def test_connection_strings_stay_on_one_line() -> None:
    access = unquote_plus(str(url(Target("access", file_path=r"C:\data\legacy.accdb"), read_only=True)))
    assert "\n" not in access and "DBQ=C:\\data\\legacy.accdb;" in access and "ReadOnly=1" in access
    assert "{Microsoft Access Driver (*.mdb, *.accdb)}" in access
    assert str(url(Target("sqlite", file_path="/tmp/x.db"), read_only=True)).endswith("?mode=ro&uri=true")
    assert (
        url(Target("postgresql", host="db", port=5432, database="app", username="u", password="p@ss"))
        == "postgresql+psycopg://u:p%40ss@db:5432/app"
    )


def test_datetime_values_keep_their_time() -> None:
    converter = Converter([Column("when", "datetime")])
    assert converter.value("when", "2026-03-01 10:30:00") == datetime(2026, 3, 1, 10, 30)


def test_reflected_types() -> None:
    import sqlalchemy as sa
    from sqlalchemy.dialects import mysql

    from ferry.engine.catalog import generic

    assert generic(mysql.TINYINT(display_width=1)) == "bool" and generic(mysql.TINYINT()) in ("smallint", "int")
    assert generic(sa.String(50)) == "text" and generic(sa.String()) == "longtext" and generic(sa.Numeric(10, 2)) == "decimal"
