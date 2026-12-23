"""The client interview on a case: held on a day, passed or not, and what the client said."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..database import query_all, query_one, transaction
from ._common import compact, now_iso, random_id

PASSED, NOT_PASSED = "passed", "not_passed"


def _map(r: sqlite3.Row) -> dict[str, Any]:
    return compact({
        "id": r["id"],
        "userId": r["userId"],
        "demandId": r["demandId"],
        "heldOn": r["heldOn"],
        "outcome": r["outcome"],
        "feedback": r["feedback"] or None,
        "weakSkills": json.loads(r["weakSkills"] or "[]"),
        "readRunId": r["readRunId"] or None,
        "recordedBy": r["recordedBy"] or None,
        "recordedAt": r["recordedAt"],
    })


def get(user_id: str, demand_id: str) -> dict[str, Any] | None:
    row = query_one("SELECT * FROM client_interviews WHERE userId = ? AND demandId = ?", (user_id, demand_id))
    return _map(row) if row else None


def get_all() -> list[dict[str, Any]]:
    return [_map(r) for r in query_all("SELECT * FROM client_interviews ORDER BY rowid")]


def for_user(user_id: str) -> list[dict[str, Any]]:
    """One person's interviews, the latest recorded first."""
    return [_map(r) for r in query_all(
        "SELECT * FROM client_interviews WHERE userId = ? ORDER BY recordedAt DESC, rowid DESC", (user_id,))]


def insert(user_id: str, demand_id: str, held_on: str, outcome: str, feedback: str | None,
           weak_skills: list[str], read_run_id: str | None, recorded_by: str) -> bool:
    """Record the interview. False if the case already has one: the key is part of the
    insert, so two at once cannot both be kept."""
    with transaction() as conn:
        return conn.execute(
            """
            INSERT OR IGNORE INTO client_interviews
                (id, userId, demandId, heldOn, outcome, feedback, weakSkills, readRunId, recordedBy, recordedAt)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (random_id("int_"), user_id, demand_id, held_on, outcome, feedback, json.dumps(weak_skills),
             read_run_id, recorded_by, now_iso()),
        ).rowcount == 1
