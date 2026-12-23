"""The case flow as a LangGraph graph (services/flow.py): it must decide exactly what the
orchestrator decided before it, read every case from the records, take each automatic
step once, stop where a person must act, and draw itself."""
from __future__ import annotations

import itertools
import random

import pytest

from backend.app.services import flow, orchestrator

from .test_demo_tools import company, saved_database  # noqa: F401 - the demo company and its journeys


# --------------------------------------------------------------------------- #
# The rules as they were written before the graph, kept to compare with
# --------------------------------------------------------------------------- #

def stage_before(progress):
    check = progress["check"] or {}
    status = check.get("status")
    done, steps = progress["stepsDone"], progress["steps"]
    decision = progress.get("decision") or {}
    if decision.get("outcome") == "started":
        key, since, waiting = "started", decision.get("startedOn"), "nobody"
        step = f"On the project since {decision.get('startedOn')}: nothing more to do on this case"
    elif decision.get("outcome") == "not_selected":
        key, since, waiting = "not_selected", decision.get("recordedAt"), "nobody"
        step = "The client did not select them: hand them off to another project when one fits"
    elif progress["eligible"]:
        key, since, waiting = "resume_ready", check.get("signedOffAt"), "manager"
        interview = (progress.get("interview") or {}).get("outcome")
        step = ("Generate the client resume" if not progress.get("resumeAt")
                else "Record the client interview, or the client's decision" if not interview
                else "Record the client's decision: started on the project, or not selected" if interview == "passed"
                else "Record the client's decision: the interview was not passed, so not selected")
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
    held = flow.held_by(progress, flow.STAGE_NEXT.get(key))
    if held:
        waiting = "manager"
        step = "Check what the verifier marked first: " + ", ".join(
            sorted({orchestrator.AGENTS[r["agent"]].label for r in held if r["agent"] in orchestrator.AGENTS}))
    return {"stage": key, "stageLabel": flow.STAGE_LABEL[key], "since": since, "waitingFor": waiting,
            "nextAction": step, "held": [r["id"] for r in held]}


def due_before(progress):
    told = [] if not progress["handedOff"] or progress.get("toldOfHandoff", True) else \
        [("handoff_notice", progress.get("handedOffAt") or progress["lastCapturedAt"] or "")]
    stage = stage_before(progress)["stage"]
    check = progress["check"] or {}
    interview = progress.get("interview") or {}
    client = [("client_feedback", interview.get("recordedAt") or "")] \
        if interview.get("weakSkills") and stage in ("resume_ready", "started", "not_selected") else []
    if stage == "assessed":
        return told + [("draft_track", progress["assessedAt"] or "")]
    if stage == "trained" and not progress["pendingEvidence"]:
        return told + [("post_check", progress["trainedAt"] or "")]
    if (stage == "awaiting_signoff" and not progress["pendingEvidence"] and progress["lastProofAt"]
            and progress["lastProofAt"] > (check.get("createdAt") or "")):
        return told + [("post_check", progress["lastProofAt"])]
    if stage == "resume_ready":
        return told + [("cleared_notice", check.get("signedOffAt") or "")] + client
    if stage == "not_ready":
        return told + [("not_ready_notice", check.get("signedOffAt") or "")]
    return told + client


def every_kind_of_case(n: int = 3000):
    """Progress records of every shape, including ones only an override or a race could make."""
    rng = random.Random(20261204)
    agents = ["handoff", "assessment_builder", "answer_grader", "track_assigner", "post_training_check", "client_resume"]
    for i in range(n):
        steps = rng.choice([0, 0, 2, 5])
        status = rng.choice([None, "pending_signoff", "not_ready", "cleared"])
        yield {
            "handedOff": rng.random() < 0.95, "handedOffAt": rng.choice([None, "2026-11-01T09:00:00.000Z"]),
            "lastCapturedAt": "2026-11-02T09:00:00.000Z", "toldOfHandoff": rng.random() < 0.7,
            "toReview": [{"id": f"run_{i}_{k}", "agent": a} for k, a in enumerate(rng.sample(agents, rng.choice([0, 0, 1, 2])))],
            "assessedAt": rng.choice([None, "2026-11-03T10:00:00.000Z"]),
            "steps": steps, "stepsDone": rng.randint(0, steps), "trained": steps > 0 and rng.random() < 0.5,
            "trainedAt": rng.choice([None, "2026-11-20T17:00:00.000Z"]),
            "check": None if status is None else {"id": "pa", "status": status, "createdAt": "2026-11-21T10:00:00.000Z",
                                                  "signedOffAt": None if status == "pending_signoff" else "2026-11-23T16:00:00.000Z"},
            "eligible": status == "cleared" and rng.random() < 0.7,
            "reasons": rng.choice([[], ["No measurable skill growth"]]),
            "pendingEvidence": rng.choice([0, 0, 1]),
            "lastProofAt": rng.choice([None, "2026-11-19T15:00:00.000Z", "2026-11-22T15:00:00.000Z"]),
            "resumeAt": rng.choice([None, "2026-11-24T11:00:00.000Z"]),
            "decision": rng.choice([None, None, {"outcome": "started", "startedOn": "2026-11-28"},
                                    {"outcome": "not_selected", "recordedAt": "2026-11-28T10:00:00.000Z"}]),
            "interview": rng.choice([None, None, {"outcome": "passed", "heldOn": "2026-11-26"},
                                     {"outcome": "not_passed", "heldOn": "2026-11-26"},
                                     {"outcome": "passed", "heldOn": "2026-11-26", "weakSkills": ["Docker"],
                                      "recordedAt": "2026-11-27T09:00:00.000Z"}]),
        }


def test_the_graph_decides_what_the_orchestrator_decided_before():
    seen, due = set(), set()
    for progress in every_kind_of_case():
        assert orchestrator.stage_of(progress) == stage_before(progress), progress
        assert orchestrator.due_steps(progress) == due_before(progress), progress
        seen.add(orchestrator.stage_of(progress)["stage"])
        due |= {step for step, _ in orchestrator.due_steps(progress)}
    assert seen == set(flow.STAGE_LABEL)                       # every stage was reached
    assert due == set(orchestrator.STEPS)                      # and every step fell due


def test_every_sample_case_is_where_it_was(company):  # noqa: F811
    listed = orchestrator.cases(None)["cases"]
    assert len(listed) >= 40
    for case in listed:
        progress = orchestrator._case(case["userId"], case["demandId"])
        assert orchestrator.stage_of(progress) == stage_before(progress)
        assert orchestrator.due_steps(progress) == due_before(progress)


# --------------------------------------------------------------------------- #
# The graph itself
# --------------------------------------------------------------------------- #

def test_the_graph_has_a_node_for_each_stage_and_draws_itself():
    graph = orchestrator.CASE_GRAPH.get_graph()
    assert {n for n in graph.nodes} == {"__start__", "__end__", "read", "settle", "take", *flow.STAGE_LABEL}
    drawn = graph.draw_mermaid()
    for a, b in [("handed_off", "assessed"), ("trained", "awaiting_signoff"), ("resume_ready", "started"),
                 ("settle", "take"), ("take", "read")]:
        assert f"{a} -.-> {b}" in drawn or f"{a} --> {b}" in drawn, (a, b)


def test_a_case_walks_only_as_far_as_its_records_show():
    walked = []
    progress = next(p for p in every_kind_of_case() if flow.furthest(p) == "trained")
    for step in orchestrator.CASE_GRAPH.stream({"progress": progress, "act": False}, flow.LIMIT, stream_mode="updates"):
        walked += list(step)
    assert walked == ["read", "handed_off", "assessed", "learning", "trained", "settle"]


def test_moving_on_takes_each_step_once_and_reads_the_case_again_after_each():
    taken, reads = [], []
    states = iter([
        {"handedOff": True, "toldOfHandoff": False, "handedOffAt": "t0", "assessedAt": "t1", "steps": 0, "check": None},
        {"handedOff": True, "toldOfHandoff": True, "assessedAt": "t1", "steps": 0, "check": None},
        {"handedOff": True, "toldOfHandoff": True, "assessedAt": "t1", "steps": 0, "check": None},
    ])

    def read(user, demand):
        reads.append(user)
        return next(states)

    def take(user, demand, step, moment):
        taken.append((step, moment))
        return True

    graph = flow.build(read, take, lambda a: a)
    assert flow.move_on(graph, "E1", "D1") == ["handoff_notice", "draft_track"]
    assert taken == [("handoff_notice", "t0"), ("draft_track", "t1")]
    assert len(reads) == 3                              # once, then again after each step


def test_a_step_claimed_elsewhere_or_held_is_not_taken():
    progress = {"handedOff": True, "toldOfHandoff": True, "assessedAt": "t1", "steps": 0, "check": None}
    graph = flow.build(lambda u, d: dict(progress), lambda *a: False, lambda a: a)
    assert flow.move_on(graph, "E1", "D1") == []         # someone else had claimed it
    held = {**progress, "toReview": [{"id": "run_1", "agent": "assessment_scorer"}]}
    asked = []
    graph = flow.build(lambda u, d: dict(held), lambda *a: asked.append(a) or True, lambda a: a)
    assert flow.move_on(graph, "E1", "D1") == [] and asked == []      # the hard stop: a person checks first


def test_a_person_or_project_that_is_gone_ends_the_run():
    graph = flow.build(lambda u, d: None, lambda *a: True, lambda a: a)
    assert flow.move_on(graph, "E1", "D1") == []


@pytest.mark.parametrize("stage", [s for s, _ in flow.STAGES])
def test_each_stage_says_who_acts_next(stage):
    progress = next(p for p in itertools.chain(every_kind_of_case()) if flow.furthest(p) == stage and not p["toReview"])
    state = flow.where(orchestrator.CASE_GRAPH, progress)
    assert state["stage"] == stage and state["next_action"]
    assert state["waiting_for"] == ("nobody" if stage in ("started", "not_selected")
                                    else "employee" if stage in ("handed_off", "learning") else "manager")


def test_the_workflow_page_gets_the_graph_from_langgraph(manager, employee):
    answer = manager.get("/api/workflow/flow")
    assert answer.status_code == 200
    shown = answer.json()
    assert [s["key"] for s in shown["stages"]] == [k for k, _ in flow.STAGES]
    assert ["handed_off", "assessed"] in shown["paths"] and ["trained", "not_ready"] in shown["paths"]
    assert ["resume_ready", "not_selected"] in shown["paths"] and ["started", "handed_off"] not in shown["paths"]
    assert {s["step"] for s in shown["steps"]} == set(orchestrator.STEPS)
    assert shown["mermaid"].startswith("---") or "graph" in shown["mermaid"]
    assert employee.get("/api/workflow/flow").status_code == 403
