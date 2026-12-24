"""AI actions in the background: a request that prefers it is answered at once with a
job; a worker does the action and keeps what it is doing and, at the end, the answer the
request would have given - which only the person who started it may read."""
from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from backend.app import ai, config
from backend.app.database import execute, query_one
from backend.app.repositories import agent_jobs, users
from backend.app.repositories._common import iso
from backend.app.services import instances, jobs

from .test_agent_flow import DEMAND, NEHA, hand_off, neha  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import saved_database  # noqa: F401
from .test_orchestrator import sign_in

LATER = {"Prefer": "respond-async"}


@pytest.fixture
def threads(monkeypatch):
    """Jobs on worker threads, as on a server (the tests' default is in the request)."""
    monkeypatch.setattr(config, "ORCHESTRATOR_BACKGROUND", "thread")
    yield
    assert jobs.wait_until_idle(30)


@pytest.fixture
def stages(monkeypatch):
    """Every stage a job reports, in order."""
    seen: list[str] = []
    real = agent_jobs.stage

    def record(job_id: str, text: str) -> None:
        seen.append(text)
        real(job_id, text)
    monkeypatch.setattr(agent_jobs, "stage", record)
    return seen


def wait_for(client, job_id: str, done=lambda j: j["status"] in ("succeeded", "failed"), seconds: float = 20) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        job = client.get(f"/api/jobs/{job_id}").json()["job"]
        if done(job) or time.monotonic() > deadline:
            return job
        time.sleep(0.05)


def put_job(owner: str, status: str = "running", *, ago: timedelta = timedelta(0), user_id: str | None = None,
            instance: str = instances.INSTANCE_ID) -> str:
    """A job as a server process (this one, unless said) left it."""
    at = iso(datetime.now(timezone.utc) - ago)
    job_id = "job_test" + secrets.token_hex(6)
    agent_jobs.create(job_id, "chat", owner, user_id, jobs.WAITING, at, instance)
    execute("UPDATE agent_jobs SET status = ?, startedAt = ?, stage = ? WHERE id = ?",
            (status, at, "Writing the answer", job_id))
    return job_id


# --------------------------------------------------------------------------- #
# The same answer, without the wait
# --------------------------------------------------------------------------- #

def test_asked_for_in_the_background_it_answers_with_a_job_that_gives_the_same_answer(saved_database, manager):  # noqa: F811
    runs = "SELECT COUNT(*) AS n FROM agent_runs WHERE agent = 'manager_insight' AND userId = ?"
    before = query_one(runs, (NEHA,))["n"]
    straight = manager.post("/api/manager/insight", json={"employeeId": NEHA})
    later = manager.post("/api/manager/insight", json={"employeeId": NEHA}, headers=LATER)
    assert straight.status_code == 200 and later.status_code == 202
    job = later.json()["job"]
    assert later.headers["location"] == f"/api/jobs/{job['id']}"
    assert (job["action"], job["label"], job["userId"]) == ("insight", "Writing the briefing", NEHA)
    done = manager.get(later.headers["location"]).json()["job"]
    assert done["status"] == "succeeded" and done["result"] == straight.json()
    assert query_one(runs, (NEHA,))["n"] == before + 2         # an agent run like any other


def test_the_request_is_answered_before_the_model_and_the_job_says_what_it_is_doing(
        saved_database, neha, gemini, threads):  # noqa: F811
    go = threading.Event()

    def reply(path, body):
        go.wait(10)
        return "Start with the Gemini API module."
    gemini.reply_for = reply
    gemini.connect()
    began = time.monotonic()
    answered = neha.post("/api/ai/orchestrator", json={"prompt": "What should I learn first?", "agent": "concierge"},
                         headers=LATER)
    assert answered.status_code == 202 and time.monotonic() - began < 3        # not held for the model
    job_id = answered.json()["job"]["id"]
    asking = wait_for(neha, job_id, done=lambda j: "asking the AI" in (j["stage"] or ""))
    assert asking["status"] == "running"
    assert asking["stage"] == f"Writing the answer · asking the AI ({ai.MODEL})"
    assert "result" not in asking
    go.set()
    done = wait_for(neha, job_id)
    assert done["status"] == "succeeded" and done["result"]["response"] == "Start with the Gemini API module."
    assert done["stage"] is None and done["seconds"] >= 0 and done["limitSeconds"] == round(config.GEMINI_TIMEOUT_SECONDS)


def test_several_actions_run_side_by_side(saved_database, manager, gemini, threads):  # noqa: F811
    go = threading.Event()
    gemini.reply_for = lambda path, body: go.wait(10) and "A briefing."
    gemini.connect()
    team = [u["id"] for u in users.get_direct_reports(users.find_user_by_identifier("marcus.sterling@capabilityhub.ai")["id"])][:3]
    started = [manager.post("/api/manager/insight", json={"employeeId": e}, headers=LATER).json()["job"]["id"] for e in team]
    deadline = time.monotonic() + 10
    while len(gemini.requests) < len(team) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(gemini.requests) == len(team)                    # all asked at once, not one after another
    go.set()
    assert all(wait_for(manager, j)["status"] == "succeeded" for j in started)


def test_a_busy_model_and_the_checks_are_shown_as_they_happen(saved_database, neha, gemini, stages, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai, "BACKUP_MODELS", ["backup-model"])
    monkeypatch.setattr(ai, "_resting_until", {})
    gemini.busy = {ai.MODEL: 503}
    gemini.reply_text = json.dumps({"roleTitle": "Engineer", "mcqs": [
        {"question": f"Question {n} on {s}?", "options": ["Right", "Wrong A", "Wrong B", "Wrong C"],
         "correctIndex": 0, "explanation": "Because.", "skillArea": s} for n, s in enumerate(["Java", "SQL", "Python"], 1)],
        "videoQuestions": [{"title": "Scenario", "question": "Explain it.", "keyRubrics": ["Depth"]}]})
    gemini.connect()
    made = neha.post("/api/agent/generate-jd-assessment", headers=LATER, json={
        "targetRole": "Engineer", "jobDescription": "Java, SQL and Python"}).json()["job"]
    assert stages == [
        f"Writing the Level-1 questions · asking the AI ({ai.MODEL})",
        "Writing the Level-1 questions · the AI was busy, asking another model (backup-model)",
        "Checking it against the records",
    ]
    assessment = made["result"]["assessment"]
    assert assessment["mcqs"] and all("correctIndex" not in q for q in assessment["mcqs"])   # no key in the answer
    assert assessment["verification"]["verdict"] in ("passed", "needs_review")


# --------------------------------------------------------------------------- #
# Who may read it, and what is answered at once
# --------------------------------------------------------------------------- #

def test_only_the_person_who_started_a_job_may_read_it(saved_database, neha, manager, anon):  # noqa: F811
    job = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER).json()["job"]
    assert neha.get(f"/api/jobs/{job['id']}").status_code == 200
    assert manager.get(f"/api/jobs/{job['id']}").status_code == 404       # her manager included
    assert anon.get(f"/api/jobs/{job['id']}").status_code == 401
    assert [j["id"] for j in neha.get("/api/jobs").json()["jobs"]] == [job["id"]]
    assert manager.get("/api/jobs").json()["jobs"] == []
    assert "result" not in neha.get("/api/jobs").json()["jobs"][0]       # a list never carries answers


def test_bad_input_and_missing_rights_are_answered_at_once(saved_database, neha, employee):  # noqa: F811
    assert neha.post("/api/ai/orchestrator", json={"prompt": " "}, headers=LATER).status_code == 400
    assert employee.post("/api/ai/orchestrator", json={"prompt": "Tell me", "userId": NEHA},
                         headers=LATER).status_code == 403
    assert employee.post("/api/manager/insight", json={"employeeId": NEHA}, headers=LATER).status_code == 403
    assert query_one("SELECT COUNT(*) AS n FROM agent_jobs")["n"] == 0


def test_a_refusal_is_the_jobs_answer_just_as_it_would_have_been(saved_database, manager):  # noqa: F811
    hand_off(manager)
    straight = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA})
    job = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA}, headers=LATER).json()["job"]
    assert straight.status_code == 409 and straight.json()["canOverride"] is True
    assert job["status"] == "failed" and job["error"] == {"status": 409, "body": straight.json()}


def test_a_person_may_have_only_so_many_under_way(saved_database, neha):  # noqa: F811
    for _ in range(jobs.PER_PERSON):
        put_job(NEHA)
    refused = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER)
    assert refused.status_code == 429 and str(jobs.PER_PERSON) in refused.json()["error"]


def test_a_job_a_restart_dropped_is_shown_as_stopped_and_no_longer_counts(saved_database, neha):  # noqa: F811
    old = [put_job(NEHA, ago=timedelta(seconds=jobs.LOST_AFTER_SECONDS + 60)) for _ in range(jobs.PER_PERSON)]
    stopped = neha.get(f"/api/jobs/{old[0]}").json()["job"]
    assert stopped["status"] == "failed" and stopped["error"] == {"status": 503, "body": {"error": jobs.STOPPED}}
    assert neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER).status_code == 202


def test_answers_are_kept_a_day(saved_database, neha):  # noqa: F811
    old = put_job(NEHA, "succeeded", ago=timedelta(hours=jobs.KEEP_HOURS + 1))
    neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER)
    assert agent_jobs.get(old) is None


# --------------------------------------------------------------------------- #
# Seen on the Workflow page
# --------------------------------------------------------------------------- #

def test_the_workflow_page_shows_the_actions_under_way_about_people_in_view(saved_database, manager):  # noqa: F811
    put_job(NEHA, user_id=NEHA)
    seen = [w for w in manager.get("/api/workflow/agents").json()["working"] if w["kind"] == "action"]
    name = users.get_user_by_id(NEHA)["name"]
    assert [(w["label"], w["name"], w["by"], w["stage"]) for w in seen] == [
        ("Writing the answer", name, name, "Writing the answer")]
    assert "result" not in seen[0]
    neha_manager = users.get_user_by_id(NEHA)["managerId"]
    other = query_one("SELECT email FROM users WHERE role = 'manager' AND id != ? AND email IS NOT NULL LIMIT 1",
                      (neha_manager,))
    assert not [w for w in sign_in(other["email"]).get("/api/workflow/agents").json()["working"] if w["kind"] == "action"]
    assert [w for w in sign_in("sarah.jenkins@capabilityhub.ai").get("/api/workflow/agents").json()["working"]
            if w["kind"] == "action"]


# --------------------------------------------------------------------------- #
# Stopping an action
# --------------------------------------------------------------------------- #

def test_a_stopped_action_keeps_nothing_and_the_person_stops_waiting_at_once(saved_database, neha, gemini, threads):  # noqa: F811
    go = threading.Event()

    def reply(path, body):
        go.wait(10)
        return json.dumps({"roleTitle": "Engineer", "mcqs": [
            {"question": "Which?", "options": ["Right", "Wrong A", "Wrong B", "Wrong C"], "correctIndex": 0,
             "explanation": "Because.", "skillArea": "Java"}], "videoQuestions": []})
    gemini.reply_for = reply
    gemini.connect()
    before = query_one("SELECT COUNT(*) AS n FROM skillgap_assessments")["n"]
    job = neha.post("/api/agent/generate-jd-assessment", headers=LATER, json={
        "assessmentMode": "self_upskilling", "targetRole": "Engineer", "targetSkillsToUpgrade": "Java"}).json()["job"]
    wait_for(neha, job["id"], done=lambda j: "asking the AI" in (j["stage"] or ""))
    stopped = neha.post(f"/api/jobs/{job['id']}/cancel").json()["job"]
    assert stopped["status"] == "cancelled" and stopped["stage"] is None
    assert stopped["error"] == {"status": jobs.CANCELLED_STATUS, "body": jobs.CANCELLED}
    go.set()                                                    # the model answers after all
    assert jobs.wait_until_idle(20)
    assert query_one("SELECT COUNT(*) AS n FROM skillgap_assessments")["n"] == before          # nothing kept
    assert neha.get(f"/api/jobs/{job['id']}").json()["job"]["status"] == "cancelled"
    run = query_one("SELECT * FROM agent_runs WHERE agent = 'assessment_builder' ORDER BY rowid DESC LIMIT 1")
    assert (run["status"], run["aiCalls"], run["aiAnswered"]) == ("cancelled", 1, 1)
    assert query_one("SELECT stage FROM agent_jobs WHERE id = ?", (job["id"],))["stage"] is None  # its worker is free
    problems = sign_in("sarah.jenkins@capabilityhub.ai").get("/api/workflow/agents").json()["problems"]
    assert not [p for p in problems if p["status"] == "cancelled"]  # a stop is not a problem


def test_a_job_stopped_before_it_started_never_starts(saved_database, neha):  # noqa: F811
    job_id = "job_test" + secrets.token_hex(6)
    agent_jobs.create(job_id, "chat", NEHA, NEHA, jobs.WAITING, iso(datetime.now(timezone.utc)), instances.INSTANCE_ID)
    owner = users.get_user_by_id(NEHA)
    assert jobs.cancel(owner, job_id)["status"] == "cancelled"
    ran = []
    jobs._do(job_id, lambda: ran.append(1) or {"response": "no"})
    assert ran == [] and neha.get(f"/api/jobs/{job_id}").json()["job"]["status"] == "cancelled"


def test_only_its_owner_may_stop_a_job_and_a_finished_one_is_left_as_it_is(saved_database, neha, manager):  # noqa: F811
    job = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER).json()["job"]
    assert manager.post(f"/api/jobs/{job['id']}/cancel").status_code == 404
    kept = neha.post(f"/api/jobs/{job['id']}/cancel").json()["job"]
    assert kept["status"] == "succeeded" and kept["result"]["response"]


def test_a_stopped_job_holds_its_place_until_its_work_ends(saved_database, neha):  # noqa: F811
    for _ in range(jobs.PER_PERSON - 1):
        put_job(NEHA)
    stopping = put_job(NEHA, "cancelled")
    execute("UPDATE agent_jobs SET stage = ? WHERE id = ?", (agent_jobs.STOPPING, stopping))
    assert neha.post("/api/ai/orchestrator", json={"prompt": "Hi"}, headers=LATER).status_code == 429
    agent_jobs.work_ended(stopping)
    assert neha.post("/api/ai/orchestrator", json={"prompt": "Hi"}, headers=LATER).status_code == 202
