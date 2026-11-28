"""Building plans: a mirror of the source, or a source mapped onto an existing target."""

from __future__ import annotations

import copy

from ferry.engine.model import ColumnMap, Plan, TableInfo, TableMap
from ferry.engine.order import load_order


def ordered(tables: list[TableMap], target: list[TableInfo]) -> list[TableMap]:
    """Gives every table map its load position from the relations of the target."""
    by_target = {tm.target: tm for tm in tables}
    edges = [(t.name, fk.parent) for t in target if t.name in by_target for fk in t.foreign_keys]
    order = load_order(by_target, edges)
    for position, name in enumerate(order.sequence):
        by_target[name].order = position
    return sorted(tables, key=lambda tm: tm.order)


def mirror(name: str, source_engine: str, target_engine: str, tables: list[TableInfo], **options: object) -> Plan:
    """The source as it is, in another engine: same tables, same columns, same keys."""
    target = [copy.deepcopy(t) for t in tables]
    maps = [TableMap(t.name, t.name, [ColumnMap(c.name, c.name) for c in t.columns]) for t in tables]
    return Plan(name, source_engine, target_engine, ordered(maps, target), target, **options)  # type: ignore[arg-type]
