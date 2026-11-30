"""Demand-to-Deployment routes: demands, matching, handoff and the client resume."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ..deps import LD, LEADERSHIP, json_body, require_auth, require_manager_or_above, require_role
from ..repositories import demands, users
from ..services import analytics, orchestrator, talent
from .jobs import respond

router = APIRouter(prefix="/api", tags=["demand"])


@router.get("/analytics/eri")
def enterprise_readiness_index(_: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    # Board-level metrics for the Leadership dashboard; no reason to serve them to a
    # signed-out visitor, which this route previously did.
    return analytics.enterprise_readiness_index()


@router.get("/analytics/leadership")
def leadership_overview(_: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    return analytics.leadership_overview()


@router.get("/analytics/ld")
def ld_overview(_: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    return analytics.ld_overview()


@router.post("/analytics/campaign")
def launch_campaign(
    body: dict[str, Any] = Depends(json_body),
    session_user: dict = Depends(require_role(LD, LEADERSHIP)),
) -> dict[str, Any]:
    # Reminds employees across the whole organisation, so it is limited to the roles
    # that own organisation-wide learning: L&D and leadership, not line managers.
    if not body.get("skillId"):
        raise HTTPException(status_code=400, detail="skillId is required.")
    return analytics.launch_campaign(body["skillId"], session_user)


@router.get("/project-demand/list")
def list_demands(_: dict = Depends(require_auth)) -> dict[str, Any]:
    return {"success": True, "demands": demands.get_project_demands()}


@router.post("/project-demand/create", status_code=201)
def create_demand(
    body: dict[str, Any] = Depends(json_body), _: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    return {"success": True, "demand": talent.create_demand(body)}


@router.post("/project-demand/match")
def match_candidates(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    # Talent sourcing spans the whole organisation, so a manager sees every
    # candidate - but each match profile carries an employee's skills, experience and
    # readiness, so employees (who previously could) cannot run it.
    return orchestrator.match(session_user, body)


@router.post("/project-demand/parse-jd")
def parse_jd(
    request: Request, body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> Any:
    text = (body.get("jobDescriptionText") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Job description text is required.")
    return respond(request, "read_jd", session_user,
                   lambda: {"success": True, "parsed": orchestrator.read_job_description(session_user, text)})


@router.post("/project-demand/handoff-skillgap")
def handoff_skillgap(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    if not body.get("employeeId"):
        raise HTTPException(status_code=400, detail="employeeId is required.")
    return orchestrator.hand_off(session_user, body)


@router.post("/project-demand/handoff-skillgap-many")
def handoff_skillgap_many(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    """Hand several candidates off to one project in one go, with the results put together."""
    demand_id, ids = body.get("demandId"), body.get("employeeIds")
    limit = orchestrator.HANDOFF_AT_ONCE
    if not isinstance(demand_id, str) or not demand_id or not isinstance(ids, list) or not 1 <= len(ids) <= limit \
            or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail=f"demandId and 1 to {limit} different employeeIds are required.")
    return orchestrator.hand_off_many(session_user, demand_id, ids)


@router.get("/project-demand/{demandId}/resume-eligibility/{employeeId}")
def resume_eligibility(
    demandId: str, employeeId: str, _: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    if not users.get_user_by_id(employeeId):
        raise HTTPException(status_code=404, detail="Employee not found")
    return talent.resume_eligibility(employeeId, demandId)


@router.post("/project-demand/generate-client-resume")
def generate_client_resume(
    request: Request, body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> Any:
    if not body.get("employeeId"):
        raise HTTPException(status_code=400, detail="employeeId is required.")
    employee = users.get_user_by_id(body["employeeId"])
    if not employee:
        raise HTTPException(status_code=404, detail="Employee profile not found.")

    demand_id = body.get("demandId")
    if not demand_id:
        raise HTTPException(
            status_code=400,
            detail=(
                "A demandId is required - the Client Resume Generator only runs for "
                "project-hiring engagements tied to a specific demand, not general "
                "upskilling."
            ),
        )

    # Zero-hallucination guardrail: the orchestrator gates generation on persisted
    # proof, never on anything the caller asserts. A refusal is a 403 with the reasons,
    # not a 200 with success:false, so the client treats it as a hard block.
    return respond(request, "client_resume", session_user,
                   lambda: {"success": True, "eligible": True, **orchestrator.client_resume(session_user, employee, demand_id)},
                   user_id=employee["id"])
