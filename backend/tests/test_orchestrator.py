"""The orchestrator: every agent action goes through it and is recorded, the order of
the flow is enforced in one place, and each case's stage is read from what the agents
stored, the same way the deployment pipeline counts it."""
from __future__ import annotations

from collections import Counter

import pytest
from fastapi.testclient import TestClient

from backend.app.database import query_all
from backend.app.main import app
from backend.app.services import analytics, orchestrator, talent

from .conftest import ACCOUNTS, PASSWORD
from .test_agent_flow import DEMAND, NEHA, answer_all, bank_answers, finish, hand_off, neha, start, submit, suggest  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import company, saved_database  # noqa: F401 - the demo company with its journeys

REASON = "The client interview is in three days."


def runs(user_id: str = NEHA, demand_id: str | None = DEMAND) -> list[dict]:
    rows = query_all("SELECT * FROM agent_runs WHERE userId = ? AND demandId IS ? ORDER BY rowid", (user_id, demand_id))
    return [dict(r) for r in rows]


def assign(client, track, **body):
    return client.post("/api/learning-plan/assign", json={
        "userId": NEHA, "targetDeadline": track["suggestedDeadline"], "deadlineType": "client_interview",
        "steps": track["steps"], "demandId": DEMAND, **body})


def sign_in(identifier: str) -> TestClient:
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"identifier": identifier, "password": PASSWORD}).status_code == 200
    return client


# --------------------------------------------------------------------------- #
# Every action is a recorded run
# --------------------------------------------------------------------------- #

def test_each_step_of_the_flow_is_recorded_as_a_run(saved_database, manager, neha):
    hand_off(manager)
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    spoken = a["videoQuestions"][0]["id"]
    neha.post("/api/agent/evaluate-interview-answer", json={
        "assessmentId": a["id"], "questionId": spoken, "candidateAnswer": "I would design it in layers."})
    finish(neha, a)
    plan = assign(manager, suggest(manager, demandId=DEMAND)).json()["plan"]
    for step in plan:
        quiz = neha.get(f"/api/learning-plan/step/{step['id']}/quiz").json()
        if quiz["questions"]:
            neha.post(f"/api/learning-plan/step/{step['id']}/quiz", json={"answers": bank_answers(quiz)})
        else:
            neha.post("/api/learning-plan/step", json={"stepId": step["id"], "status": "completed"})
    for _ in range(2):
        manager.post("/api/validation", json={"evidenceId": submit(neha, "sk_1"), "status": "approved", "comment": "ok"})
    check = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA}).json()
    manager.post(f"/api/manager/post-assessment/{check['assessment']['id']}/signoff", json={"decision": "cleared"})
    assert manager.post("/api/project-demand/generate-client-resume",
                        json={"employeeId": NEHA, "demandId": DEMAND}).status_code == 200

    recorded = runs()
    agents = [r["agent"] for r in recorded]
    assert agents[0] == "handoff" and agents[-1] == "client_resume"
    for agent in ("assessment_builder", "answer_grader", "assessment_scorer", "track_builder", "track_assigner",
                  "post_training_check", "sign_off"):
        assert agent in agents
    assert all(r["status"] == "succeeded" for r in recorded)
    by = {r["agent"]: r["triggeredBy"] for r in recorded}
    assert by["handoff"] == by["track_assigner"] == by["sign_off"] == "user_2" and by["assessment_scorer"] == NEHA
    # No model here: the rule-based agents never ask one; the others fell back and say so.
    rules = [r for r in recorded if orchestrator.AGENTS[r["agent"]].kind != "ai"]
    assert all(r["aiCalls"] == 0 and not r["usedFallback"] for r in rules)
    assert next(r for r in recorded if r["agent"] == "client_resume")["usedFallback"] == 1
    # Nothing was given out of order, so nothing was set aside.
    assert all(r["overrideReason"] is None for r in recorded)


def test_a_run_that_used_the_model_is_recorded_as_such(saved_database, neha, gemini):  # noqa: F811
    neha.post("/api/ai/orchestrator", json={"prompt": "What next?", "agent": "concierge"})
    gemini.connect()
    neha.post("/api/ai/orchestrator", json={"prompt": "What next?", "agent": "concierge"})
    without, with_model = runs(NEHA, None)[-2:]
    assert (without["agent"], without["aiCalls"], without["aiAnswered"], without["usedFallback"]) == ("concierge_chat", 1, 0, 1)
    assert (with_model["aiCalls"], with_model["aiAnswered"], with_model["usedFallback"]) == (1, 1, 0)


def test_a_run_that_breaks_is_recorded_and_the_error_passed_on(saved_database, monkeypatch):
    def broken(text):
        raise RuntimeError("the reader broke")
    monkeypatch.setattr(talent, "parse_job_description", broken)
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/api/auth/login", json={"identifier": ACCOUNTS["manager"], "password": PASSWORD})
    assert client.post("/api/project-demand/parse-jd", json={"jobDescriptionText": "Java"}).status_code == 500
    last = dict(query_all("SELECT * FROM agent_runs ORDER BY rowid DESC LIMIT 1")[0])
    assert (last["agent"], last["status"], last["message"]) == ("jd_reader", "failed", "Unexpected error (RuntimeError).")
    assert "reader broke" not in str(last)                     # no internals in the record


# --------------------------------------------------------------------------- #
# The order of the flow
# --------------------------------------------------------------------------- #

def test_the_level1_assessment_for_a_project_comes_after_the_handoff(saved_database, neha):
    assert neha.post("/api/agent/generate-jd-assessment", json={"demandId": DEMAND}).status_code == 400
    refused = runs()[-1]
    assert (refused["agent"], refused["status"]) == ("assessment_builder", "refused")
    assert "not been handed off" in refused["message"]


def test_a_track_comes_after_the_assessment_unless_a_reason_is_given(saved_database, manager, neha):
    hand_off(manager)
    track = suggest(manager, demandId=DEMAND)
    early = assign(manager, track)
    assert early.status_code == 409 and early.json()["canOverride"] is True
    assert "Level-1 assessment" in early.json()["error"]
    assert assign(manager, track, overrideReason="soon").status_code == 400          # a reason, not a word
    assert neha.get(f"/api/users/{NEHA}/learning-plan").json() == [] or all(
        s.get("demandId") != DEMAND for s in neha.get(f"/api/users/{NEHA}/learning-plan").json())

    given = assign(manager, track, overrideReason=REASON)
    assert given.status_code == 200
    recorded = [r for r in runs() if r["agent"] == "track_assigner"]
    assert [r["status"] for r in recorded] == ["refused", "refused", "succeeded"]
    assert recorded[-1]["overrideReason"] == REASON
    detail = manager.get(f"/api/workflow/cases/{NEHA}/{DEMAND}").json()
    assert detail["overrides"][0]["reason"] == REASON and detail["overrides"][0]["by"] == "Marcus Sterling"

    # Once assessed, no reason is needed.
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    finish(neha, a)
    assert assign(manager, suggest(manager, demandId=DEMAND)).status_code == 200


def test_the_post_training_check_comes_after_the_track_unless_a_reason_is_given(saved_database, manager, neha):
    hand_off(manager)
    early = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA})
    assert early.status_code == 409 and "none has been given" in early.json()["error"]
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    finish(neha, a)
    plan = assign(manager, suggest(manager, demandId=DEMAND)).json()["plan"]
    still = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA})
    assert still.status_code == 409 and f"{len(plan)} of {len(plan)} steps left" in still.json()["error"]
    allowed = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA, "overrideReason": REASON})
    assert allowed.status_code == 200
    assert runs()[-1]["overrideReason"] == REASON


def test_someone_with_no_project_can_still_be_checked(saved_database, manager):
    # No case, so no order to keep: the check is about their target role.
    assert manager.post("/api/manager/post-assessment", json={"employeeId": "E1015"}).status_code == 200


def test_the_resume_comes_only_after_its_three_checks(saved_database, manager):
    hand_off(manager)
    refused = manager.post("/api/project-demand/generate-client-resume", json={"employeeId": NEHA, "demandId": DEMAND})
    assert refused.status_code == 403 and len(refused.json()["reasons"]) == 3
    assert (runs()[-1]["agent"], runs()[-1]["status"]) == ("client_resume", "refused")


# --------------------------------------------------------------------------- #
# Cases
# --------------------------------------------------------------------------- #

# A journey that ends trained has its post-training check drafted by the orchestrator, unless
# proof still waits for review.
STAGE_OF_JOURNEY = {"handed_off": "handed_off", "assessed": "assessed", "training": "learning", "trained": "trained",
                    "awaiting_signoff": "awaiting_signoff", "not_ready": "not_ready", "cleared": "resume_ready",
                    "started": "started", "not_selected": "not_selected"}


def test_each_journey_is_a_case_at_its_stage_and_the_pipeline_counts_the_same(company):  # noqa: F811
    from backend.app import seed_data
    listed = orchestrator.cases(None)
    stages = {c["userId"]: c["stage"] for c in listed["cases"]}
    for user_id, j in seed_data.journeys().items():
        drafted = j["stage"] == "trained" and j["rows"].get("post_assessments")
        assert stages[user_id] == ("awaiting_signoff" if drafted else STAGE_OF_JOURNEY[j["stage"]]), user_id
    counts = Counter(stages.values())
    assert {s["key"]: s["count"] for s in listed["stages"]} == {k: counts.get(k, 0) for k, _ in orchestrator.STAGES}

    reached = lambda *keys: sum(counts[k] for k in keys)  # noqa: E731
    after = ("resume_ready", "started", "not_selected")
    assert analytics.deployment_pipeline() == {
        "handedOff": len(stages),
        "assessed": reached("assessed", "learning", "trained", "awaiting_signoff", "not_ready", *after),
        "trackAssigned": reached("learning", "trained", "awaiting_signoff", "not_ready", *after),
        "trained": reached("trained", "awaiting_signoff", "not_ready", *after),
        "cleared": reached(*after), "resumeReady": reached(*after), "started": reached("started"),
    }


def test_a_case_says_who_it_waits_for_and_since_when(company):  # noqa: F811
    rows = {c["stage"]: c for c in orchestrator.cases(None)["cases"]}
    assert rows["handed_off"]["waitingFor"] == "employee"
    assert rows["handed_off"]["nextAction"] == "Take the Level-1 assessment"
    assert rows["learning"]["waitingFor"] == "employee" and "steps done" in rows["learning"]["nextAction"]
    for stage in ("assessed", "trained", "awaiting_signoff", "not_ready", "resume_ready"):
        assert rows[stage]["waitingFor"] == "manager" and rows[stage]["waitingName"]
    assert all(c["daysInStage"] is not None for c in orchestrator.cases(None)["cases"])


def test_the_workflow_shows_a_manager_their_team_only(company):  # noqa: F811
    team = {r["id"] for r in query_all("SELECT id FROM users WHERE managerId = 'mgr_108'")}
    mine = sign_in("mgr_108").get("/api/workflow/cases").json()["cases"]
    assert mine and {c["userId"] for c in mine} <= team
    everyone = sign_in(ACCOUNTS["ld"]).get("/api/workflow/cases").json()["cases"]
    assert len(everyone) > len(mine)
    other = next(c for c in everyone if c["userId"] not in team)
    assert sign_in("mgr_108").get(f"/api/workflow/cases/{other['userId']}/{other['demandId']}").status_code == 403
    assert sign_in(ACCOUNTS["employee"]).get("/api/workflow/cases").status_code == 403
    assert TestClient(app).get("/api/workflow/agents").status_code == 401
    assert sign_in(ACCOUNTS["ld"]).get(f"/api/workflow/cases/{NEHA}/{DEMAND}").status_code == 404   # never handed off


def test_the_agents_page_lists_every_agent_with_what_it_did(saved_database, manager, neha):
    hand_off(manager)
    neha.post("/api/agent/generate-jd-assessment", json={"demandId": "OPP-1016"})       # refused: not handed off
    overview = sign_in(ACCOUNTS["ld"]).get("/api/workflow/agents").json()
    listed = {a["key"]: a for a in overview["agents"]}
    assert set(listed) == set(orchestrator.AGENTS)
    assert listed["handoff"]["runs"] >= 1 and listed["handoff"]["kind"] == "rules"
    assert listed["assessment_builder"]["refused"] >= 1
    assert any(p["agent"] == "assessment_builder" and p["about"] == "Neha" for p in overview["problems"])
    assert set(overview["groups"]) == {a.group for a in orchestrator.AGENTS.values()}


@pytest.mark.parametrize("stage", [s for s, _ in orchestrator.STAGES])
def test_every_stage_has_a_label_and_a_next_action(stage):
    progress = {"check": None, "eligible": False, "reasons": [], "stepsDone": 1, "steps": 2, "trained": False,
                "trainedAt": None, "lastCapturedAt": "2026-11-01T00:00:00.000Z", "assessedAt": None}
    situations = {
        "handed_off": {}, "assessed": {"assessedAt": "x"}, "learning": {"assessedAt": "x"},
        "trained": {"trained": True, "steps": 2, "stepsDone": 2},
        "awaiting_signoff": {"check": {"status": "pending_signoff", "createdAt": "x"}},
        "not_ready": {"check": {"status": "not_ready", "signedOffAt": "x"}},
        "cleared": {"check": {"status": "cleared", "signedOffAt": "x"}, "reasons": ["No measurable skill growth"]},
        "resume_ready": {"check": {"status": "cleared", "signedOffAt": "x"}, "eligible": True},
        "started": {"check": {"status": "cleared", "signedOffAt": "x"}, "eligible": True,
                    "decision": {"outcome": "started", "startedOn": "2026-11-20"}},
        "not_selected": {"check": {"status": "cleared", "signedOffAt": "x"}, "eligible": True,
                         "decision": {"outcome": "not_selected", "recordedAt": "x"}},
    }
    situation = {**progress, **situations[stage]}
    if stage == "handed_off":
        situation["steps"] = 0
    if stage == "assessed":
        situation["steps"] = 0
    state = orchestrator.stage_of(situation)
    assert state["stage"] == stage and state["stageLabel"] and state["nextAction"]
