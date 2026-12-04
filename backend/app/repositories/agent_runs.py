"""The record of agent runs the orchestrator keeps."""
from __future__ import annotations

import json
from typing import Any

from ..database import execute, query_all, query_one
from ._common import random_id


def record(run: dict[str, Any]) -> str:
    run_id = random_id("run_")
    execute(
        "INSERT INTO agent_runs (id, agent, userId, demandId, triggeredBy, status, startedAt, finishedAt, "
        "aiCalls, aiAnswered, usedFallback, overrideReason, input, output, message, verdict, checks, "
        "traceId, traceObservationId) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id, run["agent"], run.get("userId"), run.get("demandId"), run.get("triggeredBy"),
            run["status"], run["startedAt"], run["finishedAt"], run.get("aiCalls", 0),
            run.get("aiAnswered", 0), int(bool(run.get("usedFallback"))), run.get("overrideReason"),
            json.dumps(run.get("input") or {}), json.dumps(run.get("output") or {}), run.get("message"),
            run.get("verdict"), json.dumps(run.get("checks") or []),
            run.get("traceId"), run.get("traceObservationId"),
        ),
    )
    return run_id


def _map(row: Any) -> dict[str, Any]:
    run = dict(row)
    run["usedFallback"] = bool(run["usedFallback"])
    run["input"], run["output"] = json.loads(run["input"] or "{}"), json.loads(run["output"] or "{}")
    run["checks"] = json.loads(run.get("checks") or "[]")
    return run


_SELECT = (
    "SELECT r.*, u.name AS triggeredByName, v.name AS reviewedByName FROM agent_runs r "
    "LEFT JOIN users u ON u.id = r.triggeredBy LEFT JOIN users v ON v.id = r.reviewedBy"
)


def get(run_id: str) -> dict[str, Any] | None:
    rows = query_all(f"{_SELECT} WHERE r.id = ?", (run_id,))
    return _map(rows[0]) if rows else None


def mark_reviewed(run_id: str, by: str, at: str, note: str) -> None:
    """A person checked an output marked needs review. Once: a check is not taken back."""
    execute("UPDATE agent_runs SET reviewedBy = ?, reviewedAt = ?, reviewNote = ? "
            "WHERE id = ? AND verdict = 'needs_review' AND reviewedAt IS NULL", (by, at, note, run_id))


def for_case(user_id: str, demand_id: str) -> list[dict[str, Any]]:
    rows = query_all(f"{_SELECT} WHERE r.userId = ? AND r.demandId = ? ORDER BY r.startedAt DESC, r.rowid DESC",
                     (user_id, demand_id))
    return [_map(r) for r in rows]


def first_success(user_id: str, demand_id: str, agent: str) -> str | None:
    """When `agent` first succeeded on the case, if it has."""
    row = query_one("SELECT MIN(startedAt) AS at FROM agent_runs WHERE userId = ? AND demandId = ? "
                    "AND agent = ? AND status = 'succeeded'", (user_id, demand_id, agent))
    return row["at"] if row else None


def recent(since: str, limit: int = 500) -> list[dict[str, Any]]:
    rows = query_all(f"{_SELECT} WHERE r.startedAt >= ? ORDER BY r.startedAt DESC, r.rowid DESC LIMIT ?",
                     (since, limit))
    return [_map(r) for r in rows]


def counts_by_case() -> dict[tuple[str, str], dict[str, Any]]:
    """Per (person, project): how many runs, how many ended badly, and the last one."""
    rows = query_all(
        "SELECT userId, demandId, COUNT(*) AS runs, "
        "SUM(CASE WHEN status != 'succeeded' THEN 1 ELSE 0 END) AS problems, "
        "SUM(CASE WHEN verdict = 'needs_review' AND reviewedAt IS NULL THEN 1 ELSE 0 END) AS toReview, "
        "MAX(startedAt) AS lastRunAt, "
        "MAX(CASE WHEN agent = 'track_builder' AND triggeredBy IS NULL AND status = 'succeeded' THEN startedAt END) AS autoDraftAt, "
        "MAX(CASE WHEN agent = 'post_training_check' AND triggeredBy IS NULL AND status = 'succeeded' THEN finishedAt END) AS autoCheckAt "
        "FROM agent_runs WHERE demandId IS NOT NULL GROUP BY userId, demandId"
    )
    return {(r["userId"], r["demandId"]): dict(r) for r in rows}
