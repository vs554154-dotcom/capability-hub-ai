"""AI actions people started, done in the background (services/jobs.py)."""
from __future__ import annotations

from typing import Any

from ..database import execute, query_all, query_one, read_apart, transaction, write_apart

# A stopped job whose work is still on a worker (its model request is being waited out):
# it holds a worker, so it counts towards the person's limit until it ends.
STOPPING = "stopping"

_SELECT = (
    "SELECT j.*, o.name AS ownerName, u.name AS userName FROM agent_jobs j "
    "LEFT JOIN users o ON o.id = j.ownerId LEFT JOIN users u ON u.id = j.userId"
)


def create(job_id: str, action: str, owner_id: str, user_id: str | None, stage: str, at: str,
           instance_id: str) -> None:
    """A job queued on the server process `instance_id` (services/instances.py)."""
    execute(
        "INSERT INTO agent_jobs (id, action, ownerId, userId, status, stage, createdAt, instanceId) "
        "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)",
        (job_id, action, owner_id, user_id, stage, at, instance_id),
    )


def started(job_id: str, stage: str, at: str) -> bool:
    """Take a queued job; False when it was stopped first."""
    return write_apart("UPDATE agent_jobs SET status = 'running', stage = ?, startedAt = ? "
                       "WHERE id = ? AND status = 'queued'", (stage, at, job_id)) == 1


def cancel(job_id: str, result: str, at: str) -> bool:
    """Stop a job not yet done. A queued one is over at once; a running one is marked as
    stopping until its work ends. False when it had already finished."""
    with transaction() as conn:
        return conn.execute(
            "UPDATE agent_jobs SET status = 'cancelled', errorStatus = 499, result = ?, finishedAt = ?, "
            f"stage = CASE WHEN status = 'running' THEN '{STOPPING}' ELSE NULL END "
            "WHERE id = ? AND status IN ('queued', 'running')",
            (result, at, job_id),
        ).rowcount == 1


def cancelled(job_id: str) -> bool:
    """Has the person stopped it? Read apart: the work may hold a transaction."""
    rows = read_apart("SELECT status FROM agent_jobs WHERE id = ?", (job_id,))
    return bool(rows) and rows[0]["status"] == "cancelled"


def work_ended(job_id: str) -> None:
    """The work of a stopped job has ended: it no longer holds a worker."""
    write_apart("UPDATE agent_jobs SET stage = NULL WHERE id = ? AND status = 'cancelled'", (job_id,))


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
        "SELECT COUNT(*) AS n FROM agent_jobs WHERE ownerId = ? AND createdAt >= ? "
        f"AND (status IN ('queued', 'running') OR (status = 'cancelled' AND stage = '{STOPPING}'))",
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
