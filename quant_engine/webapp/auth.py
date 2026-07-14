"""Local auth for the webapp (Phase D1) — users table + bcrypt + sessions.

PoC-grade by design: bcrypt-hashed passwords in the local SQLite, a signed
session cookie (starlette SessionMiddleware). No email verification, rate
limiting, or HTTPS handling — this runs on localhost for one person.
"""
from __future__ import annotations

import secrets
import sqlite3
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import bcrypt

from ..health.logger import get_logger

log = get_logger("webapp")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class AuthError(Exception):
    """User-facing auth failure (safe to render)."""


class UserStore:
    """Users in the same SQLite file as the engine data."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        with self._conn() as con:
            con.executescript(_SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def create_user(self, email: str, password: str) -> int:
        email = email.strip().lower()
        if "@" not in email or len(email) < 5:
            raise AuthError("Please enter a valid email address.")
        if len(password) < 8:
            raise AuthError("Password must be at least 8 characters.")
        pw_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode()
        try:
            with self._conn() as con:
                cur = con.execute(
                    "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                    (email, pw_hash, datetime.now(timezone.utc).isoformat()),
                )
                log.info("user created: {}", email)
                return int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise AuthError("An account with this email already exists.") from exc

    def verify_user(self, email: str, password: str) -> Optional[dict[str, Any]]:
        email = email.strip().lower()
        with self._conn() as con:
            row = con.execute(
                "SELECT id, email, password_hash FROM users WHERE email = ?", (email,)
            ).fetchone()
        if row is None:
            return None
        if not bcrypt.checkpw(password.encode("utf-8"), row["password_hash"].encode()):
            return None
        return {"id": row["id"], "email": row["email"]}

    def user_count(self) -> int:
        with self._conn() as con:
            return int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def session_secret(config: dict[str, Any]) -> str:
    """SESSION_SECRET from env, else a generated secret persisted next to the DB.

    Persisting keeps sessions valid across restarts without requiring setup.
    """
    env = os.getenv("SESSION_SECRET")
    if env:
        return env
    secret_file = Path(config["data"]["db_path"]).parent / ".session_secret"
    if secret_file.exists():
        return secret_file.read_text().strip()
    secret = secrets.token_hex(32)
    secret_file.write_text(secret)
    try:
        secret_file.chmod(0o600)
    except OSError:
        pass
    log.info("generated session secret at {}", secret_file)
    return secret
