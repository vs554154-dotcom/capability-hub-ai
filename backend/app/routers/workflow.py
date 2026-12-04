"""The Workflow page: every case, its stage and what it waits for, and what each agent
has done; and where a person marks an output the verifier flagged as checked, which
releases the case's next step. The orchestrator itself is driven by the action routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..deps import ensure_may_access, json_body, require_manager_or_above, visible_user_ids, NOT_OWN_DATA
from ..services import orchestrator

router = APIRouter(prefix="/api/workflow", tags=["workflow"])


@router.get("/cases")
def cases(session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """A manager sees their team's cases; L&D and Leadership see everyone's."""
    return orchestrator.cases(visible_user_ids(session_user))


@router.get("/flow")
def case_flow(_: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """The case graph the orchestrator runs (LangGraph): its stages and the paths between them."""
    return orchestrator.flow_map()


@router.get("/cases/{userId}/{demandId}")
def case(userId: str, demandId: str, session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    ensure_may_access(session_user, userId, NOT_OWN_DATA)
    return orchestrator.case_detail(userId, demandId)


@router.post("/cases/{userId}/{demandId}/decision")
def decision(userId: str, demandId: str, body: dict[str, Any] = Depends(json_body),
             session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """Record the client's decision on a case: started on the project (with the day), or not
    selected (with what the client said). Only someone who may act on the person."""
    ensure_may_access(session_user, userId)
    return orchestrator.record_decision(session_user, userId, demandId, body)


@router.post("/runs/{run_id}/review")
def review(run_id: str, body: dict[str, Any] = Depends(json_body),
           session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """Mark an output the verifier flagged as checked, saying what was checked. Only someone
    who may act on the person it is about, and never on one's own case."""
    found = orchestrator.review_target(run_id)
    if found.get("userId"):
        ensure_may_access(session_user, found["userId"], NOT_OWN_DATA)
    return {"run": orchestrator.mark_reviewed(session_user, run_id, body.get("note"))}


@router.get("/agents")
def agents(session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """Each agent's runs in the last 30 days, and the runs that did not succeed, in the
    viewer's scope: about their team or started by them, for a manager."""
    return orchestrator.agents_overview(visible_user_ids(session_user))
