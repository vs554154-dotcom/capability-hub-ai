"""One person's place in the demand-to-deployment flow, read from what each agent
stored: the project they were handed off to, their SkillGap result, their gaps, and
their learning plan. Every agent that works on a person starts from this, so the
Concierge, the track builder, the GROW coach and the manager's board never disagree
about what is missing."""
from __future__ import annotations

import re
from typing import Any

from ..repositories import (
    agent_runs, assessments, catalog, client_decisions, client_interviews, demands, evidence, learning, reminders,
    skillgap as stored,
    user_skills,
)
from . import skillgap, speaking_pace
from .matching import VERIFIED_LEVEL, courses_for
from .talent import active_shortlist, project_readiness, resume_eligibility


def topic(label: str) -> str:
    """A gap as a topic name: without the examples in brackets, and not too long to be
    the title of a learning step."""
    name = re.sub(r"\s*\([^)]*\)?", "", label).strip().rstrip(".")
    if len(name) > 70:
        name = name[:70].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    return name or label


# A gap's reason when a client found the skill weak in an interview.
CLIENT = "client interview"


def client_gaps(user_id: str, demand_id: str | None = None) -> list[dict[str, Any]]:
    """The skills a client found weak in an interview that the person has not shown since,
    the latest interview first: each catalogue skill a recorded interview names, until a
    manager approves proof of it after that interview was recorded. With `demand_id`, only
    that project's client. A name the catalogue does not know stays in the interview's
    notes: no step or proof can be tied to it."""
    by_name = {s["name"].lower(): s for s in catalog.get_skills()}
    proven = [(e["skillId"], e.get("reviewedAt") or "") for e in evidence.get_for_user(user_id)
              if e["status"] == "approved"]
    found: list[dict[str, Any]] = []
    for interview in client_interviews.for_user(user_id):
        if demand_id and interview["demandId"] != demand_id:
            continue
        for name in interview.get("weakSkills") or []:
            skill = by_name.get(name.lower())
            if skill and not any(sid == skill["id"] and at > interview["recordedAt"] for sid, at in proven):
                found.append({"skillId": skill["id"], "skillName": skill["name"],
                              "demandId": interview["demandId"], "heldOn": interview["heldOn"]})
    return found


def gaps_for(
    person: dict[str, Any],
    shortlist: dict[str, Any] | None,
    assessment: dict[str, Any] | None,
    client: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """What this person still has to close, most urgent first: what a client found weak
    in an interview (`client`, by default from every interview: see client_gaps), skills
    their project requires, then what the assessment found, then their target role,
    largest deficit first. A skill that several of them name appears once, with every
    reason. How an answer was told is feedback on the result, not something to study, so
    communication notes are not gaps here."""
    names = {s["id"]: s["name"] for s in catalog.get_skills()}
    held = {s["skillId"]: s for s in user_skills.get_user_skills(person["id"])}
    gaps: dict[str, dict[str, Any]] = {}

    def add(skill_id: str | None, name: str, target: int | None, source: str) -> None:
        gap = gaps.setdefault(skill_id or name.lower(), {
            "skillId": skill_id,
            "skillName": name,
            "current": held[skill_id]["currentLevel"] if skill_id in held else None,
            "target": None,
            "sources": [],
        })
        if target is not None:
            gap["target"] = max(target, gap["target"] or 0)
        if source not in gap["sources"]:
            gap["sources"].append(source)

    for c in client_gaps(person["id"]) if client is None else client:
        add(c["skillId"], c["skillName"], None, CLIENT)
    for r in (shortlist or {}).get("requirements", []):
        if not r["met"]:
            add(r["skillId"], r["skillName"], VERIFIED_LEVEL, "project")
    for g in ((assessment or {}).get("result") or {}).get("gaps", []):
        if g["source"] != "communication":
            add(g["skillId"], g["skillName"] or topic(g["label"]), None, "assessment")
    below = [s for s in held.values() if s["currentLevel"] < s["targetLevel"]]
    for s in sorted(below, key=lambda s: (s["currentLevel"] - s["targetLevel"], names.get(s["skillId"], ""))):
        add(s["skillId"], names.get(s["skillId"], s["skillId"]), s["targetLevel"], "target role")
    return list(gaps.values())


def journey(person: dict[str, Any]) -> dict[str, Any]:
    """Everything the agents have recorded about this person's way to deployment."""
    shortlist = active_shortlist(person["id"])
    assessment = skillgap.latest(person["id"])
    plan = learning.get_learning_plan(person["id"])
    done = [p for p in plan if p["status"] == "completed"]
    scored = [p["quizScore"] for p in done if p["quizScore"]]
    demand = shortlist["demand"] if shortlist else None
    return {
        "project": demand,
        "interviewPassed": shortlist["interviewPassed"] if shortlist else False,
        "readiness": project_readiness(person, demand) if demand else None,
        "assessment": assessment,
        "gaps": gaps_for(person, shortlist, assessment),
        "plan": {
            "total": len(plan),
            "done": len(done),
            "forProject": bool(demand) and any(p.get("demandId") == demand["id"] for p in plan),
            "averageQuiz": round(sum(scored) / len(scored)) if scored else None,
            "next": next((p for p in plan if p["status"] != "completed"), None),
        },
        "postAssessment": (
            assessments.get_latest_post_assessment(person["id"], demand["id"]) if demand else None
        ),
    }


def unchecked_reviews(user_id: str, demand_id: str) -> list[dict[str, Any]]:
    """The outputs on a case the verifier marked "needs review" that no person has checked
    yet. Only the latest output of each kind counts - a later run of the same agent replaces
    an earlier one (a grade, of the same question) - so a test taken again, or a check
    drafted again, no longer holds the case for the old one."""
    seen: set[tuple[str, Any]] = set()
    found = []
    for run in agent_runs.for_case(user_id, demand_id):          # newest first
        if run["status"] != "succeeded":
            continue
        key = (run["agent"], run["input"].get("questionId") if run["agent"] == "answer_grader" else None)
        if key in seen:
            continue
        seen.add(key)
        if run.get("verdict") == "needs_review" and not run.get("reviewedAt"):
            found.append({"id": run["id"], "agent": run["agent"]})
    return found


# How a handoff notice's title starts: the orchestrator tells a person once per project.
HANDOFF_NOTICE = "SkillGap Handoff"


def case_progress(user_id: str, demand_id: str) -> dict[str, Any]:
    """Where one person's case for one project stands, read from what the agents stored:
    the handoff, the Level-1 result for that project, its learning track, the latest
    post-training check and the resume's three checks. The orchestrator's rules, the
    Workflow page and the deployment pipeline all read this, so they cannot disagree.

    `lastCapturedAt` is when the levels were last saved for the project: at the handoff,
    and again when a track for it is given or the person is handed off to it again.
    `handedOffAt` is the first time, which no later save moves: the time to readiness and
    the time to deployment count from it.
    `toldOfHandoff`: the person has had the handoff notice for this project (it carries
    the project's name), from the orchestrator or, before it sent them, the handoff.
    `interview`: the client interview, as recorded once the client has the resume (passed or
    not, on which day, what the client said); `decision`: the client's, after it (started on
    the project, or not)."""
    baselines = assessments.get_baselines(user_id, demand_id)
    demand = demands.get_project_demand_by_id(demand_id)
    assessed = stored.latest_completed(user_id, demand_id)
    steps = [
        s for s in learning.get_learning_plan(user_id)
        if s.get("demandId") == demand_id and s.get("purpose") == "project_hiring"
    ]
    done = [s for s in steps if s["status"] == "completed"]
    check = assessments.get_latest_post_assessment(user_id, demand_id)
    eligibility = resume_eligibility(user_id, demand_id)
    trained = bool(steps) and len(done) == len(steps)
    return {
        "handedOff": bool(baselines),
        "handedOffAt": min((b["firstCapturedAt"] for b in baselines), default=None),
        "lastCapturedAt": max((b["capturedAt"] for b in baselines), default=None),
        "toReview": unchecked_reviews(user_id, demand_id) if baselines else [],
        "toldOfHandoff": bool(baselines and demand) and reminders.has_titled(
            user_id, HANDOFF_NOTICE, demand["projectName"] or "Project Opportunity"),
        "assessedAt": assessed["completedAt"] if assessed else None,
        "assessmentScore": ((assessed.get("result") or {}).get("overallScore")) if assessed else None,
        "steps": len(steps),
        "stepsDone": len(done),
        "trained": trained,
        "trainedAt": max((s.get("completedAt") or "" for s in done), default="") or None if trained else None,
        "check": (
            {"id": check["id"], "status": check["status"], "createdAt": check["createdAt"],
             "signedOffAt": check.get("signedOffAt")}
            if check else None
        ),
        "eligible": eligibility["eligible"],
        "reasons": eligibility["reasons"],
        "pendingEvidence": sum(1 for e in evidence.get_for_user(user_id) if e["status"] == "pending"),
        # When proof was last approved: a post-training check older than that is out of date.
        "lastProofAt": max((e.get("reviewedAt") or "" for e in evidence.get_for_user(user_id)
                            if e["status"] == "approved"), default="") or None,
        # When the client resume was first made, how the client's interview went, and what
        # the client decided once they had it.
        "resumeAt": agent_runs.first_success(user_id, demand_id, "client_resume") if baselines else None,
        "interview": client_interviews.get(user_id, demand_id) if baselines else None,
        "decision": client_decisions.get(user_id, demand_id) if baselines else None,
    }


def gap_line(gap: dict[str, Any]) -> str:
    """"React: level 2 of 4 (project, target role)"."""
    if gap["target"] is None:
        level = ""
    elif gap["current"] is None:
        level = f": no record yet, target {gap['target']}"
    else:
        level = f": level {gap['current']} of {gap['target']}"
    return f"{gap['skillName']}{level} ({', '.join(gap['sources'])})"


def journey_lines(j: dict[str, Any]) -> list[str]:
    """The journey as plain text, for the copilots' prompts and their fallbacks."""
    lines: list[str] = []
    if j["project"]:
        lines.append(f"Active project: {j['project']['projectName']} for {j['project']['customerName']}")
        readiness = j["readiness"]
        if readiness["now"] is not None:
            start = f" (was {readiness['atHandoff']}% at handoff)" if readiness["atHandoff"] is not None else ""
            lines.append(f"Project requirements met: {readiness['now']}%{start}")
        if readiness["closed"]:
            lines.append(f"Closed since handoff: {', '.join(readiness['closed'])}")
    else:
        lines.append("Active project: none")
    if j["assessment"]:
        score = j["assessment"]["result"]["overallScore"]
        lines.append(
            f"Level-1 SkillGap assessment score ({j['assessment']['roleTitle']}): "
            + (f"{score}%" if score is not None else "taken, not graded")
        )
        paced = j["assessment"]["result"].get("speakingPace")
        if paced:
            lines.append(f"Speaking pace in its spoken answers: {speaking_pace.line(paced)}")
    else:
        lines.append("Level-1 SkillGap assessment score: not taken yet")
    plan = j["plan"]
    lines.append(
        f"Learning plan: {plan['done']} of {plan['total']} steps done"
        + (f", average knowledge check {plan['averageQuiz']}%" if plan["averageQuiz"] is not None else "")
        if plan["total"] else "Learning plan: none assigned"
    )
    if j["postAssessment"]:
        lines.append(f"Post-training assessment: {j['postAssessment']['status'].replace('_', ' ')}")
    return lines


def course_lines(gaps: list[dict[str, Any]], limit: int = 5) -> list[str]:
    """For each of the first `limit` gaps, the catalogue course that teaches it - or
    that there is none."""
    courses, skills = catalog.get_courses(), catalog.get_skills()
    lines = []
    for gap in gaps[:limit]:
        found = courses_for(gap["skillId"], gap["skillName"], courses, skills)
        lines.append(
            f"{gap['skillName']}: " + (
                "; ".join(f"{c['title']} ({c['provider']}, {c['duration']})" for c in found[:2])
                if found else "no course in the catalogue yet"
            )
        )
    return lines
