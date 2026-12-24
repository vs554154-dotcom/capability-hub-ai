"""Server processes, and the background work each took on (services/instances.py)."""
from __future__ import annotations

from ..database import read_apart, transaction, write_apart

# Work under way: an AI action queued or running, one stopped whose work still holds a
# worker, an orchestrator step running.
_UNDER_WAY = (
    "SELECT EXISTS (SELECT 1 FROM agent_jobs WHERE status IN ('queued', 'running') "
    "OR (status = 'cancelled' AND stage = 'stopping')) "
    "OR EXISTS (SELECT 1 FROM case_steps WHERE status = 'running') AS busy"
)


def beat(instance_id: str, at: str) -> bool:
    """This process is alive at `at`: its row is written, or brought up to date. On its
    own connection, and skipped when the database is busy: the next beat writes it."""
    return write_apart(
        "INSERT INTO server_instances (id, startedAt, beatAt) VALUES (?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET beatAt = excluded.beatAt",
        (instance_id, at, at),
    ) == 1


def anything_under_way() -> bool:
    rows = read_apart(_UNDER_WAY)
    return bool(rows and rows[0]["busy"])


def settle_gone(me: str, gone_before: str, unstamped_before: str, job_result: str, step_message: str,
                at: str) -> tuple[int, int]:
    """Settle the work of processes not heard from since `gone_before`: each AI action is
    over (failed, with `job_result`), each orchestrator step failed (taken again later).
    Work this process (`me`) took on is never touched, and work younger than
    `gone_before` neither: its process may not have said it is alive yet. A step from
    before processes were stamped is settled once it has run since `unstamped_before`.
    Returns (actions, steps) settled."""
    gone = ("instanceId IS NOT NULL AND instanceId != ? "
            "AND instanceId NOT IN (SELECT id FROM server_instances WHERE beatAt >= ?)")
    with transaction() as conn:
        actions = conn.execute(
            "UPDATE agent_jobs SET status = 'failed', stage = NULL, errorStatus = 503, result = ?, finishedAt = ? "
            f"WHERE status IN ('queued', 'running') AND COALESCE(startedAt, createdAt) < ? AND {gone}",
            (job_result, at, gone_before, me, gone_before),
        ).rowcount
        # A stopped action whose work was still on that process's worker: it is over too.
        conn.execute(
            "UPDATE agent_jobs SET stage = NULL WHERE status = 'cancelled' AND stage = 'stopping' "
            f"AND COALESCE(startedAt, createdAt) < ? AND {gone}",
            (gone_before, me, gone_before),
        )
        steps = conn.execute(
            "UPDATE case_steps SET status = 'failed', finishedAt = ?, message = ? WHERE status = 'running' "
            f"AND ((startedAt < ? AND {gone}) OR (instanceId IS NULL AND startedAt < ?))",
            (at, step_message, gone_before, me, gone_before, unstamped_before),
        ).rowcount
        conn.execute("DELETE FROM server_instances WHERE beatAt < ? AND id != ?", (unstamped_before, me))
    return actions, steps


def leave(me: str, job_result: str, step_message: str, at: str) -> tuple[int, int]:
    """A clean stop: this process's own unfinished work is settled now, and its row goes."""
    with transaction() as conn:
        actions = conn.execute(
            "UPDATE agent_jobs SET status = 'failed', stage = NULL, errorStatus = 503, result = ?, finishedAt = ? "
            "WHERE status IN ('queued', 'running') AND instanceId = ?",
            (job_result, at, me),
        ).rowcount
        conn.execute("UPDATE agent_jobs SET stage = NULL WHERE status = 'cancelled' AND stage = 'stopping' "
                     "AND instanceId = ?", (me,))
        steps = conn.execute(
            "UPDATE case_steps SET status = 'failed', finishedAt = ?, message = ? WHERE status = 'running' "
            "AND instanceId = ?",
            (at, step_message, me),
        ).rowcount
        conn.execute("DELETE FROM server_instances WHERE id = ?", (me,))
    return actions, steps
