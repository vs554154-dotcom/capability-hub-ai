"""AI copilot routes: the copilot chat (/api/ai/orchestrator), the GROW coach and the SkillGap agent.
Each action is started through services/orchestrator.py, which records the run.

Each answers with generated text when Gemini is reachable and a deterministic
fallback when it is not, so these endpoints always return 200 on valid input.

Every prompt is grounded in a person's skills and evidence, so whose data goes into
it is an authorization decision: the same rule as reading that person's record.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..deps import (
    ORG_VIEW_ROLES,
    ensure_may_access,
    json_body,
    require_auth,
    require_manager_or_above,
)
from ..repositories import assessments
from ..services import orchestrator, skillgap

router = APIRouter(prefix="/api", tags=["agents"])


def _employee_id(body: dict[str, Any]) -> str:
    employee_id = body.get("employeeId")
    if not employee_id:
        raise HTTPException(status_code=400, detail="employeeId is required.")
    return employee_id


@router.post("/ai/orchestrator")
def ask_copilot(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_auth)
) -> dict[str, Any]:
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise HTTPException(status_code=400, detail="A prompt is required for AI interactions.")
    # The subject whose skills and evidence ground the answer. Defaults to the caller;
    # naming someone else needs the same right as reading their record.
    subject_id = body.get("userId") or session_user["id"]
    ensure_may_access(session_user, subject_id)
    org_view = session_user["role"] in ORG_VIEW_ROLES
    # A manager asking the coach about themselves is asking about their reports.
    return {"response": orchestrator.ask_copilot(
        session_user, subject_id, prompt, body.get("agent"), org_view, body.get("skillId")
    )}


@router.post("/manager/insight")
def manager_insight(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    employee_id = _employee_id(body)
    ensure_may_access(session_user, employee_id)
    return {"insight": orchestrator.manager_insight(session_user, employee_id)}


@router.post("/manager/post-assessment")
def post_assessment(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    employee_id = _employee_id(body)
    ensure_may_access(session_user, employee_id)
    # The orchestrator holds the rule: only after the project's track is finished,
    # unless a reason is given (body.overrideReason).
    result = orchestrator.post_training_check(
        session_user, employee_id, body.get("demandId"), body.get("overrideReason")
    )
    return {"success": True, **result}


@router.get("/manager/post-assessment/pending/{employeeId}")
def pending_post_assessment(employeeId: str, session_user: dict = Depends(require_manager_or_above)) -> dict[str, Any]:
    """The post-training check waiting for sign-off on the person's project, if any -
    the orchestrator may have drafted it already."""
    ensure_may_access(session_user, employeeId)
    return orchestrator.pending_check(employeeId)


@router.post("/manager/post-assessment/{id}/signoff")
def signoff_post_assessment(
    id: str,
    body: dict[str, Any] = Depends(json_body),
    session_user: dict = Depends(require_manager_or_above),
) -> dict[str, Any]:
    decision = body.get("decision")
    if decision not in ("cleared", "not_ready"):
        raise HTTPException(status_code=400, detail="decision must be 'cleared' or 'not_ready'.")
    # Sign-off is what unlocks the client resume, so only someone who may act on the
    # assessed employee can give it.
    existing = assessments.get_post_assessment(id)
    if not existing:
        raise HTTPException(status_code=404, detail="Assessment not found")
    ensure_may_access(session_user, existing["employeeId"])
    return {"success": True, "assessment": orchestrator.sign_off(session_user, id, decision)}


@router.post("/agent/generate-jd-assessment")
def generate_jd_assessment(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_auth)
) -> dict[str, Any]:
    # Always for the signed-in person: the result is their record.
    return {"success": True, "assessment": orchestrator.start_assessment(session_user, body)}


@router.post("/agent/assessment-answer")
def answer_question(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_auth)
) -> dict[str, Any]:
    return {"success": True, **skillgap.answer_mcq(
        session_user, body.get("assessmentId"), body.get("questionId"), body.get("optionIndex")
    )}


@router.post("/agent/evaluate-interview-answer")
def evaluate_interview_answer(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_auth)
) -> dict[str, Any]:
    """Evaluate one answer. With an assessmentId it answers a stored question and
    counts towards that assessment; without one it is practice and nothing is kept."""
    answer = body.get("candidateAnswer")
    if not isinstance(answer, str) or not answer.strip():
        raise HTTPException(status_code=400, detail="candidateAnswer is required.")
    return {"success": True, "evaluation": orchestrator.grade_answer(session_user, body, answer)}


@router.post("/agent/complete-skillgap-assessment")
def complete_skillgap_assessment(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_auth)
) -> dict[str, Any]:
    """Score and store the result. Every score comes from the stored answers; a score
    in the request is ignored."""
    return {"success": True, "assessment": orchestrator.finish_assessment(
        session_user, body.get("assessmentId"), body.get("willAnswers")
    )}
