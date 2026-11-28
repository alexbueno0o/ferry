"""Browsing the server's folders to pick a database file, without leaving the allowed roots."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DATABASE_FILES = (".mdb", ".accdb", ".db", ".sqlite", ".sqlite3")


@dataclass
class Entry:
    name: str
    path: Path
    folder: bool
    size: int = 0


def allowed(path: Path, roots: tuple[Path, ...]) -> bool:
    resolved = path.resolve()
    return any(resolved == root or root in resolved.parents for root in roots)


def listing(path: Path, roots: tuple[Path, ...]) -> list[Entry]:
    if not allowed(path, roots) or not path.is_dir():
        raise PermissionError("This folder is outside the folders Ferry may read.")
    entries = []
    for child in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if child.name.startswith("."):
            continue
        if child.is_dir():
            entries.append(Entry(child.name, child, True))
        elif child.suffix.lower() in DATABASE_FILES:
            entries.append(Entry(child.name, child, False, child.stat().st_size))
    return entries
