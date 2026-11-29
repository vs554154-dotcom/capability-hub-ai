"""AI actions people started, done in the background (services/jobs.py)."""
from __future__ import annotations

from typing import Any

from ..database import execute, query_all, query_one, write_apart

_SELECT = (
    "SELECT j.*, o.name AS ownerName, u.name AS userName FROM agent_jobs j "
    "LEFT JOIN users o ON o.id = j.ownerId LEFT JOIN users u ON u.id = j.userId"
)


def create(job_id: str, action: str, owner_id: str, user_id: str | None, stage: str, at: str) -> None:
    execute(
        "INSERT INTO agent_jobs (id, action, ownerId, userId, status, stage, createdAt) "
        "VALUES (?, ?, ?, ?, 'queued', ?, ?)",
        (job_id, action, owner_id, user_id, stage, at),
    )


def started(job_id: str, stage: str, at: str) -> None:
    write_apart("UPDATE agent_jobs SET status = 'running', stage = ?, startedAt = ? WHERE id = ?",
                (stage, at, job_id))


def stage(job_id: str, text: str) -> None:
    """What the job is doing now. On its own connection: the work may hold a transaction."""
    write_apart("UPDATE agent_jobs SET stage = ? WHERE id = ? AND status = 'running'", (text, job_id))


def finish(job_id: str, status: str, result: str, error_status: int | None, at: str) -> None:
    execute(
        "UPDATE agent_jobs SET status = ?, stage = NULL, result = ?, errorStatus = ?, finishedAt = ? WHERE id = ?",
        (status, result, error_status, at, job_id),
    )


def get(job_id: str) -> dict[str, Any] | None:
    row = query_one(f"{_SELECT} WHERE j.id = ?", (job_id,))
    return dict(row) if row else None


def unfinished_count(owner_id: str, since: str) -> int:
    row = query_one(
        "SELECT COUNT(*) AS n FROM agent_jobs WHERE ownerId = ? AND status IN ('queued', 'running') AND createdAt >= ?",
        (owner_id, since),
    )
    return int(row["n"]) if row else 0


def for_owner(owner_id: str, since: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = query_all(f"{_SELECT} WHERE j.ownerId = ? AND j.createdAt >= ? ORDER BY j.createdAt DESC LIMIT ?",
                     (owner_id, since, limit))
    return [dict(r) for r in rows]


def under_way(since: str) -> list[dict[str, Any]]:
    rows = query_all(f"{_SELECT} WHERE j.status IN ('queued', 'running') AND j.createdAt >= ? ORDER BY j.createdAt",
                     (since,))
    return [dict(r) for r in rows]


def purge(before: str) -> None:
    execute("DELETE FROM agent_jobs WHERE createdAt < ?", (before,))
