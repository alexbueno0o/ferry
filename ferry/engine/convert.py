"""Turning each source value into what the target column accepts, and counting what had to change."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from ferry.engine.model import INTEGERS, TEXTS, Column

TRUE = {"1", "-1", "true", "yes", "y", "si", "sí", "s", "on", "t", "verdadero"}
FALSE = {"0", "false", "no", "n", "off", "f", "", "falso"}
LIMITS = {"smallint": 2**15, "int": 2**31, "bigint": 2**63}
MOJIBAKE = ("Ã", "Â", "â€")


class Unconvertible(ValueError):
    pass


def repair_text(value: str) -> str:
    """Text read twice as UTF-8 (CafÃ© for Café) is repaired; anything else is left alone."""
    value = value.replace("\x00", "")
    if any(mark in value for mark in MOJIBAKE):
        for codec in ("cp1252", "latin-1"):
            try:
                repaired = value.encode(codec).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if repaired != value:
                return repaired
    return value


def to_text(value: Any) -> str:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("cp1252", errors="replace")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime | date | time):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return str(value)


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float | Decimal):
        return value != 0
    text = to_text(value).strip().lower()
    if text in TRUE:
        return True
    if text in FALSE:
        return False
    raise Unconvertible(text)


def to_int(value: Any, family: str) -> int:
    if isinstance(value, bool):
        number = int(value)
    elif isinstance(value, int):
        number = value
    else:
        try:
            exact = Decimal(to_text(value).strip().replace(",", "."))
        except InvalidOperation as exc:
            raise Unconvertible(value) from exc
        if exact != exact.to_integral_value():
            raise Unconvertible(value)
        number = int(exact)
    if not -LIMITS[family] <= number < LIMITS[family]:
        raise Unconvertible(value)
    return number


def to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return Decimal(int(value))
    try:
        return Decimal(str(value).strip().replace(",", ".")) if not isinstance(value, float) else Decimal(repr(value))
    except InvalidOperation as exc:
        raise Unconvertible(value) from exc


def to_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = to_text(value).strip()
    for parse in (datetime.fromisoformat, lambda s: datetime.strptime(s, "%d/%m/%Y %H:%M:%S"), lambda s: datetime.strptime(s, "%d/%m/%Y")):
        try:
            return parse(text)
        except ValueError:
            continue
    raise Unconvertible(value)


def to_time(value: Any) -> time:
    if isinstance(value, time):
        return value
    if isinstance(value, datetime):
        return value.time()
    try:
        return time.fromisoformat(to_text(value).strip())
    except ValueError as exc:
        raise Unconvertible(value) from exc


class Converter:
    """One per target table. Problems are counted per column so a log line appears once, not per row."""

    def __init__(self, columns: list[Column]) -> None:
        self.columns = {c.name: c for c in columns}
        self.truncated: Counter[str] = Counter()
        self.failed: Counter[str] = Counter()
        self.repaired: Counter[str] = Counter()
        self._casts = {c.name: self._cast(c) for c in columns}

    def _cast(self, c: Column) -> Callable[[Any], Any]:
        f = c.type
        if f in TEXTS or f == "other":
            limit = c.length if f == "text" else None

            def text(value: Any) -> str:
                raw = to_text(value)
                fixed = repair_text(raw)
                if fixed != raw:
                    self.repaired[c.name] += 1
                if limit and len(fixed) > limit:
                    self.truncated[c.name] += 1
                    return fixed[:limit]
                return fixed

            return text
        if f in INTEGERS:
            return lambda v: to_int(v, f)
        if f == "decimal":
            return to_decimal
        if f == "float":
            return lambda v: float(to_decimal(v))
        if f == "bool":
            return to_bool
        if f == "datetime":
            return to_datetime
        if f == "date":
            return lambda v: to_datetime(v).date()
        if f == "time":
            return to_time
        if f == "guid":
            return lambda v: str(uuid.UUID(to_text(v).strip("{} ")))
        return lambda v: v

    def value(self, column: str, raw: Any) -> Any:
        if raw is None:
            return None
        try:
            return self._casts[column](raw)
        except (Unconvertible, ValueError, TypeError, OverflowError):
            self.failed[column] += 1
            return None

    def row(self, values: dict[str, Any]) -> dict[str, Any]:
        return {name: self.value(name, raw) for name, raw in values.items()}

    def summary(self) -> list[str]:
        lines = []
        for label, counter in (
            ("cut to fit", self.truncated),
            ("left empty because they did not convert", self.failed),
            ("repaired encoding", self.repaired),
        ):
            if counter:
                detail = ", ".join(f"{name} ({n:,})" for name, n in counter.most_common())
                lines.append(f"Values {label}: {detail}")
        return lines
