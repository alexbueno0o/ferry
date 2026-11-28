"""A relationship map: tables in columns by load order, parents on the left, children on the right."""

from __future__ import annotations

from dataclasses import dataclass

from ferry.engine.model import TableInfo
from ferry.engine.order import Order

WIDTH, HEIGHT, GAP_X, GAP_Y, PAD = 190, 46, 96, 16, 20


@dataclass
class Node:
    name: str
    x: int
    y: int
    rows: int | None
    columns: int


@dataclass
class Edge:
    path: str
    enforced: bool
    label: str


@dataclass
class Diagram:
    width: int
    height: int
    nodes: list[Node]
    edges: list[Edge]


def layout(tables: list[TableInfo], order: Order) -> Diagram:
    columns: dict[int, list[TableInfo]] = {}
    for t in tables:
        columns.setdefault(order.levels.get(t.name, 0), []).append(t)
    nodes: dict[str, Node] = {}
    for level, members in sorted(columns.items()):
        for row, t in enumerate(sorted(members, key=lambda x: x.name.lower())):
            nodes[t.name] = Node(t.name, PAD + level * (WIDTH + GAP_X), PAD + row * (HEIGHT + GAP_Y), t.rows, len(t.columns))
    edges = []
    for t in tables:
        for fk in t.foreign_keys:
            child, parent = nodes.get(t.name), nodes.get(fk.parent)
            if child is None or parent is None or child is parent:
                continue
            if parent.x < child.x:
                x1, y1, x2, y2 = parent.x + WIDTH, parent.y + HEIGHT / 2, child.x, child.y + HEIGHT / 2
                bend = (x2 - x1) / 2
                path = f"M{x1:.0f},{y1:.0f} C{x1 + bend:.0f},{y1:.0f} {x2 - bend:.0f},{y2:.0f} {x2:.0f},{y2:.0f}"
            else:
                x1, y1, x2, y2 = parent.x + WIDTH, parent.y + HEIGHT / 2, child.x + WIDTH, child.y + HEIGHT / 2
                reach = 40 + abs(y2 - y1) / 6
                path = f"M{x1:.0f},{y1:.0f} C{x1 + reach:.0f},{y1:.0f} {x2 + reach:.0f},{y2:.0f} {x2:.0f},{y2:.0f}"
            edges.append(Edge(path, fk.enforced, f"{t.name}.{', '.join(fk.columns)} → {fk.parent}"))
    width = max((n.x for n in nodes.values()), default=0) + WIDTH + PAD * 2 + 40
    height = max((n.y for n in nodes.values()), default=0) + HEIGHT + PAD * 2
    return Diagram(int(width), int(height), list(nodes.values()), edges)
