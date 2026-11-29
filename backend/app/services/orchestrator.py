"""The orchestrator: the one place that decides what may happen next on a person's way
from a client project to a client resume, starts each agent, and records every run.

A case is one person and one project. The handoff opens it. Its stage is not stored
separately: it is worked out each time from what the agents stored
(journey.case_progress), so the Workflow page, the rules below and the deployment
pipeline never disagree.

What may happen in which order is decided here, not inside the agents:
    * a project's Level-1 assessment only after the handoff to that project;
    * a project learning track only after that assessment, unless a manager or L&D
      gives a reason (an interview days away, say);
    * the post-training check only after every step of that track, again unless a
      reason is given;
    * the client resume only when its three checks pass (talent.resume_eligibility).
A reason that sets a rule aside is kept with the run. Agents still check that their
own inputs make sense.

Every agent action goes through `run`, which records it in agent_runs: which agent,
about whom and which project, who started it, how it ended (succeeded, refused or
failed), how many model answers it asked for and got, whether it fell back to its
answer from records, and a short summary of what went in and what came out.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, TypeVar

from .. import ai
from ..database import transaction
from ..errors import DomainError, Forbidden, Invalid, NeedsOverride, NotFound
from ..repositories import agent_runs, assessments, demands, skillgap as stored, users
from ..repositories._common import iso
from . import copilot, journey, learning, skillgap, talent

logger = logging.getLogger("cybridge.orchestrator")
T = TypeVar("T")

DEMAND, SKILLGAP, CONCIERGE, GROW, ANALYTICS = (
    "Demand-to-Deployment", "SkillGap-to-Growth", "Learning Concierge", "Manager GROW Coach",
    "Capability Analytics",
)


@dataclass(frozen=True)
class Agent:
    key: str
    label: str
    group: str        # the business agent it belongs to
    kind: str         # "ai": may ask the model; "rules": never does; "decision": a person's
    does: str


AGENTS: dict[str, Agent] = {a.key: a for a in (
    Agent("jd_reader", "Job description reader", DEMAND, "ai",
          "Reads a pasted or uploaded job description into the demand form."),
    Agent("matcher", "Candidate matching", DEMAND, "rules",
          "Ranks every employee against a demand, with the reason for each score."),
    Agent("handoff", "Handoff", DEMAND, "rules",
          "Opens a case: saves the levels held that day and tells the person what is missing."),
    Agent("assessment_builder", "Level-1 assessment", SKILLGAP, "ai",
          "Writes the person's questions, or takes them from the question bank."),
    Agent("answer_grader", "Answer grading", SKILLGAP, "ai",
          "Grades a spoken or typed answer against its marking guide."),
    Agent("assessment_scorer", "Level-1 result", SKILLGAP, "rules",
          "Scores the stored answers and names the gaps."),
    Agent("skillgap_chat", "SkillGap copilot", SKILLGAP, "ai",
          "Answers a person's questions about their gaps."),
    Agent("track_builder", "Learning track draft", CONCIERGE, "rules",
          "Drafts a dated track from the person's gaps and the course catalogue."),
    Agent("track_assigner", "Learning track", CONCIERGE, "rules",
          "Gives the person the track a manager or L&D approved, and tells them."),
    Agent("concierge_chat", "Learning Concierge", CONCIERGE, "ai",
          "Answers technical questions from the person's project, score and gaps."),
    Agent("post_training_check", "Post-training check", GROW, "ai",
          "Compares readiness now with readiness at handoff, for the manager to sign off."),
    Agent("sign_off", "Manager sign-off", GROW, "decision",
          "The manager's decision on the post-training check: cleared or not ready."),
    Agent("coach_chat", "GROW coach", GROW, "ai",
          "Answers a manager's coaching questions from their team's records."),
    Agent("manager_insight", "Manager insight", GROW, "ai",
          "A short briefing on one team member for their manager."),
    Agent("analytics_chat", "Capability Analytics", ANALYTICS, "ai",
          "Answers leadership questions from the organisation's computed figures."),
    Agent("client_resume", "Client resume", DEMAND, "ai",
          "Writes the client resume from verified facts once its three checks pass."),
)}

CHAT = {"skill_gap": "skillgap_chat", "concierge": "concierge_chat", "coach": "coach_chat",
        "analytics": "analytics_chat"}

STAGES = [
    ("handed_off", "Handed off"), ("assessed", "Assessed"), ("learning", "Learning"),
    ("trained", "Trained"), ("awaiting_signoff", "Awaiting sign-off"), ("not_ready", "Not ready"),
    ("cleared", "Cleared"), ("resume_ready", "Resume ready"),
]
STAGE_LABEL = dict(STAGES)
MIN_REASON = 10


def _now() -> str:
    return iso(datetime.now(timezone.utc))


# --------------------------------------------------------------------------- #
# Runs
# --------------------------------------------------------------------------- #

def run(
    agent: str,
    actor: dict[str, Any] | None,
    work: Callable[[], T],
    *,
    user_id: str | None = None,
    demand_id: str | None = None,
    inputs: dict[str, Any] | None = None,
    summary: Callable[[T], dict[str, Any]] | None = None,
    override: str | None = None,
) -> T:
    """Do one agent's work and record how it went. The work's own answer or error is
    passed on unchanged; recording never stops it."""
    started = _now()
    record = {
        "agent": agent, "userId": user_id, "demandId": demand_id,
        "triggeredBy": actor["id"] if actor else None, "overrideReason": override,
        "input": inputs or {}, "startedAt": started,
    }
    with ai.counting() as tally:
        try:
            result = work()
        except DomainError as refused:
            _store(record, tally, "refused", message=refused.message)
            raise
        except Exception as error:
            _store(record, tally, "failed", message=f"Unexpected error ({type(error).__name__}).")
            raise
    fell_back = tally.calls > tally.answered or (isinstance(result, dict) and bool(result.get("_fallback")))
    output: dict[str, Any] = {}
    if summary:
        try:
            output = summary(result)
        except Exception:                                   # a summary must never cost the answer
            logger.exception("Could not summarise a %s run.", agent)
    _store(record, tally, "succeeded", fallback=fell_back, output=output)
    return result


def _store(record: dict[str, Any], tally: ai.Tally, status: str, *, fallback: bool = False,
           output: dict[str, Any] | None = None, message: str | None = None) -> None:
    try:
        # A run about someone or something that does not exist is still recorded, without the link.
        if record["userId"] and not users.get_user_by_id(record["userId"]):
            record = {**record, "input": {**record["input"], "userId": record["userId"]}, "userId": None}
        agent_runs.record({
            **record, "status": status, "finishedAt": _now(), "aiCalls": tally.calls,
            "aiAnswered": tally.answered, "usedFallback": fallback, "output": output or {}, "message": message,
        })
    except Exception:
        logger.exception("Could not record a %s run.", record["agent"])


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #

def _reason(override: Any) -> str | None:
    text = override.strip() if isinstance(override, str) else ""
    return text or None


def _gate(passes: bool, refusal: str, override: Any) -> str | None:
    """Pass, or pass with the reason given for setting the rule aside, or refuse in a
    way the screen can answer with a reason."""
    if passes:
        return None
    reason = _reason(override)
    if reason is None:
        raise NeedsOverride(f"{refusal} To go ahead anyway, give a reason; it is kept with the case.")
    if len(reason) < MIN_REASON:
        raise Invalid(f"Give a reason of at least {MIN_REASON} characters for going ahead anyway.")
    return reason


def _refused(agent: str, actor: dict[str, Any], user_id: str | None, demand_id: str | None,
             refusal: DomainError) -> None:
    """A rule refused the action before the agent ran: recorded like any refused run."""
    _store({"agent": agent, "userId": user_id, "demandId": demand_id, "triggeredBy": actor["id"],
            "overrideReason": None, "input": {}, "startedAt": _now()}, ai.Tally(), "refused",
           message=refusal.message)


def _case(user_id: str, demand_id: str) -> dict[str, Any]:
    with transaction():
        return journey.case_progress(user_id, demand_id)


# --------------------------------------------------------------------------- #
# Actions: each one an agent run
# --------------------------------------------------------------------------- #

def read_job_description(actor: dict[str, Any], text: str) -> dict[str, Any]:
    return run(
        "jd_reader", actor, lambda: talent.parse_job_description(text),
        inputs={"characters": len(text)},
        summary=lambda r: {"projectName": r.get("projectName") or "",
                           "requiredSkills": len(r.get("requiredSkills") or [])},
    )


def match(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    def summary(r: dict[str, Any]) -> dict[str, Any]:
        scores = [m["overallMatchPct"] for m in r["matches"]]
        return {"ranked": len(scores), "best": max(scores, default=None),
                "strong": sum(s >= 80 for s in scores)}
    return run("matcher", actor, lambda: talent.match_candidates(talent.resolve_demand(body)),
               demand_id=body.get("demandId") or None, summary=summary)


def hand_off(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Opens the case."""
    return run(
        "handoff", actor,
        lambda: talent.handoff(body["employeeId"], body.get("demandId"),
                               body.get("missingSkills") or [], body.get("clientInterviewDate")),
        user_id=body["employeeId"], demand_id=body.get("demandId") or None,
        summary=lambda r: {"missingSkills": len(r["missingSkills"]), "interviewPassed": r["interviewPassed"]},
    )


def start_assessment(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    demand_id = body.get("demandId") if body.get("assessmentMode") != skillgap.SELF else None

    def work() -> dict[str, Any]:
        if demand_id and demands.get_project_demand_by_id(demand_id) and not _case(user["id"], demand_id)["handedOff"]:
            raise Invalid("You have not been handed off to this project.")
        return skillgap.start(user, body)

    return run(
        "assessment_builder", user, work, user_id=user["id"], demand_id=demand_id or None,
        inputs={"mode": body.get("assessmentMode") or skillgap.PROJECT},
        summary=lambda a: {"multipleChoice": len(a["mcqs"]), "spoken": len(a["videoQuestions"]),
                           "practical": bool(a.get("practicalExercise"))},
    )


def _assessment_demand(assessment_id: Any) -> str | None:
    found = stored.get(str(assessment_id or ""))
    return found.get("demandId") if found else None


def grade_answer(user: dict[str, Any], body: dict[str, Any], answer: str) -> dict[str, Any]:
    if body.get("assessmentId"):
        work = lambda: skillgap.evaluate_for(user, body["assessmentId"], body.get("questionId"), answer)  # noqa: E731
        demand_id, inputs = _assessment_demand(body["assessmentId"]), {"questionId": body.get("questionId")}
    else:
        work, demand_id, inputs = (lambda: skillgap.evaluate_answer(body)), None, {"practice": True}
    return run(
        "answer_grader", user, work, user_id=user["id"], demand_id=demand_id, inputs=inputs,
        summary=lambda e: {"score": e.get("overallScore"), "provisional": bool(e.get("_fallback"))},
    )


def finish_assessment(user: dict[str, Any], assessment_id: Any, will: Any) -> dict[str, Any]:
    return run(
        "assessment_scorer", user, lambda: skillgap.finish(user, assessment_id, will),
        user_id=user["id"], demand_id=_assessment_demand(assessment_id),
        summary=lambda a: {"overallScore": (a.get("result") or {}).get("overallScore"),
                           "gaps": len((a.get("result") or {}).get("gaps") or [])},
    )


def suggest_track(actor: dict[str, Any], user_id: str, demand_id: str | None, fmt: Any) -> dict[str, Any]:
    return run(
        "track_builder", actor, lambda: learning.suggest_track(user_id, demand_id, fmt),
        user_id=user_id, demand_id=demand_id,
        summary=lambda t: {"steps": len(t["steps"]), "gaps": len(t["gaps"]), "deadline": t["suggestedDeadline"]},
    )


def assign_track(actor: dict[str, Any], body: dict[str, Any]) -> list[dict[str, Any]]:
    """Rule: a project track only after the Level-1 assessment for that project."""
    user_id, demand_id = body["userId"], body.get("demandId") or None
    reason = None
    if demand_id and demands.get_project_demand_by_id(demand_id) and users.get_user_by_id(user_id):
        try:
            reason = _gate(
                _case(user_id, demand_id)["assessedAt"] is not None,
                "This person has not taken the Level-1 assessment for this project yet.",
                body.get("overrideReason"),
            )
        except DomainError as refusal:
            _refused("track_assigner", actor, user_id, demand_id, refusal)
            raise
    return run(
        "track_assigner", actor,
        lambda: learning.assign_track(user_id, body["targetDeadline"], body.get("deadlineType") or "client_interview",
                                      body["steps"], demand_id, actor),
        user_id=user_id, demand_id=demand_id, override=reason,
        inputs={"steps": len(body["steps"]), "deadline": str(body["targetDeadline"])[:10]},
        summary=lambda plan: {"steps": len(plan)},
    )


def post_training_check(actor: dict[str, Any], employee_id: str, demand_id: str | None, override: Any) -> dict[str, Any]:
    """Rule: only after every step of the project's track is done."""
    person = users.get_user_by_id(employee_id)
    reason = None
    if person:
        project = demand_id or ((journey.journey(person)["project"] or {}).get("id"))
        if project and demands.get_project_demand_by_id(project):
            demand_id = project
            progress = _case(employee_id, project)
            left = progress["steps"] - progress["stepsDone"]
            try:
                reason = _gate(
                    progress["trained"],
                    "This person has not finished the learning track for this project yet"
                    + (f" ({left} of {progress['steps']} steps left)." if progress["steps"] else ": none has been given."),
                    override,
                )
            except DomainError as refusal:
                _refused("post_training_check", actor, employee_id, project, refusal)
                raise
    return run(
        "post_training_check", actor, lambda: copilot.post_assessment(employee_id, demand_id, actor["id"]),
        user_id=employee_id, demand_id=demand_id, override=reason,
        summary=lambda r: {"readinessNow": (r.get("readiness") or {}).get("now"),
                           "readinessAtHandoff": (r.get("readiness") or {}).get("atHandoff")},
    )


def sign_off(actor: dict[str, Any], assessment_id: str, decision: str) -> dict[str, Any]:
    existing = assessments.get_post_assessment(assessment_id) or {}
    return run(
        "sign_off", actor, lambda: copilot.sign_off_assessment(assessment_id, actor["id"], decision),
        user_id=existing.get("employeeId"), demand_id=existing.get("demandId"),
        summary=lambda a: {"decision": a["status"]},
    )


class NotEligible(Forbidden):
    """The client resume's three checks do not all pass."""

    def __init__(self, eligibility: dict[str, Any]) -> None:
        super().__init__("This employee is not yet eligible for client resume generation.")
        self.extra = {"reasons": eligibility["reasons"], "eligibility": eligibility}


def client_resume(actor: dict[str, Any], employee: dict[str, Any], demand_id: str) -> dict[str, Any]:
    """Rule: only when the three checks pass. Generation is gated on stored proof, never
    on anything the caller asserts."""
    def work() -> dict[str, Any]:
        eligibility = talent.resume_eligibility(employee["id"], demand_id)
        if not eligibility["eligible"]:
            raise NotEligible(eligibility)
        return {"resume": talent.client_resume(employee, demand_id, eligibility), "eligibility": eligibility}

    return run("client_resume", actor, work, user_id=employee["id"], demand_id=demand_id,
               summary=lambda r: {"characters": len(r["resume"])})


def ask_copilot(actor: dict[str, Any], subject_id: str, prompt: str, agent: Any, org_view: bool,
                skill_id: Any) -> str:
    key = CHAT.get(agent, "concierge_chat")
    if agent == "coach" and org_view and subject_id == actor["id"]:
        work = lambda: copilot.coach_team(actor, prompt)  # noqa: E731
    else:
        work = lambda: copilot.orchestrate(subject_id, prompt, agent, org_view, skill_id)  # noqa: E731
    return run(key, actor, work, user_id=subject_id, inputs={"characters": len(prompt)},
               summary=lambda text: {"characters": len(text or "")})


def manager_insight(actor: dict[str, Any], employee_id: str) -> str:
    return run("manager_insight", actor, lambda: copilot.manager_insight(employee_id), user_id=employee_id,
               summary=lambda text: {"characters": len(text or "")})


# --------------------------------------------------------------------------- #
# Cases
# --------------------------------------------------------------------------- #

def stage_of(progress: dict[str, Any]) -> dict[str, Any]:
    """The case's stage, since when, who it waits for and what they should do next."""
    check = progress["check"] or {}
    status = check.get("status")
    done, steps = progress["stepsDone"], progress["steps"]
    if progress["eligible"]:
        key, since, waiting, step = "resume_ready", check.get("signedOffAt"), "manager", "Generate the client resume"
    elif status == "cleared":
        key, since, waiting = "cleared", check.get("signedOffAt"), "manager"
        step = progress["reasons"][0] if progress["reasons"] else "Check what still blocks the client resume"
    elif status == "not_ready":
        key, since, waiting = "not_ready", check.get("signedOffAt"), "manager"
        step = "Agree more learning, then run a new post-training check"
    elif status == "pending_signoff":
        key, since, waiting, step = "awaiting_signoff", check.get("createdAt"), "manager", \
            "Sign off the post-training check: cleared or not ready"
    elif progress["trained"]:
        key, since, waiting, step = "trained", progress["trainedAt"], "manager", "Run the post-training check"
    elif steps:
        key, since, waiting = "learning", progress["lastCapturedAt"], "employee"
        step = f"Finish the learning track: {done} of {steps} step{'' if steps == 1 else 's'} done"
    elif progress["assessedAt"]:
        key, since, waiting, step = "assessed", progress["assessedAt"], "manager", "Give a learning track (manager or L&D)"
    else:
        key, since, waiting, step = "handed_off", progress["lastCapturedAt"], "employee", "Take the Level-1 assessment"
    return {"stage": key, "stageLabel": STAGE_LABEL[key], "since": since, "waitingFor": waiting, "nextAction": step}


def _days_since(moment: str | None) -> int | None:
    if not moment:
        return None
    try:
        then = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - then).days)


def _row(user_id: str, demand_id: str, people: dict[str, dict[str, Any]],
         projects: dict[str, dict[str, Any]], runs: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any] | None:
    person, demand = people.get(user_id), projects.get(demand_id)
    if not person or not demand:
        return None
    progress = journey.case_progress(user_id, demand_id)
    state = stage_of(progress)
    manager = people.get(person.get("managerId") or "")
    notes = []
    if progress["pendingEvidence"] and state["stage"] in ("learning", "trained"):
        n = progress["pendingEvidence"]
        notes.append(f"{n} piece{'' if n == 1 else 's'} of proof waiting for the manager")
    if talent.has_passed(demand.get("clientInterviewDate")):
        notes.append("The interview date has passed")
    tally = runs.get((user_id, demand_id), {})
    return {
        "userId": user_id, "name": person["name"], "title": person["title"], "avatar": person["avatar"],
        "managerId": person.get("managerId"), "managerName": manager["name"] if manager else None,
        "demandId": demand_id, "projectName": demand["projectName"], "customerName": demand["customerName"],
        "interviewDate": demand.get("clientInterviewDate"),
        **state,
        "waitingName": person["name"] if state["waitingFor"] == "employee" else (manager["name"] if manager else None),
        "daysInStage": _days_since(state["since"]),
        "notes": notes,
        "runs": tally.get("runs", 0), "problems": tally.get("problems") or 0, "lastRunAt": tally.get("lastRunAt"),
    }


def cases(visible: set[str] | None) -> dict[str, Any]:
    """Every case the viewer may see: their team's for a manager, everyone's for L&D and
    Leadership. Longest waiting first within each stage."""
    order = {key: i for i, (key, _) in enumerate(STAGES)}
    with transaction():
        people = {u["id"]: u for u in users.get_users()}
        projects = {d["id"]: d for d in demands.get_project_demands()}
        runs = agent_runs.counts_by_case()
        rows = [
            r for u, d in assessments.handed_off_pairs()
            if visible is None or u in visible
            for r in [_row(u, d, people, projects, runs)] if r
        ]
    rows.sort(key=lambda r: (order[r["stage"]], -(r["daysInStage"] or 0), r["name"]))
    return {
        "stages": [{"key": k, "label": label, "count": sum(r["stage"] == k for r in rows)} for k, label in STAGES],
        "cases": rows,
    }


def case_detail(user_id: str, demand_id: str) -> dict[str, Any]:
    with transaction():
        person, demand = users.get_user_by_id(user_id), demands.get_project_demand_by_id(demand_id)
        if not person or not demand or not assessments.get_baselines(user_id, demand_id):
            raise NotFound("No such case: this person has not been handed off to this project.")
        people = {u["id"]: u for u in users.get_users()}
        row = _row(user_id, demand_id, people, {demand_id: demand}, agent_runs.counts_by_case())
        progress = journey.case_progress(user_id, demand_id)
        runs = agent_runs.for_case(user_id, demand_id)

    def first(agent: str) -> str | None:
        times = [r["startedAt"] for r in runs if r["agent"] == agent and r["status"] == "succeeded"]
        return min(times) if times else None

    check = progress["check"] or {}
    steps = [
        ("Handed off", first("handoff") or (progress["lastCapturedAt"] if not progress["steps"] else None), True),
        ("Level-1 assessment taken", progress["assessedAt"], progress["assessedAt"] is not None),
        ("Learning track given", first("track_assigner") or (progress["lastCapturedAt"] if progress["steps"] else None),
         progress["steps"] > 0),
        ("Learning track finished", progress["trainedAt"], progress["trained"]),
        ("Post-training check", check.get("createdAt"), bool(check)),
        ("Signed off" + (f": {check['status'].replace('_', ' ')}" if check.get("signedOffAt") else ""),
         check.get("signedOffAt"), bool(check.get("signedOffAt"))),
        ("Client resume ready", None, progress["eligible"]),
    ]
    return {
        "case": row,
        "timeline": [{"label": label, "at": at, "reached": reached} for label, at, reached in steps],
        "reasons": progress["reasons"],
        "overrides": [
            {"agent": AGENTS[r["agent"]].label if r["agent"] in AGENTS else r["agent"], "reason": r["overrideReason"],
             "by": r.get("triggeredByName"), "at": r["startedAt"]}
            for r in runs if r.get("overrideReason")
        ],
        "runs": [_public_run(r) for r in runs],
    }


def _public_run(r: dict[str, Any]) -> dict[str, Any]:
    agent = AGENTS.get(r["agent"])
    return {
        "id": r["id"], "agent": r["agent"], "label": agent.label if agent else r["agent"],
        "group": agent.group if agent else None, "status": r["status"], "startedAt": r["startedAt"],
        "finishedAt": r["finishedAt"], "by": r.get("triggeredByName"), "userId": r.get("userId"),
        "demandId": r.get("demandId"), "aiCalls": r["aiCalls"], "aiAnswered": r["aiAnswered"],
        "usedFallback": r["usedFallback"], "overrideReason": r.get("overrideReason"),
        "output": r["output"], "message": r.get("message"),
    }


def _in_view(r: dict[str, Any], visible: set[str] | None) -> bool:
    return visible is None or r.get("userId") in visible or r.get("triggeredBy") in visible


def agents_overview(visible: set[str] | None, days: int = 30) -> dict[str, Any]:
    """Each agent with what it did in the last `days`, in the viewer's scope, and the
    runs that did not succeed."""
    since = iso(datetime.now(timezone.utc) - timedelta(days=days))
    with transaction():
        recent = [r for r in agent_runs.recent(since, limit=5000) if _in_view(r, visible)]
        names = {u["id"]: u["name"] for u in users.get_users()}
    listed = []
    for agent in AGENTS.values():
        mine = [r for r in recent if r["agent"] == agent.key]
        listed.append({
            **asdict(agent), "runs": len(mine),
            "refused": sum(r["status"] == "refused" for r in mine),
            "failed": sum(r["status"] == "failed" for r in mine),
            "fellBack": sum(r["status"] == "succeeded" and r["usedFallback"] for r in mine),
            "lastRunAt": max((r["startedAt"] for r in mine), default=None),
        })
    problems = [
        {**_public_run(r), "about": names.get(r.get("userId") or "")}
        for r in recent if r["status"] != "succeeded"
    ][:25]
    return {"days": days, "agents": listed, "problems": problems,
            "groups": [DEMAND, SKILLGAP, CONCIERGE, GROW, ANALYTICS]}
