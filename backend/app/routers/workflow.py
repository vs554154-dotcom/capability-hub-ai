"""The Workflow page: every case, its stage and what it waits for, and what each agent
has done. Read-only; the orchestrator itself is driven by the action routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..deps import ensure_may_access, require_manager_or_above, visible_user_ids, NOT_OWN_DATA
from ..services import orchestrator

router = APIRouter(prefix="/api/workflow", tags=["workflow"])


@router.get("/cases")
def cases(session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """A manager sees their team's cases; L&D and Leadership see everyone's."""
    return orchestrator.cases(visible_user_ids(session_user))


@router.get("/cases/{userId}/{demandId}")
def case(userId: str, demandId: str, session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    ensure_may_access(session_user, userId, NOT_OWN_DATA)
    return orchestrator.case_detail(userId, demandId)


@router.get("/agents")
def agents(session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """Each agent's runs in the last 30 days, and the runs that did not succeed, in the
    viewer's scope: about their team or started by them, for a manager."""
    return orchestrator.agents_overview(visible_user_ids(session_user))
