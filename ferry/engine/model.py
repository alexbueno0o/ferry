"""What Ferry knows about a database and a migration, independent of where it is stored.

These objects travel: the web app builds them from its tables, the command line reads them
from a package, and the engine only ever sees them.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

TYPES = ("int", "bigint", "smallint", "decimal", "float", "bool", "text", "longtext", "date", "datetime", "time", "binary", "guid", "other")
INTEGERS = ("smallint", "int", "bigint")
NUMBERS = (*INTEGERS, "decimal", "float")
TEXTS = ("text", "longtext")


@dataclass
class Column:
    name: str
    type: str = "text"
    native: str = ""
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    nullable: bool = True
    primary_key: bool = False
    autoincrement: bool = False
    default: str | None = None
    unique: bool = False


@dataclass
class Index:
    name: str
    columns: list[str]
    unique: bool = False


@dataclass
class ForeignKey:
    name: str
    columns: list[str]
    parent: str
    parent_columns: list[str]
    enforced: bool = True
    on_delete: str | None = None
    on_update: str | None = None


@dataclass
class TableInfo:
    name: str
    columns: list[Column] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    rows: int | None = None

    @property
    def primary_key(self) -> list[str]:
        return [c.name for c in self.columns if c.primary_key]

    def column(self, name: str) -> Column | None:
        lowered = name.lower()
        return next((c for c in self.columns if c.name.lower() == lowered), None)


@dataclass
class ColumnMap:
    target: str
    source: str | None = None
    constant: str | None = None


@dataclass
class TableMap:
    source: str
    target: str
    columns: list[ColumnMap] = field(default_factory=list)
    clear: bool = False
    order: int = 0


@dataclass
class Plan:
    """Everything a run needs: the target schema, what goes where and in which order."""

    name: str
    source_engine: str
    target_engine: str
    tables: list[TableMap]
    target: list[TableInfo]
    create_schema: bool = True
    drop_existing: bool = False
    bulk: bool = True
    batch_size: int = 1000
    unenforced_foreign_keys: bool = False

    def table(self, target: str) -> TableMap:
        return next(t for t in self.tables if t.target == target)

    def target_table(self, name: str) -> TableInfo:
        return next(t for t in self.target if t.name == name)

    def to_json(self) -> str:
        return json.dumps({"format": "ferry-plan/1", **asdict(self)}, indent=2, ensure_ascii=False, default=str)

    @classmethod
    def from_json(cls, text: str) -> Plan:
        data: dict[str, Any] = json.loads(text)
        if data.pop("format", None) != "ferry-plan/1":
            raise ValueError("This file is not a Ferry plan.")
        tables = [TableMap(**{**t, "columns": [ColumnMap(**c) for c in t["columns"]]}) for t in data.pop("tables")]
        target = [
            TableInfo(
                name=t["name"],
                rows=t.get("rows"),
                columns=[Column(**c) for c in t["columns"]],
                foreign_keys=[ForeignKey(**f) for f in t["foreign_keys"]],
                indexes=[Index(**i) for i in t["indexes"]],
            )
            for t in data.pop("target")
        ]
        return cls(tables=tables, target=target, **data)
