"""Database passwords are stored encrypted with a key that never enters the database.

The key comes from FERRY_SECRET, or from a file created next to the data the first time.
"""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken

from ferry.config import Config


def key(config: Config | None = None) -> bytes:
    config = config or Config.load()
    if config.secret:
        return config.secret.encode()
    path = config.data / ".secret-key"
    if not path.exists():
        config.data.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Fernet.generate_key())
        os.chmod(path, 0o600)
    return path.read_bytes().strip()


def seal(password: str, config: Config | None = None) -> str:
    return Fernet(key(config)).encrypt(password.encode()).decode() if password else ""


def unseal(token: str | None, config: Config | None = None) -> str:
    if not token:
        return ""
    try:
        return Fernet(key(config)).decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("The stored password cannot be read with this key. Set it again.") from exc
