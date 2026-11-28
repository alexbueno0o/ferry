"""Ferry's own settings, read from FERRY_* environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data: Path
    browse_roots: tuple[Path, ...]
    secret: str

    @classmethod
    def load(cls) -> Config:
        data = Path(os.environ.get("FERRY_DATA", "ferry-data")).resolve()
        roots = tuple(Path(p).resolve() for p in os.environ.get("FERRY_BROWSE_ROOTS", "").split(os.pathsep) if p.strip())
        return cls(data=data, browse_roots=roots or (data,), secret=os.environ.get("FERRY_SECRET", ""))
