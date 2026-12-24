"""The orchestrator moves cases on by itself: when what comes next needs no decision, it
drafts it and tells the person - once, in the background - and leaves every decision
about a person to one."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.app import config
from backend.app.database import execute, query_all, query_one
from backend.app.repositories import case_steps
from backend.app.services import instances, orchestrator

from .test_agent_flow import DEMAND, NEHA, answer_all, bank_answers, finish, hand_off, neha, start, submit, suggest  # noqa: F401
from .test_demo_tools import company, saved_database  # noqa: F401
from .test_orchestrator import sign_in


def automatic_runs(agent: str) -> list[dict]:
    return [dict(r) for r in query_all(
        "SELECT * FROM agent_runs WHERE userId = ? AND demandId = ? AND agent = ? AND triggeredBy IS NULL ORDER BY rowid",
        (NEHA, DEMAND, agent))]


def told(title_part: str) -> list[dict]:
    return [dict(r) for r in query_all(
        "SELECT * FROM reminders WHERE userId = ? AND type = 'workflow' AND title LIKE ?", (NEHA, f"%{title_part}%"))]


def assessed(manager, neha):  # noqa: F811
    hand_off(manager)
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    finish(neha, a)


def trained(manager, neha, prove: bool = True):  # noqa: F811
    assessed(manager, neha)
    track = suggest(manager, demandId=DEMAND)
    plan = manager.post("/api/learning-plan/assign", json={
        "userId": NEHA, "targetDeadline": track["suggestedDeadline"], "steps": track["steps"],
        "demandId": DEMAND}).json()["plan"]
    if prove:
        manager.post("/api/validation", json={"evidenceId": submit(neha, "sk_1"), "status": "approved", "comment": "ok"})
    for step in plan:
        quiz = neha.get(f"/api/learning-plan/step/{step['id']}/quiz").json()
        if quiz["questions"]:
            neha.post(f"/api/learning-plan/step/{step['id']}/quiz", json={"answers": bank_answers(quiz)})
        else:
            neha.post("/api/learning-plan/step", json={"stepId": step["id"], "status": "completed"})


def case_row(client):
    return next(c for c in client.get("/api/workflow/cases").json()["cases"] if c["userId"] == NEHA)


def test_after_the_level1_result_a_track_is_drafted_and_the_person_told(saved_database, manager, neha):  # noqa: F811
    assessed(manager, neha)
    drafts = automatic_runs("track_builder")
    assert len(drafts) == 1 and drafts[0]["verdict"] == "passed"
    assert len(told("Level-1 result")) == 1
    row = case_row(manager)
    assert row["stage"] == "assessed" and "orchestrator has drafted" in row["nextAction"]
    assert query_all("SELECT 1 FROM learning_plans WHERE userId = ? AND demandId = ?", (NEHA, DEMAND)) == []   # not given
    orchestrator.nudge(NEHA, DEMAND)
    assert orchestrator.sweep() == 0                                  # taken once only
    assert len(automatic_runs("track_builder")) == 1 and len(told("Level-1 result")) == 1


def test_a_finished_track_gets_its_post_training_check_drafted_for_the_manager(saved_database, manager, neha):  # noqa: F811
    trained(manager, neha)
    check = query_one("SELECT * FROM post_assessments WHERE employeeId = ? AND demandId = ? ORDER BY rowid DESC", (NEHA, DEMAND))
    assert check["status"] == "pending_signoff" and check["managerId"] == "user_2"
    assert len(automatic_runs("post_training_check")) == 1 and len(told("Learning track finished")) == 1
    row = case_row(manager)
    assert row["stage"] == "awaiting_signoff" and "orchestrator drafted" in row["nextAction"]
    pending = manager.get(f"/api/manager/post-assessment/pending/{NEHA}").json()["pending"]
    assert pending["assessment"]["id"] == check["id"] and pending["draftedBy"] is None
    assert pending["verification"]["verdict"] in ("passed", "needs_review") and pending["readiness"]["now"] is not None
    assert sign_in("marcus.sterling@capabilityhub.ai").get("/api/manager/post-assessment/pending/E1001").status_code == 403


def test_the_check_waits_for_proof_under_review_and_is_redrafted_after_new_proof(saved_database, manager, neha):  # noqa: F811
    trained(manager, neha, prove=False)
    waiting = submit(neha, "sk_1")                                   # proof submitted, not yet reviewed
    orchestrator.nudge(NEHA, DEMAND)
    first = query_one("SELECT * FROM post_assessments WHERE employeeId = ? AND demandId = ? ORDER BY rowid DESC", (NEHA, DEMAND))
    # Training finished with nothing waiting, so a check was drafted; then proof came in.
    assert first is not None
    assert "proof waiting" in case_row(manager)["nextAction"] or case_row(manager)["stage"] == "awaiting_signoff"
    manager.post("/api/validation", json={"evidenceId": waiting, "status": "approved", "comment": "ok"})
    latest = query_one("SELECT * FROM post_assessments WHERE employeeId = ? AND demandId = ? ORDER BY rowid DESC", (NEHA, DEMAND))
    assert latest["id"] != first["id"]                                # drafted again, after the proof
    assert len(told("Learning track finished")) == 1                  # and not told twice
    assert manager.get(f"/api/manager/post-assessment/pending/{NEHA}").json()["pending"]["assessment"]["id"] == latest["id"]


def test_no_check_is_drafted_while_proof_waits_for_review(saved_database, manager, neha):  # noqa: F811
    assessed(manager, neha)
    track = suggest(manager, demandId=DEMAND)
    plan = manager.post("/api/learning-plan/assign", json={
        "userId": NEHA, "targetDeadline": track["suggestedDeadline"], "steps": track["steps"], "demandId": DEMAND}).json()["plan"]
    waiting = submit(neha, "sk_1")
    for step in plan:
        quiz = neha.get(f"/api/learning-plan/step/{step['id']}/quiz").json()
        if quiz["questions"]:
            neha.post(f"/api/learning-plan/step/{step['id']}/quiz", json={"answers": bank_answers(quiz)})
        else:
            neha.post("/api/learning-plan/step", json={"stepId": step["id"], "status": "completed"})
    assert automatic_runs("post_training_check") == []
    assert "Review the proof waiting" in case_row(manager)["nextAction"]
    manager.post("/api/validation", json={"evidenceId": waiting, "status": "approved", "comment": "ok"})
    assert len(automatic_runs("post_training_check")) == 1


def test_the_person_is_told_when_they_are_cleared_or_not_ready(saved_database, manager, neha):  # noqa: F811
    trained(manager, neha)
    manager.post("/api/validation", json={"evidenceId": submit(neha, "sk_1"), "status": "approved", "comment": "ok"})
    pending = manager.get(f"/api/manager/post-assessment/pending/{NEHA}").json()["pending"]
    manager.post(f"/api/manager/post-assessment/{pending['assessment']['id']}/signoff", json={"decision": "not_ready"})
    assert len(told("Not ready yet")) == 1
    again = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA}).json()
    manager.post(f"/api/manager/post-assessment/{again['assessment']['id']}/signoff", json={"decision": "cleared"})
    assert len(told("Cleared for")) == 1
    assert case_row(manager)["stage"] == "resume_ready"
    assert len(automatic_runs("next_step")) == 5        # handed off, result in, track finished, not ready, cleared


def test_the_steps_run_in_the_background_when_the_server_does(saved_database, manager, neha, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ORCHESTRATOR_BACKGROUND", "thread")
    assessed(manager, neha)
    assert orchestrator.wait_until_idle(30)
    assert len(automatic_runs("track_builder")) == 1 and len(told("Level-1 result")) == 1


def test_a_step_that_breaks_is_recorded_and_tried_again_later(saved_database, manager, neha, monkeypatch):  # noqa: F811
    def broken(person, demand):
        raise RuntimeError("no")
    monkeypatch.setitem(orchestrator.STEPS, "draft_track", broken)
    assessed(manager, neha)
    step = query_one("SELECT * FROM case_steps WHERE userId = ? AND step = 'draft_track'", (NEHA,))
    assert step["status"] == "failed" and "RuntimeError" in step["message"]
    working = sign_in("sarah.jenkins@capabilityhub.ai").get("/api/workflow/agents").json()["working"]
    assert any(w["step"] == "draft_track" and w["status"] == "failed" for w in working)
    assert not case_steps.claim(step["id"], NEHA, DEMAND, "draft_track", instances.INSTANCE_ID)   # not straight away
    monkeypatch.undo()
    earlier = (datetime.now(timezone.utc) - timedelta(minutes=11)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    execute("UPDATE case_steps SET startedAt = ? WHERE id = ?", (earlier, step["id"]))
    assert orchestrator.sweep() == 1
    done = query_one("SELECT * FROM case_steps WHERE id = ?", (step["id"],))
    assert (done["status"], done["attempts"]) == ("done", 2)


def test_the_case_shows_the_steps_the_orchestrator_took(saved_database, manager, neha):  # noqa: F811
    assessed(manager, neha)
    detail = manager.get(f"/api/workflow/cases/{NEHA}/{DEMAND}").json()
    assert [s["label"] for s in detail["steps"]] == [
        "Tell the person they were handed off, and what is missing", "Draft a learning track for the manager"]
    assert any(r["agent"] == "next_step" and r["by"] is None for r in detail["runs"])
    assert "Orchestrator" in manager.get("/api/workflow/agents").json()["groups"]


# --------------------------------------------------------------------------- #
# Telling a person of their handoff: the orchestrator's step, not the handoff's
# --------------------------------------------------------------------------- #

def handoff_notices(user_id: str = NEHA) -> list[dict]:
    return [dict(r) for r in query_all(
        "SELECT * FROM reminders WHERE userId = ? AND title LIKE 'SkillGap Handoff%' ORDER BY rowid", (user_id,))]


def test_the_orchestrator_tells_a_person_of_their_handoff_once(saved_database, manager):  # noqa: F811
    hand_off(manager)
    notices = handoff_notices()
    assert len(notices) == 1
    project = query_one("SELECT projectName FROM project_demands WHERE id = ?", (DEMAND,))["projectName"]
    assert (notices[0]["type"], notices[0]["targetRole"]) == ("escalation", project)   # a "Project handoff" in the inbox
    assert "Missing competencies" in notices[0]["message"]
    step = query_one("SELECT * FROM case_steps WHERE userId = ? AND step = 'handoff_notice'", (NEHA,))
    assert step["status"] == "done"
    run = automatic_runs("next_step")[-1]
    assert '"step": "handoff_notice"' in run["input"]                   # sent by the orchestrator
    hand_off(manager)                                                   # handed off to it again
    orchestrator.sweep()
    assert len(handoff_notices()) == 1                                  # not told twice


def test_a_handoff_without_a_project_is_told_straight_away(saved_database, manager):  # noqa: F811
    made = manager.post("/api/project-demand/handoff-skillgap",
                        json={"employeeId": NEHA, "missingSkills": ["Kubernetes"]}).json()
    assert made["missingSkills"] == ["Kubernetes"] and "reminder" not in made
    assert "Missing competencies: [Kubernetes]" in handoff_notices()[0]["message"]


def test_people_told_before_the_orchestrator_sent_notices_are_not_told_again(company):  # noqa: F811
    # A database from before: the handoff wrote its notice itself, so no step records it.
    execute("DELETE FROM case_steps WHERE step = 'handoff_notice'")
    before = query_one("SELECT COUNT(*) AS n FROM reminders WHERE title LIKE 'SkillGap Handoff%'")["n"]
    assert before > 0
    orchestrator.sweep()                                                # the sample cases, told by then
    assert query_one("SELECT COUNT(*) AS n FROM reminders WHERE title LIKE 'SkillGap Handoff%'")["n"] == before
    assert query_one("SELECT COUNT(*) AS n FROM case_steps WHERE step = 'handoff_notice'")["n"] == 0
