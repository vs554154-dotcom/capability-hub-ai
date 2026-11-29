"""One-time sign-in codes. Only a digest of each code is stored."""
from __future__ import annotations

from typing import Any

from ..database import execute, query_one, transaction
from ._common import random_id


def create(user_id: str, digest: str, created_by: str | None, created_at: str, expires_at: str) -> None:
    """Record a new code for `user_id`. Codes created for them earlier and not used
    stop working, so only the newest one handed over can open the account."""
    execute("DELETE FROM sign_in_codes WHERE userId = ? AND usedAt IS NULL", (user_id,))
    execute(
        "INSERT INTO sign_in_codes (id, userId, codeDigest, createdBy, createdAt, expiresAt) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (random_id("code_"), user_id, digest, created_by, created_at, expires_at),
    )


def find_usable(user_id: str, digest: str, now: str) -> dict[str, Any] | None:
    """The code with this digest, if it belongs to `user_id`, is unused and has not run out."""
    row = query_one(
        "SELECT id FROM sign_in_codes WHERE userId = ? AND codeDigest = ? AND usedAt IS NULL AND expiresAt > ?",
        (user_id, digest, now),
    )
    return dict(row) if row else None


def mark_used(code_id: str, now: str) -> bool:
    """Use the code once. False when another request used it first: the update only
    applies to an unused code, and SQLite lets one writer at a time make it."""
    with transaction() as conn:
        cursor = conn.execute(
            "UPDATE sign_in_codes SET usedAt = ? WHERE id = ? AND usedAt IS NULL", (now, code_id)
        )
        return cursor.rowcount == 1


def waiting_for(user_id: str, now: str) -> dict[str, Any] | None:
    """The unused code that can still open this account, with who created it."""
    row = query_one(
        "SELECT c.createdAt, c.expiresAt, u.name AS createdByName FROM sign_in_codes c "
        "LEFT JOIN users u ON u.id = c.createdBy "
        "WHERE c.userId = ? AND c.usedAt IS NULL AND c.expiresAt > ? ORDER BY c.createdAt DESC",
        (user_id, now),
    )
    return dict(row) if row else None


def last_sign_in(user_id: str) -> str | None:
    row = query_one("SELECT MAX(createdAt) AS at FROM sessions WHERE userId = ?", (user_id,))
    return row["at"] if row and row["at"] else None
