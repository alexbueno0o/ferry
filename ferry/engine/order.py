"""The order to load tables in: parents before children, and the cycles that prevent a strict one."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass
class Order:
    sequence: list[str]
    levels: dict[str, int]
    cycles: list[list[str]]


def load_order(tables: Iterable[str], edges: Iterable[tuple[str, str]]) -> Order:
    """Topological order of child -> parent edges, stable and alphabetical within a level.

    Tables that point at each other form a cycle; the cycle is loaded as one block, at the level
    after everything it depends on, and its foreign keys are created once all the data is in.
    """
    names = sorted(set(tables), key=str.lower)
    known = set(names)
    parents: dict[str, set[str]] = {n: set() for n in names}
    for child, parent in edges:
        if child in known and parent in known and child != parent:
            parents[child].add(parent)
    components = strongly_connected(parents)
    component_of = {name: i for i, members in enumerate(components) for name in members}
    depends = {i: {component_of[p] for n in members for p in parents[n]} - {i} for i, members in enumerate(components)}
    levels: dict[str, int] = {}
    sequence: list[str] = []
    placed: set[int] = set()
    level = 0
    while len(placed) < len(components):
        ready = sorted((i for i in depends if i not in placed and depends[i] <= placed), key=lambda i: components[i][0].lower())
        for i in ready:
            for name in components[i]:
                levels[name] = level
            sequence += components[i]
        placed |= set(ready)
        level += 1
    cycles = [members for members in components if len(members) > 1]
    return Order(sequence, levels, cycles)


def strongly_connected(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan's algorithm; every table ends up in exactly one component, sorted by name."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []
    counter = 0

    def visit(node: str) -> None:
        nonlocal counter
        index[node] = low[node] = counter
        counter += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            component = []
            while True:
                item = stack.pop()
                on_stack.discard(item)
                component.append(item)
                if item == node:
                    break
            found.append(sorted(component, key=str.lower))

    for node in sorted(graph):
        if node not in index:
            visit(node)
    return found
