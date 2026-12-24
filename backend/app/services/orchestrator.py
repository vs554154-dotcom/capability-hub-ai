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
    * the client resume only when its three checks pass (talent.resume_eligibility);
    * the client interview (passed or not), as the client tells it, only after that, and
      before the client's decision;
    * the client's decision (started on the project, or not selected) only after the
      resume, and never "started" after an interview recorded as not passed.
A reason that sets a rule aside is kept with the run. Agents still check that their
own inputs make sense.

Every agent action goes through `run`, which records it in agent_runs: which agent,
about whom and which project, who started it, how it ended (succeeded, refused or
failed), how many model answers it asked for and got, whether it fell back to its
answer from records, and a short summary of what went in and what came out.

It also moves cases on by itself (see "Moving cases on" below): when a case reaches a
point where the next step needs no decision - a track to draft, a post-training check to
draft, a person to tell - the orchestrator takes it, once, in the background. Decisions
that affect a person (giving the track, signing off, the resume) still wait for one.

Before an agent's output is kept or passed on, `run` hands it to the verifier
(services/verifier.py), which checks it against the records: it passes, or something
unsupported is taken off (fixed), or a person must look (needs review). The verdict and
every check are recorded with the run, and sent back with the output.
"""
from __future__ import annotations

import contextvars
import logging
import queue
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, TypeVar

from .. import ai, config, tracing
from ..database import transaction
from ..errors import DomainError, Forbidden, Invalid, NeedsOverride, NotFound
from ..numeric import js_round
from ..repositories import (
    agent_runs, assessments, case_steps, catalog, demands, evidence, reminders, skillgap as stored,
    user_skills, users,
)
from ..repositories._common import iso
from . import (
    copilot, deployment, flow, instances, interviews, jobs, journey, learning, second_opinion, skillgap, speaking_pace,
    talent, verifier,
)
from .verifier import Verification

logger = logging.getLogger("cybridge.orchestrator")
T = TypeVar("T")

DEMAND, SKILLGAP, CONCIERGE, GROW, ANALYTICS, FLOW = (
    "Demand-to-Deployment", "SkillGap-to-Growth", "Learning Concierge", "Manager GROW Coach",
    "Capability Analytics", "Orchestrator",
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
    Agent("interview_reader", "Interview feedback reader", DEMAND, "ai",
          "Reads a client's e-mail about an interview into the interview form, for a person to check and save."),
    Agent("client_interview", "Client interview", DEMAND, "decision",
          "The client interview, as the client tells it: passed or not, on which day, what they said and found weak."),
    Agent("client_decision", "Client decision", DEMAND, "decision",
          "The client's decision once it has the resume: started on the project (on which day), or not selected."),
    Agent("next_step", "Next step", FLOW, "rules",
          "Moves a case on by itself: drafts what comes next and tells the person what happens now."),
)}

# What the verifier checks on each agent's output. An agent not listed is not checked:
# a person's decision, or the orchestrator's own notices.
CHECKS: dict[str, str] = {
    "jd_reader": "Every skill read is named in the job description; experience is a sensible range; the interview date is ahead.",
    "matcher": "Every score follows its formula and the ranking is in order; strong matches that miss a required skill are marked.",
    "handoff": "The levels at handoff are saved for every required skill the catalogue knows.",
    "assessment_builder": "No answer key reaches the browser; the questions are well formed, cover every skill assessed, and do not give the answer away by length.",
    "answer_grader": "The grade fits the answer: its length, and how much of the marking guide it covers.",
    "assessment_scorer": "The overall score follows from its parts; a gap already proven is taken off; grades marked for a second look are counted.",
    "track_builder": "Every step works on a gap, every course is in the catalogue, and the track ends before the interview.",
    "track_assigner": "Every step works on a gap, every course is in the catalogue, and the track ends before the interview.",
    "post_training_check": "The readiness figures match the records, and the brief quotes only recorded figures.",
    "client_resume": "Every claim is a verified fact; a resume claiming more is replaced by the one built from the facts alone.",
    "interview_reader": "The result is said in the e-mail, in words it holds; every weak skill is named in it; the day is one "
                        "it gives and not ahead; the summary gives no figure or day the e-mail lacks.",
    **dict.fromkeys(
        ("skillgap_chat", "concierge_chat", "coach_chat", "analytics_chat", "manager_insight"),
        "Every percentage, score, date and person an AI-written answer names is in the records it was written "
        "from; anything else is shown to a person, and the answer is left as it is.",
    ),
}
# What a second model checks when SECOND_OPINION is on (services/second_opinion.py).
SECOND_CHECKS: dict[str, str] = {
    "assessment_builder": "it answers the AI-written questions itself; one it disagrees on is replaced from the question bank.",
    "skillgap_chat": "statements about people, figures and dates are checked against the records the answer was written from.",
    "concierge_chat": "statements about people, figures and dates are checked against the records the answer was written from.",
    "coach_chat": "statements about people, figures and dates are checked against the records the answer was written from.",
    "analytics_chat": "statements about people, figures and dates are checked against the records the answer was written from.",
    "manager_insight": "statements about people, figures and dates are checked against the records the answer was written from.",
}

CHAT = {"skill_gap": "skillgap_chat", "concierge": "concierge_chat", "coach": "coach_chat",
        "analytics": "analytics_chat"}

MIN_REASON = 10

# The stages, the order rules that hold them and the hard stop belong to the case graph
# (services/flow.py, LangGraph); they are named here too, for the actions below.
STAGES, STAGE_LABEL = flow.STAGES, flow.STAGE_LABEL
REVIEWED_BEFORE, STAGE_NEXT, STEP_HELD_BY = flow.REVIEWED_BEFORE, flow.STAGE_NEXT, flow.STEP_HELD_BY
held_by = flow.held_by


class ReviewFirst(DomainError):
    """A step builds on an output marked needs review that no person has checked."""
    status_code = 409

    def __init__(self, then: str, held: list[dict[str, Any]]) -> None:
        names = sorted({AGENTS[r["agent"]].label if r["agent"] in AGENTS else r["agent"] for r in held})
        super().__init__(
            f"Not yet: the verifier marked the {', '.join(names)} on this case Needs review, and nobody has "
            f"checked it. A manager, L&D or a leader marks it checked on the Workflow page; then {then}.")
        self.extra = {"needsReview": [r["id"] for r in held]}


def _hold(user_id: str, demand_id: str | None, step: str, then: str) -> None:
    if demand_id:
        held = held_by(_case(user_id, demand_id), step)
        if held:
            raise ReviewFirst(then, held)


STOPPED_BY_PERSON = "Stopped by the person who started it, before its answer was used."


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
    verify: Callable[[T], tuple[T, Verification | None]] | None = None,
) -> T:
    """Do one agent's work, have the verifier check it, and record how it went. The
    work's own answer or error is passed on, changed only by a verifier's fix; a dict
    answer carries the verification. Recording never stops the work."""
    started = _now()
    record = {
        "agent": agent, "userId": user_id, "demandId": demand_id,
        "triggeredBy": actor["id"] if actor else None, "overrideReason": override,
        "input": inputs or {}, "startedAt": started,
    }
    known = AGENTS.get(agent)
    # In Langfuse (tracing.py), when it is on: the run, its model requests and the verdict.
    with tracing.agent_run(name=known.label if known else agent, agent=agent, group=known.group if known else None,
                           kind=known.kind if known else None, actor_id=record["triggeredBy"], user_id=user_id,
                           demand_id=demand_id, inputs=inputs) as trace:
        record["traceId"], record["traceObservationId"] = trace.trace_id, trace.observation_id
        return _work_and_record(agent, record, trace, work, summary, verify)


def _work_and_record(agent: str, record: dict[str, Any], trace: tracing.Run, work: Callable[[], T],
                     summary: Callable[[T], dict[str, Any]] | None,
                     verify: Callable[[T], tuple[T, Verification | None]] | None) -> T:
    with ai.counting() as tally:
        try:
            result = work()
        except ai.Stop:
            _store(record, tally, "cancelled", message=STOPPED_BY_PERSON, trace=trace)
            raise
        except DomainError as refused:
            _store(record, tally, "refused", message=refused.message, trace=trace)
            raise
        except Exception as error:
            _store(record, tally, "failed", message=f"Unexpected error ({type(error).__name__}).", trace=trace)
            raise
        fell_back = tally.calls > tally.answered or (isinstance(result, dict) and bool(result.get("_fallback")))
        checked: Verification | None = None
        if verify:
            if agent in CHECKS:
                jobs.say("Checking it against the records")
            # Inside the count: a second opinion's model request belongs to this run.
            try:
                result, checked = verify(result)
            except ai.Stop:
                _store(record, tally, "cancelled", message=STOPPED_BY_PERSON, trace=trace)
                raise
            except Exception:                               # a check that breaks must not cost the answer
                logger.exception("The verifier could not check a %s run.", agent)
                checked = Verification()
                checked.add("The checks ran", verifier.REVIEW, "The verifier could not run its checks on this output.")
    output: dict[str, Any] = {}
    if summary:
        try:
            output = summary(result)
        except Exception:                                   # a summary must never cost the answer
            logger.exception("Could not summarise a %s run.", agent)
    _store(record, tally, "succeeded", fallback=fell_back, output=output, verification=checked, trace=trace)
    if checked is not None and isinstance(result, dict):
        result = {**result, "verification": checked.public()}
    return result


def _store(record: dict[str, Any], tally: ai.Tally, status: str, *, fallback: bool = False,
           output: dict[str, Any] | None = None, message: str | None = None,
           verification: Verification | None = None, trace: tracing.Run = tracing.NOT_TRACED) -> None:
    trace.end(status=status, output=output, message=message, verdict=verification.verdict if verification else None,
              checks=verification.public()["checks"] if verification else [], ai_calls=tally.calls,
              ai_answered=tally.answered, fallback=fallback, override=record.get("overrideReason"))
    try:
        # A run about someone or something that does not exist is still recorded, without the link.
        if record["userId"] and not users.get_user_by_id(record["userId"]):
            record = {**record, "input": {**record["input"], "userId": record["userId"]}, "userId": None}
        agent_runs.record({
            **record, "status": status, "finishedAt": _now(), "aiCalls": tally.calls,
            "aiAnswered": tally.answered, "usedFallback": fallback, "output": output or {}, "message": message,
            "verdict": verification.verdict if verification else None,
            "checks": verification.public()["checks"] if verification else [],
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
        verify=lambda r: verifier.jd_reading(r, text, catalog.get_skills()),
    )


def match(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    def summary(r: dict[str, Any]) -> dict[str, Any]:
        scores = [m["overallMatchPct"] for m in r["matches"]]
        return {"ranked": len(scores), "best": max(scores, default=None),
                "strong": sum(s >= 80 for s in scores)}
    return run("matcher", actor, lambda: talent.match_candidates(talent.resolve_demand(body)),
               demand_id=body.get("demandId") or None, summary=summary, verify=verifier.matching)


def hand_off(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Opens the case. Telling the person is the orchestrator's next step (handoff_notice),
    taken once, not the handoff agent's."""
    made = run(
        "handoff", actor,
        lambda: talent.handoff(body["employeeId"], body.get("demandId"),
                               body.get("missingSkills") or [], body.get("clientInterviewDate")),
        user_id=body["employeeId"], demand_id=body.get("demandId") or None,
        summary=lambda r: {"missingSkills": len(r["missingSkills"]), "interviewPassed": r["interviewPassed"]},
        verify=lambda r: (r, _handoff_check(body["employeeId"], body.get("demandId"))),
    )
    if body.get("demandId"):
        nudge(body["employeeId"], body["demandId"])
    else:
        # No project, so no case to move on: told straight away.
        try:
            person = users.get_user_by_id(body["employeeId"])
            if person:
                _handoff_notice(person, {}, made["missingSkills"], made["clientInterviewDate"])
        except Exception:
            logger.exception("Could not tell %s of their handoff.", body["employeeId"])
    return made


HANDOFF_AT_ONCE = 25


def hand_off_many(actor: dict[str, Any], demand_id: str, employee_ids: list[str]) -> dict[str, Any]:
    """Several candidates handed off to one project in one go - each its own handoff run,
    with its check - and the results put together: who was handed off, who already was,
    who was not and why, and which skills the group is missing, by how many people. One
    already handed off to this project is not handed off again (nor told twice)."""
    if not demands.get_project_demand_by_id(demand_id):
        raise NotFound("Project Demand not found.")
    results: list[dict[str, Any]] = []
    for employee_id in employee_ids:
        person = users.get_user_by_id(employee_id)
        name = person["name"] if person else employee_id
        if person and person["role"] == "employee" and _case(employee_id, demand_id)["handedOff"]:
            results.append({"employeeId": employee_id, "name": name, "status": "already",
                            "message": "Already handed off to this project."})
            continue
        try:
            made = hand_off(actor, {"employeeId": employee_id, "demandId": demand_id})
        except DomainError as refused:
            results.append({"employeeId": employee_id, "name": name, "status": "refused", "message": refused.message})
            continue
        results.append({"employeeId": employee_id, "name": name, "status": "handed_off",
                        "missingSkills": made["missingSkills"], "verification": made.get("verification")})
    missing = Counter(s for r in results if r["status"] == "handed_off" for s in r["missingSkills"])
    count = lambda status: sum(r["status"] == status for r in results)  # noqa: E731
    return {
        "success": True, "demandId": demand_id, "results": results,
        "handedOff": count("handed_off"), "already": count("already"), "refused": count("refused"),
        "missingSkills": [{"skill": s, "people": n} for s, n in missing.most_common()],
    }


def _handoff_check(user_id: str, demand_id: str | None) -> Verification:
    v = Verification()
    demand = demands.get_project_demand_by_id(demand_id) if demand_id else None
    if not demand:
        v.add("The levels at handoff are saved", verifier.PASS, "No project: nothing to save.")
        return v
    skills = catalog.get_skills()
    wanted = {s["id"]: s["name"] for n in demand["requiredSkills"] for s in [verifier.find_skill(n, skills)] if s}
    saved = {b["skillId"] for b in assessments.get_baselines(user_id, demand_id)}
    missing = [name for sid, name in wanted.items() if sid not in saved]
    v.add("The levels at handoff are saved", verifier.REVIEW if missing else verifier.PASS,
          f"No level saved for: {', '.join(missing)}." if missing else f"{len(wanted)} required skills.")
    return v


def start_assessment(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    demand_id = body.get("demandId") if body.get("assessmentMode") != skillgap.SELF else None

    def work() -> dict[str, Any]:
        if demand_id and demands.get_project_demand_by_id(demand_id):
            if not _case(user["id"], demand_id)["handedOff"]:
                raise Invalid("You have not been handed off to this project.")
            _hold(user["id"], demand_id, "assessment", "the Level-1 assessment can be taken")
        return skillgap.start(user, body)

    return run(
        "assessment_builder", user, work, user_id=user["id"], demand_id=demand_id or None,
        inputs={"mode": body.get("assessmentMode") or skillgap.PROJECT},
        summary=lambda a: {"multipleChoice": len(a["mcqs"]), "spoken": len(a["videoQuestions"]),
                           "practical": bool(a.get("practicalExercise"))},
        verify=lambda a: _verify_assessment(user, a),
    )


def _verify_assessment(user: dict[str, Any], public: dict[str, Any]) -> tuple[dict[str, Any], Verification]:
    """The rules, then - when it is on and the model wrote the questions - a second model's
    answers to them. A question whose key the two disagree on is replaced from the question
    bank before anyone answers it."""
    content = stored.get(public["id"])["content"]
    checked = verifier.assessment_built(public, content)
    if not (content.get("fromModel") and second_opinion.enabled()):
        return public, checked
    name = "A second model agrees with every answer key"
    answers = second_opinion.answer_keys(content["mcqs"])
    if answers is None:
        checked.add(name, verifier.PASS, "The second model did not answer this time, so the keys were not checked again.")
        return public, checked
    doubtful = [q["id"] for q, a in zip(content["mcqs"], answers) if a != q["correctIndex"]]
    if not doubtful:
        checked.add(name, verifier.PASS, f"It answered all {len(answers)} questions the same way.")
        return public, checked
    content, replaced, kept = skillgap.replace_questions(content, doubtful, user["id"])
    with transaction():
        stored.save_content(public["id"], content)
    public = {**skillgap.public_view(public["id"], content), **{k: v for k, v in public.items() if k == "_fallback"}}
    if replaced:
        checked.add(name, verifier.FIXED,
                    f"Replaced from the question bank, before anyone answered them: {len(replaced)} question(s) whose "
                    f"answer the second model disagreed with ({', '.join(sorted(set(replaced)))}).")
    if kept:
        checked.add("Every doubtful question could be replaced", verifier.REVIEW,
                    f"No question-bank question to replace {len(kept)} on {', '.join(sorted(set(kept)))}: a person "
                    "should check their answer key.")
    return public, checked


def _assessment_demand(assessment_id: Any) -> str | None:
    found = stored.get(str(assessment_id or ""))
    return found.get("demandId") if found else None


def _rubrics(assessment_id: Any, question_id: Any) -> list[str]:
    found = stored.get(str(assessment_id or ""))
    if not found:
        return []
    content = found["content"]
    if question_id == "practical" and content.get("practicalExercise"):
        return content["practicalExercise"].get("evaluationRubrics") or []
    return next((q.get("keyRubrics") or [] for q in content["videoQuestions"] if q["id"] == question_id), [])


def grade_answer(
    user: dict[str, Any], body: dict[str, Any], answer: str, speech: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Grade one answer. `speech` is the browser's measure of a spoken one (checked by
    `speaking_pace.read`): its pace is kept beside the grade, and never changes it."""
    stored_question = bool(body.get("assessmentId"))
    if stored_question:
        work = lambda: skillgap.evaluate_for(user, body["assessmentId"], body.get("questionId"), answer, speech)  # noqa: E731
        demand_id, inputs = _assessment_demand(body["assessmentId"]), {"questionId": body.get("questionId")}
        rubrics = _rubrics(body["assessmentId"], body.get("questionId"))
    else:
        work, demand_id, inputs = (lambda: speaking_pace.with_pace(skillgap.evaluate_answer(body), speech)), None, {"practice": True}
        rubrics = [str(r) for r in body.get("keyRubrics") or [] if isinstance(r, str)][:6]

    def verify(evaluation: dict[str, Any]) -> tuple[dict[str, Any], Verification]:
        checked, verification = verifier.answer_graded(evaluation, answer, rubrics)
        if stored_question and checked.get("needsReview"):
            # Kept with the answer, so the result and the manager see it; the score stays.
            with skillgap.EVALUATIONS_LOCK, transaction():
                current = stored.get(body["assessmentId"])
                question = body.get("questionId")
                if current and question in current["evaluations"]:
                    stored.save_evaluations(current["id"], {**current["evaluations"], question: checked})
        return checked, verification

    return run(
        "answer_grader", user, work, user_id=user["id"], demand_id=demand_id, inputs=inputs,
        summary=lambda e: {"score": e.get("overallScore"), "provisional": bool(e.get("_fallback"))},
        verify=verify,
    )


GRADE_AT_ONCE = 4          # answers graded side by side in one request


def _distinct(items: list[Any], limit: int) -> list[str]:
    seen: dict[str, str] = {}
    for item in items:
        if isinstance(item, str) and item.strip() and item.strip().lower() not in seen:
            seen[item.strip().lower()] = item.strip()
    return list(seen.values())[:limit]


def grade_answers(user: dict[str, Any], assessment_id: str, answers: list[dict[str, Any]]) -> dict[str, Any]:
    """Several answers to one assessment graded side by side - each its own answer_grader
    run, checked by the verifier as usual - and put together: how many were graded, the
    average of the grades that count (a provisional one, written without the model, never
    does), and the strengths and missing concepts they name. An answer that cannot be
    graded is reported with its question; the others stand."""
    total = len(answers)
    jobs.say(f"Grading {total} answers at once")
    done, lock = 0, threading.Lock()

    def one(answer: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str | None]:
        nonlocal done
        question = answer["questionId"]
        try:
            graded = grade_answer(user, {"assessmentId": assessment_id, "questionId": question},
                                  answer["candidateAnswer"], answer.get("speech"))
            return question, graded, None
        except DomainError as refused:
            return question, None, refused.message
        except Exception:
            logger.exception("Could not grade the answer to %s.", question)
            return question, None, "Something went wrong grading this answer."
        finally:
            with lock:
                done += 1
                now_done = done
            jobs.say(f"{now_done} of {total} answers graded")

    with ThreadPoolExecutor(max_workers=min(GRADE_AT_ONCE, total), thread_name_prefix="grading") as pool:
        # Each in a copy of this context: a background job's progress and its stop reach every answer.
        futures = [pool.submit(contextvars.copy_context().run, one, a) for a in answers]
        results = [f.result() for f in futures]
    evaluations = {q: e for q, e, _ in results if e is not None}
    errors = {q: why for q, _, why in results if why}
    counted = [e["overallScore"] for e in evaluations.values()
               if not e.get("_fallback") and isinstance(e.get("overallScore"), (int, float))]
    return {"success": True, "evaluations": evaluations, "errors": errors, "combined": {
        "graded": len(evaluations), "notGraded": len(errors),
        "averageScore": js_round(sum(counted) / len(counted)) if counted else None,
        "counted": len(counted),
        "provisional": sum(bool(e.get("_fallback")) for e in evaluations.values()),
        "toReview": sum(bool(e.get("needsReview")) for e in evaluations.values()),
        "strengths": _distinct([s for e in evaluations.values() for s in e.get("strengths") or []], 6),
        "missingConcepts": _distinct([s for e in evaluations.values() for s in e.get("missingConcepts") or []], 8),
    }}


def finish_assessment(user: dict[str, Any], assessment_id: Any, will: Any) -> dict[str, Any]:
    def verify(a: dict[str, Any]) -> tuple[dict[str, Any], Verification]:
        with transaction():
            held = {s["skillId"]: s["currentLevel"] for s in user_skills.get_user_skills(user["id"])}
            proven = {e["skillId"] for e in evidence.get_for_user(user["id"]) if e["status"] == "approved"}
            evaluations = stored.get(a["id"])["evaluations"]
            result, verification = verifier.assessment_result(a["result"], evaluations, held, proven)
            if result != a["result"]:
                stored.save_result(a["id"], result)
        return {**a, "result": result}, verification

    demand_id = _assessment_demand(assessment_id)
    finished = run(
        "assessment_scorer", user, lambda: skillgap.finish(user, assessment_id, will),
        user_id=user["id"], demand_id=demand_id,
        summary=lambda a: {"overallScore": (a.get("result") or {}).get("overallScore"),
                           "gaps": len((a.get("result") or {}).get("gaps") or [])},
        verify=verify,
    )
    if demand_id:
        nudge(user["id"], demand_id)
    return finished


def _interview(demand_id: str | None) -> str | None:
    demand = demands.get_project_demand_by_id(demand_id) if demand_id else None
    return (demand or {}).get("clientInterviewDate")


def _course_titles() -> set[str]:
    return {c["title"] for c in catalog.get_courses()}


def suggest_track(actor: dict[str, Any], user_id: str, demand_id: str | None, fmt: Any) -> dict[str, Any]:
    return run(
        "track_builder", actor, lambda: learning.suggest_track(user_id, demand_id, fmt),
        user_id=user_id, demand_id=demand_id,
        summary=lambda t: {"steps": len(t["steps"]), "gaps": len(t["gaps"]), "deadline": t["suggestedDeadline"]},
        verify=lambda t: (t, verifier.learning_track(
            t["steps"], [g["skillName"] for g in t["gaps"]], _course_titles(),
            _interview(demand_id), t["suggestedDeadline"])),
    )


def _gap_names(user_id: str, demand_id: str | None) -> list[str]:
    """What a track may work on: the person's gaps, and the project's required skills."""
    with transaction():
        person = users.get_user_by_id(user_id)
        if not person:
            return []
        names = [g["skillName"] for g in journey.journey(person)["gaps"]]
        demand = demands.get_project_demand_by_id(demand_id) if demand_id else None
        if demand:
            names += [r["skillName"] for r in talent.requirements_for(person, demand)]
    return names


def assign_track(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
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
            _hold(user_id, demand_id, "track", "a learning track can be given")
        except DomainError as refusal:
            _refused("track_assigner", actor, user_id, demand_id, refusal)
            raise
    return run(
        "track_assigner", actor,
        lambda: {"plan": learning.assign_track(user_id, body["targetDeadline"], body.get("deadlineType") or "client_interview",
                                               body["steps"], demand_id, actor)},
        user_id=user_id, demand_id=demand_id, override=reason,
        inputs={"steps": len(body["steps"]), "deadline": str(body["targetDeadline"])[:10]},
        summary=lambda r: {"steps": len(r["plan"])},
        verify=lambda r: (r, verifier.learning_track(
            [s for s in r["plan"] if s.get("demandId") == demand_id] if demand_id else r["plan"],
            _gap_names(user_id, demand_id), _course_titles(), _interview(demand_id), str(body["targetDeadline"]))),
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
                _hold(employee_id, project, "post_check", "the post-training check can run")
            except DomainError as refusal:
                _refused("post_training_check", actor, employee_id, project, refusal)
                raise
    def verify(r: dict[str, Any]) -> tuple[dict[str, Any], Verification]:
        demand = demands.get_project_demand_by_id(demand_id) if demand_id else None
        with transaction():
            recomputed = talent.project_readiness(person, demand) if person and demand else None
        return r, verifier.post_check(r, recomputed)

    return run(
        "post_training_check", actor,
        lambda: copilot.post_assessment(employee_id, demand_id, actor["id"] if actor else (person or {}).get("managerId")),
        user_id=employee_id, demand_id=demand_id, override=reason,
        summary=lambda r: {"readinessNow": (r.get("readiness") or {}).get("now"),
                           "readinessAtHandoff": (r.get("readiness") or {}).get("atHandoff")},
        verify=verify,
    )


def sign_off(actor: dict[str, Any], assessment_id: str, decision: str) -> dict[str, Any]:
    existing = assessments.get_post_assessment(assessment_id) or {}
    if existing.get("demandId"):
        try:
            _hold(existing["employeeId"], existing["demandId"], "sign_off", "it can be signed off")
        except DomainError as refusal:
            _refused("sign_off", actor, existing["employeeId"], existing["demandId"], refusal)
            raise
    signed = run(
        "sign_off", actor, lambda: copilot.sign_off_assessment(assessment_id, actor["id"], decision),
        user_id=existing.get("employeeId"), demand_id=existing.get("demandId"),
        summary=lambda a: {"decision": a["status"]},
    )
    if existing.get("demandId"):
        nudge(existing["employeeId"], existing["demandId"])
    return signed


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
        _hold(employee["id"], demand_id, "resume", "the client resume can be made")
        return {"resume": talent.client_resume(employee, demand_id, eligibility), "eligibility": eligibility}

    def verify(r: dict[str, Any]) -> tuple[dict[str, Any], Verification]:
        facts = talent.resume_facts(employee, demand_id, r["eligibility"])
        text, verification = verifier.client_resume(
            r["resume"], facts, catalog.get_skills(), talent.facts_only_resume(facts))
        return {**r, "resume": text}, verification

    return run("client_resume", actor, work, user_id=employee["id"], demand_id=demand_id,
               summary=lambda r: {"characters": len(r["resume"])}, verify=verify)


def record_decision(actor: dict[str, Any], user_id: str, demand_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Rule: the client's decision only once the client resume can be made (its three
    checks pass) and nothing it builds on waits for a person's check. No reason sets this
    aside: a client cannot have decided on a resume it could not have had."""
    def work() -> dict[str, Any]:
        if user_id == actor["id"]:
            raise Forbidden("Someone else records the client's decision on your own case.")
        with transaction():
            progress = journey.case_progress(user_id, demand_id)
        if not progress["handedOff"]:
            raise NotFound("No such case: this person has not been handed off to this project.")
        if not progress["eligible"]:
            raise Invalid("Not yet: the client's decision comes after the client resume, once its three checks pass.")
        _hold(user_id, demand_id, "decision", "the client's decision can be recorded")
        decision = deployment.record(user_id, demand_id, actor["id"], body, progress)
        return {"decision": decision, **deployment.times({**progress, "decision": decision})}

    return run("client_decision", actor, work, user_id=user_id, demand_id=demand_id,
               summary=lambda r: {"outcome": r["decision"]["outcome"],
                                  "timeToDeploymentDays": r["timeToDeploymentDays"]})


def _open_case(actor: dict[str, Any], user_id: str, demand_id: str, what: str) -> dict[str, Any]:
    """The case's progress, for a step a person takes on it: never on their own case, and
    only once the person has been handed off to the project."""
    if user_id == actor["id"]:
        raise Forbidden(f"Someone else records {what} on your own case.")
    with transaction():
        progress = journey.case_progress(user_id, demand_id)
    if not progress["handedOff"]:
        raise NotFound("No such case: this person has not been handed off to this project.")
    return progress


def read_interview_feedback(actor: dict[str, Any], user_id: str, demand_id: str, text: str) -> dict[str, Any]:
    """Read the client's e-mail about the interview into the form. Nothing is kept but the
    run: the person checks the reading, changes what they need, and saves it with
    `record_interview`, which may name this run as where the entry started."""
    def work() -> dict[str, Any]:
        _open_case(actor, user_id, demand_id, "the client interview")
        return interviews.read_feedback(text)

    reading = run(
        "interview_reader", actor, work, user_id=user_id, demand_id=demand_id,
        inputs={"characters": len(text)},
        summary=lambda r: {"outcome": r["outcome"], "heldOn": bool(r["heldOn"]), "weakSkills": len(r["weakSkills"])},
        verify=lambda r: verifier.interview_reading(r, text, catalog.get_skills(), interviews.today()),
    )
    mine = next((r for r in agent_runs.for_case(user_id, demand_id)
                 if r["agent"] == "interview_reader" and r["status"] == "succeeded"
                 and r.get("triggeredBy") == actor["id"]), None)
    return {**reading, "runId": mine["id"] if mine else None}


def record_interview(actor: dict[str, Any], user_id: str, demand_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Rule: the client interview only once the client resume can be made (its three
    checks pass), before the client's decision, and when nothing it builds on waits for a
    person's check. A reading it names must be of this case."""
    def work() -> dict[str, Any]:
        progress = _open_case(actor, user_id, demand_id, "the client interview")
        if not progress["eligible"]:
            raise Invalid("Not yet: the client interview comes after the client resume, once its three checks pass.")
        if progress.get("decision"):
            raise Invalid("The client's decision on this case is already recorded: the interview comes before it.")
        _hold(user_id, demand_id, "interview", "the client interview can be recorded")
        read_run_id = body.get("readRunId") or None
        if read_run_id is not None:
            reading = agent_runs.get(read_run_id) if isinstance(read_run_id, str) else None
            if not reading or reading["agent"] != "interview_reader" or reading["status"] != "succeeded" \
                    or reading.get("userId") != user_id or reading.get("demandId") != demand_id:
                raise Invalid("That reading of an e-mail is not one of this case.")
        return {"interview": interviews.record(user_id, demand_id, actor["id"], body, progress, read_run_id)}

    kept = run("client_interview", actor, work, user_id=user_id, demand_id=demand_id,
               summary=lambda r: {"outcome": r["interview"]["outcome"],
                                  "weakSkills": len(r["interview"]["weakSkills"]),
                                  "fromReading": bool(r["interview"].get("readRunId"))})
    nudge(user_id, demand_id)                       # what the client found weak: client_feedback
    return kept


def _verify_chat(field: str) -> Callable[[dict[str, Any]], tuple[dict[str, Any], Verification | None]]:
    """A chat answer the model wrote, checked against the records it was given: by rules
    (its figures, dates and names), and - when the second opinion is on - by a second
    model. An answer written from records alone, without the model, needs neither."""
    def verify(result: dict[str, Any]) -> tuple[dict[str, Any], Verification | None]:
        tally = ai.current_tally()
        given = tally.answered_with[-1] if tally and tally.answered_with else None
        if not given:
            return result, None
        records = f"{given['system']}\n\n{given['prompt']}"
        people = [u["name"] for u in users.get_users() if len((u.get("name") or "").split()) >= 2]
        checked = verifier.chat_answer(result[field] or "", records, people)
        if not second_opinion.enabled():
            return result, checked
        found = second_opinion.unsupported_statements(result[field], records)
        if found is None:
            checked.add("Its statements are in the records", verifier.PASS,
                        "The second model did not answer this time, so the answer was not checked again.")
        elif found:
            checked.add("Its statements are in the records", verifier.REVIEW,
                        "Not in the records it was given: " + "; ".join(f"\u201c{s}\u201d" for s in found) + ".")
        else:
            checked.add("Its statements are in the records", verifier.PASS,
                        "A second model found nothing the records do not hold.")
        return result, checked
    return verify


def ask_copilot(actor: dict[str, Any], subject_id: str, prompt: str, agent: Any, org_view: bool,
                skill_id: Any) -> dict[str, Any]:
    key = CHAT.get(agent, "concierge_chat")
    if agent == "coach" and org_view and subject_id == actor["id"]:
        work = lambda: {"response": copilot.coach_team(actor, prompt)}  # noqa: E731
    else:
        work = lambda: {"response": copilot.orchestrate(subject_id, prompt, agent, org_view, skill_id)}  # noqa: E731
    return run(key, actor, work, user_id=subject_id, inputs={"characters": len(prompt)},
               summary=lambda r: {"characters": len(r["response"] or "")}, verify=_verify_chat("response"))


def manager_insight(actor: dict[str, Any], employee_id: str) -> dict[str, Any]:
    return run("manager_insight", actor, lambda: {"insight": copilot.manager_insight(employee_id)}, user_id=employee_id,
               summary=lambda r: {"characters": len(r["insight"] or "")}, verify=_verify_chat("insight"))


# --------------------------------------------------------------------------- #
# Cases
# --------------------------------------------------------------------------- #

def stage_of(progress: dict[str, Any]) -> dict[str, Any]:
    """The case's stage, since when, who it waits for and what they should do next: the
    case graph's answer (services/flow.py), from progress already read."""
    state = flow.where(CASE_GRAPH, progress)
    return {"stage": state["stage"], "stageLabel": STAGE_LABEL[state["stage"]], "since": state["since"],
            "waitingFor": state["waiting_for"], "nextAction": state["next_action"], "held": state["held"]}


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
    auto = runs.get((user_id, demand_id), {})
    if state["held"]:
        pass                                            # the check comes first
    elif state["stage"] == "assessed" and auto.get("autoDraftAt"):
        state["nextAction"] = "Give a learning track: the orchestrator has drafted one"
    elif state["stage"] == "trained" and progress["pendingEvidence"]:
        state["nextAction"] = "Review the proof waiting; the post-training check is then drafted by itself"
    elif state["stage"] == "awaiting_signoff" and auto.get("autoCheckAt") and auto["autoCheckAt"] >= (state["since"] or ""):
        state["nextAction"] = "Sign off the post-training check the orchestrator drafted: cleared or not ready"
    manager = people.get(person.get("managerId") or "")
    notes = []
    if progress["pendingEvidence"] and state["stage"] in ("learning", "trained"):
        n = progress["pendingEvidence"]
        notes.append(f"{n} piece{'' if n == 1 else 's'} of proof waiting for the manager")
    interview = progress.get("interview")
    if interview:
        held = date.fromisoformat(interview["heldOn"])
        notes.append(f"Client interview {'passed' if interview['outcome'] == 'passed' else 'not passed'} "
                     f"on {held.day} {held.strftime('%b %Y')}")
    elif talent.has_passed(demand.get("clientInterviewDate")) and state["waitingFor"] != "nobody":
        notes.append("The interview date has passed")
    tally = runs.get((user_id, demand_id), {})
    if tally.get("toReview"):
        n = tally["toReview"]
        notes.append(f"{n} verifier check{'' if n == 1 else 's'} for a person to look at")
    return {
        "userId": user_id, "name": person["name"], "title": person["title"], "avatar": person["avatar"],
        "managerId": person.get("managerId"), "managerName": manager["name"] if manager else None,
        "demandId": demand_id, "projectName": demand["projectName"], "customerName": demand["customerName"],
        "interviewDate": demand.get("clientInterviewDate"),
        **state,
        "waitingName": (person["name"] if state["waitingFor"] == "employee" else None if state["waitingFor"] == "nobody"
                        else manager["name"] if manager else None),
        "daysInStage": _days_since(state["since"]),
        "notes": notes,
        "interview": interview,
        "decision": progress.get("decision"),
        **deployment.times(progress),
        "runs": tally.get("runs", 0), "problems": tally.get("problems") or 0, "lastRunAt": tally.get("lastRunAt"),
        "toReview": tally.get("toReview") or 0,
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


def flow_map() -> dict[str, Any]:
    """The case graph as LangGraph holds it: its stages, the paths between them, the steps
    the orchestrator takes by itself, and the graph drawn in Mermaid."""
    graph = CASE_GRAPH.get_graph()
    return {
        "stages": [{"key": k, "label": label} for k, label in STAGES],
        "paths": [[e.source, e.target] for e in graph.edges if e.source in STAGE_LABEL and e.target in STAGE_LABEL],
        "steps": [{"step": s, "label": STEP_LABEL[s]} for s in STEPS],
        "mermaid": graph.draw_mermaid(),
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
        steps_taken = case_steps.for_case(user_id, demand_id)

    def first(agent: str) -> str | None:
        times = [r["startedAt"] for r in runs if r["agent"] == agent and r["status"] == "succeeded"]
        return min(times) if times else None

    check = progress["check"] or {}
    steps = [
        # The day the two times count from: the first capture, which no later one moves.
        ("Handed off", progress["handedOffAt"], True),
        ("Level-1 assessment taken", progress["assessedAt"], progress["assessedAt"] is not None),
        ("Learning track given", first("track_assigner") or (progress["lastCapturedAt"] if progress["steps"] else None),
         progress["steps"] > 0),
        ("Learning track finished", progress["trainedAt"], progress["trained"]),
        ("Post-training check", check.get("createdAt"), bool(check)),
        ("Signed off" + (f": {check['status'].replace('_', ' ')}" if check.get("signedOffAt") else ""),
         check.get("signedOffAt"), bool(check.get("signedOffAt"))),
        # Ready once the last of its dated checks held: the sign-off, or the track if it ended later.
        ("Client resume ready", max(filter(None, (check.get("signedOffAt"), progress["trainedAt"])), default=None)
         if progress["eligible"] else None, progress["eligible"]),
        ("Client resume made", progress.get("resumeAt"), bool(progress.get("resumeAt"))),
    ]
    interview = progress.get("interview") or {}
    if interview:
        steps.append((f"Client interview: {'passed' if interview['outcome'] == 'passed' else 'not passed'}",
                      interview.get("heldOn"), True))
    decision = progress.get("decision") or {}
    if not interview and not decision:
        steps.append(("Client interview", None, False))
    if decision.get("outcome") == "started":
        steps.append(("Started on the project", decision.get("startedOn"), True))
    elif decision.get("outcome") == "not_selected":
        steps.append(("Not selected by the client", decision.get("recordedAt"), True))
    else:
        steps.append(("Client decision", None, False))
    return {
        "case": row,
        "timeline": [{"label": label, "at": at, "reached": reached} for label, at, reached in steps],
        "times": deployment.times(progress),
        "interview": progress.get("interview"),
        "decision": progress.get("decision"),
        "reasons": progress["reasons"],
        "overrides": [
            {"agent": AGENTS[r["agent"]].label if r["agent"] in AGENTS else r["agent"], "reason": r["overrideReason"],
             "by": r.get("triggeredByName"), "at": r["startedAt"]}
            for r in runs if r.get("overrideReason")
        ],
        "runs": [_public_run(r) for r in runs],
        "steps": [_public_step(st) for st in steps_taken],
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
        "verdict": r.get("verdict"), "checks": r.get("checks") or [],
        "reviewedAt": r.get("reviewedAt"), "reviewedBy": r.get("reviewedByName"), "reviewNote": r.get("reviewNote"),
        "traceUrl": tracing.trace_url(r.get("traceId")),
    }


def review_target(run_id: str) -> dict[str, Any]:
    found = agent_runs.get(run_id) if isinstance(run_id, str) else None
    if not found:
        raise NotFound("No such agent run.")
    return found


def mark_reviewed(actor: dict[str, Any], run_id: str, note: Any) -> dict[str, Any]:
    """A person checked an output the verifier marked needs review, and says what they
    checked. The output is left as it is; the case moves on."""
    found = review_target(run_id)
    if found.get("verdict") != "needs_review":
        raise Invalid("Only an output marked Needs review is checked here.")
    if not found.get("reviewedAt"):
        text = note.strip() if isinstance(note, str) else ""
        if len(text) < MIN_REASON:
            raise Invalid(f"Say in at least {MIN_REASON} characters what you checked.")
        agent_runs.mark_reviewed(run_id, actor["id"], _now(), text[:1000])
        tracing.person_checked(found.get("traceId"), found.get("traceObservationId"), text[:1000])
        if found.get("userId") and found.get("demandId"):
            nudge(found["userId"], found["demandId"])
    return _public_run(review_target(run_id))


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
            "checks": CHECKS.get(agent.key),
            "secondOpinion": SECOND_CHECKS.get(agent.key),
            "verified": sum(r.get("verdict") == "passed" for r in mine),
            "fixed": sum(r.get("verdict") == "fixed" for r in mine),
            "toReview": sum(r.get("verdict") == "needs_review" and not r.get("reviewedAt") for r in mine),
        })
    problems = [
        {**_public_run(r), "about": names.get(r.get("userId") or "")}
        for r in recent if r["status"] not in ("succeeded", "cancelled")      # a stop is the person's choice
    ][:25]
    to_review = [
        {**_public_run(r), "about": names.get(r.get("userId") or "")}
        for r in recent if r.get("verdict") == "needs_review" and not r.get("reviewedAt")
    ][:25]
    with transaction():
        working = [_public_step(st) for st in case_steps.unfinished() if visible is None or st["userId"] in visible]
        working += jobs.under_way(visible)          # AI actions people started, in the background
    return {"days": days, "agents": listed, "problems": problems, "toReview": to_review, "working": working,
            "secondOpinion": {"on": second_opinion.enabled(), "model": config.SECOND_OPINION_MODEL},
            "tracing": tracing.status(),
            "groups": [DEMAND, SKILLGAP, CONCIERGE, GROW, ANALYTICS, FLOW]}


# --------------------------------------------------------------------------- #
# Moving cases on
# --------------------------------------------------------------------------- #
# When a case reaches a point where what comes next needs no decision, the orchestrator
# takes that step itself:
#     handed off      -> tell the person what the project needs that they lack, and what
#                        length of track fits (once per project: the handoff no longer does);
#     assessed        -> draft a learning track for the manager, and tell the person;
#     trained         -> draft the post-training check for the manager to sign off, and
#                        tell the person (only once no proof is waiting for review, so
#                        the check sees it); drafted again if proof is approved after it;
#     resume ready    -> tell the person they are cleared;
#     not ready       -> tell the person.
# Giving the track, signing off and the resume stay with a person.
#
# Each step is claimed in case_steps under the moment it became due, so it is taken once,
# by one worker, even when the sweep and an action nudge the same case together; a step
# that failed is tried again after a while, up to three times. The steps run on a
# background thread, so nobody waits for the model; the sweep looks over every case every
# ORCHESTRATOR_SWEEP_SECONDS for a step that is due, after a restart say.

STEP_LABEL = {
    "handoff_notice": "Tell the person they were handed off, and what is missing",
    "draft_track": "Draft a learning track for the manager",
    "post_check": "Draft the post-training check for the manager",
    "cleared_notice": "Tell the person they are cleared",
    "not_ready_notice": "Tell the person they are not ready yet",
    "client_feedback": "Draft a track on what the client found weak, and tell the person",
}


def _public_step(st: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": st["id"], "kind": "step", "step": st["step"], "label": STEP_LABEL.get(st["step"], st["step"]),
        "status": st["status"], "attempts": st["attempts"], "startedAt": st["startedAt"],
        "finishedAt": st.get("finishedAt"), "message": st.get("message"), "userId": st["userId"],
        "demandId": st["demandId"], "name": st.get("name"),
    }


def due_steps(progress: dict[str, Any]) -> list[tuple[str, str]]:
    """The steps due on a case, each with the moment it became due: the case graph's
    `settle` node, from progress already read."""
    return flow.where(CASE_GRAPH, progress)["due"]


def _tell(person: dict[str, Any], demand: dict[str, Any], step: str, title: str, message: str, *,
          kind: str = "workflow", about: str = "Employee") -> None:
    def work() -> dict[str, Any]:
        reminders.create_reminder(person["id"], about, kind, title, message)
        return {"told": person["name"], "about": STEP_LABEL[step]}
    run("next_step", None, work, user_id=person["id"], demand_id=demand.get("id"), inputs={"step": step},
        summary=lambda r: r)


def _handoff_notice(person: dict[str, Any], demand: dict[str, Any],
                    missing: list[str] | None = None, interview: str | None = None) -> None:
    """Tell a person they were handed off: which skills the project needs that they do not
    yet show, and what length of track fits the time to the interview. Shown in their
    inbox as a project handoff, carrying the project's name, so it is sent once."""
    if demand.get("id"):
        missing = [r["name"] for r in talent.requirements_for(person, demand) if not r["met"]]
        interview = demand.get("clientInterviewDate")
    missing = missing or []
    customer = demand.get("customerName") or "Client"
    gaps = f"Missing competencies: [{', '.join(missing)}]." if missing else "You meet every required skill."
    _tell(person, demand, "handoff_notice",
          f"{journey.HANDOFF_NOTICE}: Upskilling Required for {customer} Interview" if missing
          else f"{journey.HANDOFF_NOTICE}: Matched for {customer}",
          f"You have been matched for '{demand.get('projectName') or 'Project Demand'}'. {gaps} "
          f"{talent.handoff_timing(demand, interview)} Open the SkillGap agent to take your Level-1 "
          "assessment; your manager or L&D will assign your learning track.",
          kind="escalation", about=demand.get("projectName") or "Project Opportunity")


def _handed_off(person: dict[str, Any], demand: dict[str, Any]) -> None:
    _handoff_notice(person, demand)


def _draft_track(person: dict[str, Any], demand: dict[str, Any]) -> None:
    suggest_track(None, person["id"], demand["id"], "balanced")
    _tell(person, demand, "draft_track", f"Your Level-1 result for {demand['projectName']} is in",
          "Your manager or L&D will now give you a learning track; a draft built from your gaps is ready for them.")


def _draft_check(person: dict[str, Any], demand: dict[str, Any]) -> None:
    earlier = assessments.get_latest_post_assessment(person["id"], demand["id"])
    post_training_check(None, person["id"], demand["id"], None)
    if not earlier or earlier["status"] != "pending_signoff":       # a redraft is not news to them
        _tell(person, demand, "post_check", f"Learning track finished for {demand['projectName']}",
              "Your manager will now review your readiness for the project and sign it off.")


def _cleared(person: dict[str, Any], demand: dict[str, Any]) -> None:
    _tell(person, demand, "cleared_notice", f"Cleared for {demand['projectName']}",
          "Your manager signed you off as cleared. They can now prepare your client resume.")


def _not_ready(person: dict[str, Any], demand: dict[str, Any]) -> None:
    _tell(person, demand, "not_ready_notice", f"Not ready yet for {demand['projectName']}",
          "Your manager marked you not ready yet. They will agree with you what to learn next.")


def _client_feedback(person: dict[str, Any], demand: dict[str, Any]) -> None:
    """The client named skills it found weak: they are gaps now (journey.client_gaps), so
    draft a track on them for the manager and tell the person which they are."""
    weak = [g["skillName"] for g in journey.client_gaps(person["id"], demand["id"])]
    if not weak:                                    # shown since, or unknown to the catalogue
        return
    suggest_track(None, person["id"], demand["id"], "balanced")
    one = len(weak) == 1
    named = weak[0] if one else f"{', '.join(weak[:-1])} and {weak[-1]}"
    _tell(person, demand, "client_feedback", f"The client's feedback from your {demand['projectName']} interview",
          f"The client found {named} weak, so {'it is' if one else 'they are'} now among your gaps. A learning "
          f"track on {'it' if one else 'them'} is drafted for your manager or L&D to give you. When a manager "
          "approves your proof of a skill, it leaves your gaps.")


STEPS: dict[str, Callable[[dict[str, Any], dict[str, Any]], None]] = {
    "handoff_notice": _handed_off, "draft_track": _draft_track, "post_check": _draft_check,
    "cleared_notice": _cleared, "not_ready_notice": _not_ready, "client_feedback": _client_feedback,
}


def _read_case(user_id: str, demand_id: str) -> dict[str, Any] | None:
    """A case's progress for the graph, or None when the person or the project is gone."""
    if not users.get_user_by_id(user_id) or not demands.get_project_demand_by_id(demand_id):
        return None
    return _case(user_id, demand_id)


def _take(user_id: str, demand_id: str, step: str, moment: str) -> bool:
    """Take one step, once: claimed under the moment it became due, so no other worker or
    sweep takes it too. True if it was taken now."""
    key = f"{step}:{user_id}:{demand_id}:{moment}"
    if not case_steps.claim(key, user_id, demand_id, step, instances.here()):
        return False
    person, demand = users.get_user_by_id(user_id), demands.get_project_demand_by_id(demand_id)
    try:
        STEPS[step](person, demand)
    except Exception as error:
        logger.exception("The %s step on %s / %s failed.", step, user_id, demand_id)
        case_steps.finish(key, "failed", f"Unexpected error ({type(error).__name__}).")
        return False
    case_steps.finish(key, "done")
    return True


# The case graph (LangGraph): where each case stands, and the steps it takes by itself.
CASE_GRAPH = flow.build(_read_case, _take, lambda agent: AGENTS[agent].label if agent in AGENTS else agent)


def move_on(user_id: str, demand_id: str) -> list[str]:
    """Take every step that is due on this case, once each, by running the case graph:
    it reads the case, takes the first step due that is not held, reads it again, and so
    on until what remains needs a person. Returns the steps taken."""
    return flow.move_on(CASE_GRAPH, user_id, demand_id)


def _quietly(user_id: str, demand_id: str) -> list[str]:
    try:
        return move_on(user_id, demand_id)
    except Exception:
        logger.exception("Could not move the case %s / %s on.", user_id, demand_id)
        return []


_work: queue.Queue[tuple[str, str]] = queue.Queue()
_lock = threading.Lock()
_threads: dict[str, threading.Thread] = {}


def _worker() -> None:
    while True:
        user_id, demand_id = _work.get()
        try:
            _quietly(user_id, demand_id)
        finally:
            _work.task_done()


def _start(name: str, target: Callable[[], None]) -> None:
    with _lock:
        if name not in _threads or not _threads[name].is_alive():
            _threads[name] = threading.Thread(target=target, name=f"orchestrator-{name}", daemon=True)
            _threads[name].start()


def nudge(user_id: str, demand_id: str | None = None) -> None:
    """Something happened on this person's case (or cases): take whatever step is now
    due, in the background. Never raises: the action that nudged has already happened."""
    try:
        if demand_id:
            pairs = [(user_id, demand_id)]
        else:
            pairs = [(u, d) for u, d in assessments.handed_off_pairs() if u == user_id]
        for pair in pairs:
            if config.ORCHESTRATOR_BACKGROUND == "inline":
                _quietly(*pair)
            else:
                _start("worker", _worker)
                _work.put(pair)
    except Exception:
        logger.exception("Could not nudge the cases of %s.", user_id)


def sweep() -> int:
    """Look over every case for a step that is due, and take it. Returns how many."""
    return sum(len(_quietly(u, d)) for u, d in assessments.handed_off_pairs())


def _sweeper() -> None:
    time.sleep(min(15, config.ORCHESTRATOR_SWEEP_SECONDS))      # let the server finish starting
    while True:
        try:
            taken = sweep()
            if taken:
                logger.info("The orchestrator took %d step(s) on its sweep.", taken)
        except Exception:
            logger.exception("The orchestrator's sweep failed.")
        time.sleep(config.ORCHESTRATOR_SWEEP_SECONDS)


def start_background() -> None:
    """Start the sweep, when the server starts."""
    if config.ORCHESTRATOR_SWEEP_SECONDS > 0:
        _start("sweep", _sweeper)


def wait_until_idle(seconds: float = 30) -> bool:
    """For tests and scripts: wait until every nudge has been worked through."""
    deadline = time.monotonic() + seconds
    while _work.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _work.unfinished_tasks


def pending_check(employee_id: str) -> dict[str, Any]:
    """The post-training check waiting for sign-off on the person's project, with the
    verifier's verdict on it and who drafted it (no one: the orchestrator)."""
    with transaction():
        person = users.get_user_by_id(employee_id)
        if not person:
            raise NotFound("Employee not found.")
        project = journey.journey(person)["project"]
        check = assessments.get_latest_post_assessment(employee_id, project["id"]) if project else None
        if not check or check["status"] != "pending_signoff":
            return {"pending": None}
        proof = max((e.get("reviewedAt") or "" for e in evidence.get_for_user(employee_id)
                     if e["status"] == "approved"), default="")
        if proof > check["createdAt"]:
            return {"pending": None, "outOfDate": True}          # proof approved since: draft it again
        readiness = talent.project_readiness(person, project)
        drafted = next((r for r in agent_runs.for_case(employee_id, project["id"])
                        if r["agent"] == "post_training_check" and r["status"] == "succeeded"), None)
    return {"pending": {
        "assessment": check, "narrative": check["narrative"], "createdAt": check["createdAt"],
        "project": {"id": project["id"], "projectName": project["projectName"]},
        "readiness": {k: readiness[k] for k in ("atHandoff", "now", "closed", "open")},
        "draftedBy": (drafted or {}).get("triggeredByName"),
        "verification": {"verdict": drafted["verdict"], "checks": drafted["checks"]} if drafted and drafted.get("verdict") else None,
    }}
