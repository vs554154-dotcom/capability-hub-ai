"""The client's decision on a case: started on the project, or not selected."""
from __future__ import annotations

import sqlite3
from typing import Any

from ..database import query_all, query_one, transaction
from ._common import compact, now_iso, random_id

STARTED, NOT_SELECTED = "started", "not_selected"


def _map(r: sqlite3.Row) -> dict[str, Any]:
    return compact({
        "id": r["id"],
        "userId": r["userId"],
        "demandId": r["demandId"],
        "outcome": r["outcome"],
        "startedOn": r["startedOn"] or None,
        "note": r["note"] or None,
        "recordedBy": r["recordedBy"] or None,
        "recordedAt": r["recordedAt"],
    })


def get(user_id: str, demand_id: str) -> dict[str, Any] | None:
    row = query_one("SELECT * FROM client_decisions WHERE userId = ? AND demandId = ?", (user_id, demand_id))
    return _map(row) if row else None


def get_all() -> list[dict[str, Any]]:
    return [_map(r) for r in query_all("SELECT * FROM client_decisions ORDER BY rowid")]


def insert(user_id: str, demand_id: str, outcome: str, started_on: str | None, note: str | None,
           recorded_by: str) -> bool:
    """Record the decision. False if the case already has one: the key is part of the
    insert, so two at once cannot both be kept."""
    with transaction() as conn:
        return conn.execute(
            """
            INSERT OR IGNORE INTO client_decisions
                (id, userId, demandId, outcome, startedOn, note, recordedBy, recordedAt)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (random_id("dec_"), user_id, demand_id, outcome, started_on, note, recorded_by, now_iso()),
        ).rowcount == 1
