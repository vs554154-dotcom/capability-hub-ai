"""The steps the orchestrator takes by itself, claimed once each."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..database import query_all, transaction
from ._common import iso

RETRY_AFTER_MINUTES = 10
MAX_ATTEMPTS = 3


def claim(step_id: str, user_id: str, demand_id: str, step: str, instance_id: str) -> bool:
    """Take a step for this worker, on the server process `instance_id`. False when it
    was taken already: done, under way, or failed too often. A step that failed (a
    restart cut it off, say) is taken again after a while."""
    now = datetime.now(timezone.utc)
    with transaction() as conn:
        added = conn.execute(
            "INSERT OR IGNORE INTO case_steps (id, userId, demandId, step, status, startedAt, instanceId) "
            "VALUES (?, ?, ?, ?, 'running', ?, ?)",
            (step_id, user_id, demand_id, step, iso(now), instance_id),
        ).rowcount
        if added:
            return True
        retried = conn.execute(
            "UPDATE case_steps SET status = 'running', attempts = attempts + 1, startedAt = ?, finishedAt = NULL, "
            "instanceId = ? WHERE id = ? AND status = 'failed' AND attempts < ? AND startedAt < ?",
            (iso(now), instance_id, step_id, MAX_ATTEMPTS, iso(now - timedelta(minutes=RETRY_AFTER_MINUTES))),
        ).rowcount
        return retried == 1


def finish(step_id: str, status: str, message: str | None = None) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE case_steps SET status = ?, finishedAt = ?, message = ? WHERE id = ?",
            (status, iso(datetime.now(timezone.utc)), message, step_id),
        )


def for_case(user_id: str, demand_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in query_all(
        "SELECT * FROM case_steps WHERE userId = ? AND demandId = ? ORDER BY startedAt", (user_id, demand_id))]


def unfinished() -> list[dict[str, Any]]:
    """Steps under way, or that failed and may be tried again."""
    return [dict(r) for r in query_all(
        "SELECT s.*, u.name AS name FROM case_steps s LEFT JOIN users u ON u.id = s.userId "
        "WHERE s.status != 'done' ORDER BY s.startedAt DESC")]
