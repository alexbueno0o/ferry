"""Matching a source to a target: tables to tables, columns to columns, and how risky each pair is."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher

from ferry.engine.model import INTEGERS, NUMBERS, TEXTS, Column

TABLE_PREFIXES = ("tbl", "tb", "t", "x", "z")
SIZES = {"smallint": 1, "int": 2, "bigint": 3}


def normalize(name: str, prefixes: Iterable[str] = ()) -> str:
    flat = re.sub(r"[^a-z0-9]", "", name.lower())
    for prefix in prefixes:
        if flat.startswith(prefix) and len(flat) > len(prefix) + 2 and re.match(rf"{prefix}[_\sA-Z]", name, re.I):
            return flat[len(prefix) :]
    return flat


NOISE = {"id", "is", "has", "on", "at", "the", "of", "by", "fk", "pk", "tbl"}
DESCRIBING = {"name", "description", "title", "label", "desc"}


def stems(name: str) -> set[str]:
    """Word stems of a name in any style: CreationDate, created_on and CREATED-ON all give {crea}."""
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name)
    return {w.lower()[:4] for w in words if len(w) >= 3 and w.lower() not in NOISE}


def describes(name: str) -> bool:
    """The column people read to recognise a row: Name, Description, or Customers_Desc in house style."""
    lowered = name.lower()
    return lowered in DESCRIBING or lowered.endswith(("_desc", "_name", "description"))


def similarity(a: str, b: str) -> int:
    return round(SequenceMatcher(None, a, b).ratio() * 100)


@dataclass
class Match:
    source: str
    target: str
    confidence: int


def match(sources: Iterable[str], targets: Iterable[str], minimum: int = 75, prefixes: Iterable[str] = ()) -> list[Match]:
    """Pairs names one to one: exact matches first (100), then the closest remaining ones."""
    left = {s: normalize(s, prefixes) for s in sources}
    right = {t: normalize(t, prefixes) for t in targets}
    pairs: list[Match] = []
    used_left: set[str] = set()
    used_right: set[str] = set()
    for s, ns in left.items():
        exact = next((t for t, nt in right.items() if nt == ns and t not in used_right), None)
        if exact:
            pairs.append(Match(s, exact, 100))
            used_left.add(s)
            used_right.add(exact)
    candidates = sorted(
        ((similarity(ns, nt), s, t) for s, ns in left.items() if s not in used_left for t, nt in right.items() if t not in used_right),
        key=lambda x: (-x[0], x[1].lower(), x[2].lower()),
    )
    for score, s, t in candidates:
        if score < minimum:
            break
        if s in used_left or t in used_right:
            continue
        pairs.append(Match(s, t, score))
        used_left.add(s)
        used_right.add(t)
    return pairs


@dataclass
class Risk:
    level: str
    message: str


def risk(source: Column | None, target: Column, constant: str | None = None) -> Risk:
    """What can go wrong when `source` lands in `target`."""
    if source is None:
        if constant not in (None, ""):
            return Risk("ok", f"Always {constant}")
        if not target.nullable and not target.default and not target.autoincrement:
            return Risk("error", "Required in the target and nothing feeds it. Map a column or set a constant.")
        return Risk("info", "Stays empty")
    s, t = source.type, target.type
    if not target.nullable and source.nullable and not target.default:
        tail = " Empty source values will fail unless they are filled."
    else:
        tail = ""
    if s == t:
        if s == "text" and source.length and target.length and source.length > target.length:
            return Risk("warning", f"Text longer than {target.length} characters is cut." + tail)
        if s == "decimal" and (source.scale or 0) > (target.scale or 0):
            return Risk("warning", f"Rounded to {target.scale or 0} decimals." + tail)
        return Risk("warning" if tail else "ok", tail.strip() or "Same type")
    if s in INTEGERS and t in INTEGERS:
        if SIZES[s] > SIZES[t]:
            return Risk("warning", "Large numbers may not fit." + tail)
        return Risk("warning" if tail else "ok", tail.strip() or "Wider integer")
    if t in TEXTS:
        if t == "text" and s == "longtext":
            return Risk("warning", f"Long text is cut to {target.length or 255} characters." + tail)
        return Risk("warning" if tail else "ok", tail.strip() or "Written as text")
    if s in TEXTS and t in (*NUMBERS, "bool", "date", "datetime", "time", "guid"):
        return Risk("warning", f"Only text that reads as {t} converts; the rest is left empty and counted." + tail)
    if s in ("decimal", "float") and t in INTEGERS:
        return Risk("warning", "Decimals are dropped." + tail)
    if s == "datetime" and t == "date":
        return Risk("warning", "The time of day is dropped." + tail)
    if {s, t} <= {"bool", *INTEGERS} or (s in NUMBERS and t in NUMBERS) or (s == "date" and t == "datetime"):
        return Risk("warning" if tail else "ok", tail.strip() or f"{s} to {t}")
    if s == "binary" or t == "binary":
        return Risk("error", "Binary data only goes into binary columns.")
    return Risk("warning", f"{s} to {t} is converted value by value; failures are left empty and counted." + tail)
