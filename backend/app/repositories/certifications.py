"""Certifications people hold, and their verification."""
from __future__ import annotations

import sqlite3
from typing import Any

from ..database import execute, query_all, query_one, transaction
from ._common import compact, now_iso, random_id

PENDING, VERIFIED, REJECTED = "pending", "verified", "rejected"


def _map(r: sqlite3.Row) -> dict[str, Any]:
    return compact({
        "id": r["id"],
        "userId": r["userId"],
        "name": r["name"],
        "issuer": r["issuer"],
        "skillId": r["skillId"] or None,
        "credentialId": r["credentialId"] or None,
        "credentialUrl": r["credentialUrl"] or None,
        "issuedOn": r["issuedOn"],
        "expiresOn": r["expiresOn"] or None,
        "status": r["status"],
        "submittedAt": r["submittedAt"],
        "reviewedBy": r["reviewedBy"] or None,
        "reviewComment": r["reviewComment"] or None,
        "reviewedAt": r["reviewedAt"] or None,
    })


def get_all() -> list[dict[str, Any]]:
    return [_map(r) for r in query_all("SELECT * FROM certifications ORDER BY rowid")]


def get_for_user(user_id: str) -> list[dict[str, Any]]:
    return [_map(r) for r in query_all(
        "SELECT * FROM certifications WHERE userId = ? ORDER BY rowid", (user_id,)
    )]


def get(certification_id: str) -> dict[str, Any] | None:
    row = query_one("SELECT * FROM certifications WHERE id = ?", (certification_id,))
    return _map(row) if row else None


def exists(user_id: str, name: str, issued_on: str) -> bool:
    """Is this certification, issued that day, already recorded for the person (and not
    turned down)?"""
    return query_one(
        "SELECT 1 FROM certifications WHERE userId = ? AND lower(name) = lower(?) AND issuedOn = ? "
        "AND status != ?",
        (user_id, name, issued_on, REJECTED),
    ) is not None


def insert(
    user_id: str, name: str, issuer: str, skill_id: str | None, credential_id: str | None,
    credential_url: str | None, issued_on: str, expires_on: str | None,
) -> str:
    certification_id = random_id("cert_")
    execute(
        """
        INSERT INTO certifications
            (id, userId, name, issuer, skillId, credentialId, credentialUrl, issuedOn, expiresOn,
             status, submittedAt)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (certification_id, user_id, name, issuer, skill_id, credential_id, credential_url,
         issued_on, expires_on, PENDING, now_iso()),
    )
    return certification_id


def set_review(certification_id: str, reviewer_id: str, status: str, comment: str) -> bool:
    """Record the verdict on a pending certification. False if it was not pending: the
    condition is part of the update, so two reviews at once cannot both succeed."""
    with transaction() as conn:
        cursor = conn.execute(
            """
            UPDATE certifications
               SET status = ?, reviewedBy = ?, reviewComment = ?, reviewedAt = ?
             WHERE id = ? AND status = ?
            """,
            (status, reviewer_id, comment, now_iso(), certification_id, PENDING),
        )
        return cursor.rowcount == 1
