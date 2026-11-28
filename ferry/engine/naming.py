"""Naming conventions a database can be checked against.

Two styles ship: PascalCase tokens joined by underscores with keys named ID + table (the classic
house style of many Access applications), and snake_case with `id` keys.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

RESERVED = frozenset(
    [
        "ACTION",
        "BEGIN",
        "CASE",
        "CHECK",
        "CLOSE",
        "COLUMN",
        "CONSTRAINT",
        "COUNT",
        "CURRENT",
        "CURSOR",
        "DATE",
        "DAY",
        "DEFAULT",
        "DISTINCT",
        "ELSE",
        "END",
        "EXEC",
        "FILE",
        "FOREIGN",
        "FROM",
        "FUNCTION",
        "GO",
        "GRANT",
        "GROUP",
        "IDENTITY",
        "INDEX",
        "JOIN",
        "KEY",
        "LANGUAGE",
        "LEVEL",
        "LOGIN",
        "MAX",
        "MIN",
        "MONTH",
        "NULL",
        "OPEN",
        "OPTION",
        "ORDER",
        "PASSWORD",
        "PERCENT",
        "PRIMARY",
        "PROCEDURE",
        "PUBLIC",
        "REFERENCES",
        "REVOKE",
        "ROLE",
        "ROW",
        "RULE",
        "SCHEMA",
        "SELECT",
        "SESSION",
        "SIZE",
        "STATUS",
        "SUM",
        "SYSTEM",
        "TABLE",
        "THEN",
        "TIME",
        "TIMESTAMP",
        "TRANSACTION",
        "TRIGGER",
        "TYPE",
        "UNION",
        "UNIQUE",
        "USER",
        "VALUE",
        "VALUES",
        "VIEW",
        "WHEN",
        "WHERE",
        "WITH",
        "YEAR",
    ]
)


def valid_pascal_token(token: str) -> bool:
    """A token follows PascalCase when it reads as words, acronyms and numbers.

    Lowercase or one-letter tokens pass. Words are one capital and lowercase letters. A block of
    capitals is an acronym when it ends the token, is followed by digits or by a plural "s"
    (OEMs). An acronym of three or more letters followed by lowercase lends its last letter to the
    next word (VPRegion). Two capitals followed by lowercase is a typo (PLant, MDm).
    """
    if len(token) <= 1 or not re.search(r"[A-Z]", token):
        return True
    pos, size = 0, len(token)
    if m := re.match(r"[a-z][a-z0-9]*", token):
        pos = m.end()
    while pos < size:
        rest = token[pos:]
        if m := re.match(r"[A-Z][a-z0-9]+", rest):
            pos += m.end()
            continue
        if pos == size - 1 and token[pos].isupper():
            return True
        if m := re.match(r"[0-9]+", rest):
            pos += m.end()
            continue
        run = re.match(r"[A-Z]+", rest)
        if run is None:
            return False
        after = rest[run.end() :]
        if not after or after[0].isdigit():
            pos += run.end()
            continue
        if after[0] == "s" and (len(after) == 1 or after[1].isupper()):
            pos += run.end() + 1
            continue
        if run.end() >= 3 and after[0].islower():
            pos += run.end() - 1
            continue
        return False
    return True


@dataclass(frozen=True)
class Conventions:
    style: str = "pascal"
    key_prefixes: tuple[str, ...] = ("IDx", "ID")
    required_columns: tuple[str, ...] = ()
    known_good: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def named(cls, style: str, required: str = "", known_good: str = "") -> Conventions:
        split = lambda raw: tuple(p.strip() for p in raw.replace("\n", ",").split(",") if p.strip())  # noqa: E731
        return cls(style=style, required_columns=split(required), known_good=frozenset(split(known_good)))

    def expected_pk(self, table: str) -> str | None:
        return {"pascal": f"ID{table}", "snake": "id"}.get(self.style)

    def expected_fk(self, parent: str, parent_pk: str) -> str | None:
        return {"pascal": parent_pk, "snake": f"{parent}_id"}.get(self.style)

    def bad_tokens(self, identifier: str) -> list[str]:
        if self.style == "snake":
            return [] if re.fullmatch(r"[a-z][a-z0-9_]*", identifier) else [identifier]
        if self.style != "pascal" or identifier in self.known_good:
            return []
        bad = []
        for index, token in enumerate(identifier.split("_")):
            body = token
            if index == 0:
                prefix = next((p for p in self.key_prefixes if token.startswith(p)), "")
                body = token[len(prefix) :]
            if body and body not in self.known_good and not valid_pascal_token(body):
                bad.append(token)
        return bad

    def suggest(self, identifier: str) -> str:
        fixed = re.sub(r"\s+", "_", identifier.strip())
        if self.style == "snake":
            return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", fixed).lower()
        tokens = fixed.split("_")
        for index, token in enumerate(tokens):
            prefix = next((p for p in self.key_prefixes if index == 0 and token.startswith(p)), "")
            body = token[len(prefix) :]
            if body and not valid_pascal_token(body):
                tokens[index] = prefix + re.sub(r"[A-Z]{2}(?=[a-z])", lambda m: m[0][0] + m[0][1].lower(), body)
        return "_".join(tokens)


def has_spaces(identifier: str) -> bool:
    return bool(re.search(r"\s", identifier))


def is_reserved(identifier: str) -> bool:
    return identifier.upper() in RESERVED
