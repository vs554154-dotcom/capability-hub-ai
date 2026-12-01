"""Capability score, evidence, learning-plan and reminder routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..deps import (
    EMPLOYEE,
    NOT_OWN_DATA,
    ensure_may_access,
    json_body,
    require_auth,
    require_learning_step_owner,
    require_manager_or_above,
    require_self_manager_or_elevated,
    require_self_or_elevated_body,
    visible_user_ids,
)
from ..repositories import evidence, learning as learning_plans, reminders, users
from ..services import analytics, capability, certifications, journey, learning, orchestrator, talent

router = APIRouter(prefix="/api", tags=["capability"])


# --------------------------------------------------------------------------- #
# Capability Readiness Score and target role
# --------------------------------------------------------------------------- #

@router.get("/users/{id}/capability")
def get_capability(id: str, _: dict = Depends(require_self_manager_or_elevated("id"))) -> dict[str, Any]:
    return capability.capability_report(id)


@router.post("/users/{id}/target-role")
def set_target_role(
    id: str,
    body: dict[str, Any] = Depends(json_body),
    _: dict = Depends(require_self_manager_or_elevated("id")),
) -> dict[str, Any]:
    updated = capability.change_target_role(id, body.get("roleId"))
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")
    return {"success": True, "user": updated}


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #

@router.get("/evidence")
def list_evidence(userId: str | None = None, session_user: dict = Depends(require_auth)) -> list[dict[str, Any]]:
    """Evidence the caller may see. Employees always get their own, whatever userId
    is passed. A manager gets their own and their direct reports' - which is what
    fills their validation queue; it used to be every employee's in the company."""
    if session_user["role"] == EMPLOYEE:
        userId = session_user["id"]
    if userId:
        ensure_may_access(session_user, userId, NOT_OWN_DATA)
        return evidence.get_for_user(userId)
    visible = visible_user_ids(session_user)
    rows = evidence.get_evidences()
    return rows if visible is None else [e for e in rows if e["userId"] in visible]


@router.post("/evidence", status_code=201)
def submit_evidence(
    body: dict[str, Any] = Depends(json_body), _: dict = Depends(require_self_or_elevated_body)
) -> dict[str, Any]:
    if not all(body.get(f) for f in ("userId", "skillId", "title", "description", "evidenceText")):
        raise HTTPException(status_code=400, detail="All required evidence fields must be provided")
    created = capability.submit_evidence(
        body["userId"], body["skillId"], body["title"], body["description"],
        body["evidenceText"], body.get("documentUrl"),
    )
    return {"success": True, "evidence": created}


REVIEW_VERDICTS = ("approved", "revision_requested")


@router.post("/validation")
def review_evidence(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    """A manager's verdict on a submission. The reviewer is the signed-in user - a
    reviewerId in the body is ignored, so a review cannot be recorded under someone
    else's name - and a manager may only review their own reports' evidence, since
    approval promotes the employee's skill level."""
    if not all(body.get(f) for f in ("evidenceId", "status", "comment")):
        raise HTTPException(status_code=400, detail="Validation parameters missing")
    if body["status"] not in REVIEW_VERDICTS:
        raise HTTPException(status_code=400, detail="status must be 'approved' or 'revision_requested'.")

    submission = evidence.get_evidence_by_id(body["evidenceId"])
    if not submission:
        raise HTTPException(status_code=404, detail="Evidence not found")
    ensure_may_access(session_user, submission["userId"])

    reviewed = capability.review_evidence(
        body["evidenceId"], session_user["id"], body["status"], body["comment"]
    )
    # With the proof reviewed, a finished track's post-training check may now be due.
    orchestrator.nudge(submission["userId"])
    return {"success": True, "evidence": reviewed}


# --------------------------------------------------------------------------- #
# Certifications
# --------------------------------------------------------------------------- #

@router.get("/certifications")
def list_certifications(userId: str | None = None, session_user: dict = Depends(require_auth)) -> list[dict[str, Any]]:
    """Certifications the caller may see, each with how long it is still valid. Employees
    always get their own; a manager their own and their direct reports'."""
    if session_user["role"] == EMPLOYEE:
        userId = session_user["id"]
    if userId:
        ensure_may_access(session_user, userId, NOT_OWN_DATA)
        return certifications.for_user(userId)
    return certifications.for_people(visible_user_ids(session_user))


@router.post("/certifications", status_code=201)
def add_certification(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_self_or_elevated_body)
) -> dict[str, Any]:
    """Record a certification for the signed-in person, or for a direct report: it waits
    for a manager to verify it."""
    return {"success": True, "certification": certifications.add(body.get("userId") or session_user["id"], body)}


@router.post("/certifications/{certification_id}/review")
def review_certification(
    certification_id: str,
    body: dict[str, Any] = Depends(json_body),
    session_user: dict = Depends(require_manager_or_above),
) -> dict[str, Any]:
    """A manager's verdict, recorded under the signed-in reviewer, on a certification of
    someone they may act on - never their own."""
    ensure_may_access(session_user, certifications.get(certification_id)["userId"])
    reviewed = certifications.review(certification_id, session_user, body.get("status"), body.get("comment"))
    return {"success": True, "certification": reviewed}


# --------------------------------------------------------------------------- #
# Learning plans
# --------------------------------------------------------------------------- #

@router.get("/users/{id}/learning-plan")
def get_learning_plan(id: str, _: dict = Depends(require_self_manager_or_elevated("id"))) -> list[dict[str, Any]]:
    return learning.plan_for(id)


@router.get("/users/{id}/shortlist")
def get_shortlist(id: str, _: dict = Depends(require_self_manager_or_elevated("id"))) -> dict[str, Any]:
    shortlist = talent.active_shortlist(id)
    return {
        "isShortlisted": bool(shortlist),
        "demand": shortlist["demand"] if shortlist else None,
        "shortlistedAt": shortlist["shortlistedAt"] if shortlist else None,
        # What the SkillGap agent starts from.
        "missingSkills": shortlist["missingSkills"] if shortlist else [],
        "jobDescription": shortlist["jobDescription"] if shortlist else None,
        "interviewPassed": shortlist["interviewPassed"] if shortlist else False,
    }


@router.get("/users/{id}/skillgap-assessment")
def get_skillgap_assessment(
    id: str, _: dict = Depends(require_self_manager_or_elevated("id"))
) -> dict[str, Any]:
    """The person's latest finished Level-1 assessment, and the gaps every agent
    works from."""
    person = users.get_user_by_id(id)
    if not person:
        raise HTTPException(status_code=404, detail="User not found")
    current = journey.journey(person)
    return {"assessment": current["assessment"], "gaps": current["gaps"]}


@router.get("/learning-tracker/resources")
def learning_tracker(session_user: dict = Depends(require_manager_or_above)) -> list[dict[str, Any]]:
    """The manager / L&D learning tracker: a manager sees their own reports, L&D and
    Leadership see everyone. It was previously open to any signed-in user, so an
    employee could read every colleague's learning progress."""
    return learning.resource_learning_progress(visible_user_ids(session_user))


@router.post("/learning-plan/step")
def update_step(
    body: dict[str, Any] = Depends(json_body), _: dict = Depends(require_learning_step_owner)
) -> list[dict[str, Any]]:
    if not body.get("stepId") or not body.get("status"):
        raise HTTPException(status_code=400, detail="stepId and status are required")
    owner = learning_plans.get_step_owner_id(body["stepId"])
    plan = learning.update_step(body["stepId"], body["status"], body.get("timeSpentMins"))
    if owner:
        orchestrator.nudge(owner)                 # the last step done: the check is due
    return plan


@router.get("/learning-plan/step/{stepId}/quiz")
def get_quiz(stepId: str, session_user: dict = Depends(require_auth)) -> dict[str, Any]:
    ensure_may_access(session_user, learning_plans.get_step_owner_id(stepId))
    return learning.quiz_for(stepId)


@router.post("/learning-plan/step/{stepId}/quiz")
def submit_quiz(
    stepId: str,
    body: dict[str, Any] = Depends(json_body),
    session_user: dict = Depends(require_auth),
) -> dict[str, Any]:
    # Only the learner may take their own knowledge check.
    owner = learning_plans.get_step_owner_id(stepId)
    if owner and owner != session_user["id"]:
        raise HTTPException(status_code=403, detail="Only the learner can take this knowledge check.")
    result = learning.submit_quiz(stepId, body.get("answers"), body.get("timeSpentMins"))
    orchestrator.nudge(session_user["id"])
    return result


@router.post("/learning-plan/deadline")
def update_deadline(
    body: dict[str, Any] = Depends(json_body), _: dict = Depends(require_self_or_elevated_body)
) -> dict[str, Any]:
    if not body.get("userId") or not body.get("targetDeadline"):
        raise HTTPException(status_code=400, detail="userId and targetDeadline are required")
    plan = learning.update_deadline(body["userId"], body["targetDeadline"], body.get("deadlineType"))
    return {"success": True, "plan": plan}


@router.post("/learning-plan/suggest")
def suggest_track(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    """A track built from the employee's own gaps, for the assigner to check."""
    if not body.get("userId"):
        raise HTTPException(status_code=400, detail="userId is required")
    ensure_may_access(session_user, body["userId"])
    return orchestrator.suggest_track(session_user, body["userId"], body.get("demandId") or None, body.get("format"))


@router.post("/learning-plan/assign")
def assign_track(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    steps = body.get("steps")
    if not body.get("userId") or not body.get("targetDeadline") or not isinstance(steps, list) or not steps:
        raise HTTPException(
            status_code=400,
            detail="userId, targetDeadline, and non-empty steps array are required",
        )
    # Assigning replaces the employee's whole plan, so a manager may only do it for
    # their own reports.
    ensure_may_access(session_user, body["userId"])
    # The orchestrator holds the rule: a project track only after the Level-1
    # assessment for it, unless a reason is given (body.overrideReason).
    return {"success": True, **orchestrator.assign_track(session_user, body)}


# --------------------------------------------------------------------------- #
# Reminders
# --------------------------------------------------------------------------- #

@router.get("/reminders")
def list_reminders(userId: str | None = None, session_user: dict = Depends(require_auth)) -> list[dict[str, Any]]:
    if session_user["role"] == EMPLOYEE:
        userId = session_user["id"]
    if userId:
        ensure_may_access(session_user, userId, NOT_OWN_DATA)
        return reminders.get_reminders(userId)
    visible = visible_user_ids(session_user)
    rows = reminders.get_reminders(None)
    return rows if visible is None else [r for r in rows if r["userId"] in visible]


# Written only by the server, from records: a project handoff, an L&D campaign, a
# manager's escalation. Accepting them here would let any caller who may post a
# reminder for themselves forge one.
SYSTEM_REMINDER_TYPES = {"escalation", "campaign", "ld_escalation", "workflow"}


@router.post("/manager/escalate", status_code=201)
def escalate_to_ld(
    body: dict[str, Any] = Depends(json_body), session_user: dict = Depends(require_manager_or_above)
) -> dict[str, Any]:
    employee_id = body.get("employeeId")
    if not employee_id:
        raise HTTPException(status_code=400, detail="employeeId is required.")
    ensure_may_access(session_user, employee_id)
    return {"success": True, "reminder": analytics.escalate_to_ld(session_user, employee_id)}


@router.post("/reminders", status_code=201)
def create_reminder(
    body: dict[str, Any] = Depends(json_body), _: dict = Depends(require_self_or_elevated_body)
) -> dict[str, Any]:
    if not all(body.get(f) for f in ("userId", "title", "message")):
        raise HTTPException(status_code=400, detail="Missing required reminder parameters")
    if body.get("type") in SYSTEM_REMINDER_TYPES:
        raise HTTPException(status_code=400, detail="This kind of reminder is created by the system, not posted.")
    reminder = reminders.create_reminder(
        body["userId"], body.get("targetRole") or "Employee",
        body.get("type") or "weekly_reminder", body["title"], body["message"],
    )
    return {"success": True, "reminder": reminder}
