"""The client's decision on a case, and the two signature times: time to readiness (handoff
to sign-off as cleared) and time to deployment (handoff to starting on the project)."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app import config
from backend.app.database import execute, query_one
from backend.app.main import app
from backend.app.repositories import assessments as baselines
from backend.app.services import analytics, deployment, journey, orchestrator, talent

from .conftest import ACCOUNTS, PASSWORD
from .test_agent_flow import (  # noqa: F401
    DEMAND, NEHA, answer_all, bank_answers, finish, hand_off, neha, start, submit, suggest,
)

TODAY = date.today()
PATH = f"/api/workflow/cases/{NEHA}/{DEMAND}"


@pytest.fixture(autouse=True)
def _restore_database():
    """Every test starts from the same records, and leaves none behind."""
    with sqlite3.connect(config.DB_PATH) as live:
        saved = sqlite3.connect(":memory:")
        live.backup(saved)
    yield
    with sqlite3.connect(config.DB_PATH) as live:
        saved.backup(live)
    saved.close()


def sign_in(identifier: str) -> TestClient:
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"identifier": identifier, "password": PASSWORD}).status_code == 200
    return client


def cleared(manager, neha):  # noqa: F811
    """Neha from the handoff to a cleared sign-off, through the application's own steps."""
    hand_off(manager)
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    finish(neha, a)
    track = suggest(manager, demandId=DEMAND)
    plan = manager.post("/api/learning-plan/assign", json={
        "userId": NEHA, "targetDeadline": track["suggestedDeadline"], "deadlineType": "client_interview",
        "steps": track["steps"], "demandId": DEMAND}).json()["plan"]
    for step in plan:
        quiz = neha.get(f"/api/learning-plan/step/{step['id']}/quiz").json()
        if quiz["questions"]:
            neha.post(f"/api/learning-plan/step/{step['id']}/quiz", json={"answers": bank_answers(quiz)})
        else:
            neha.post("/api/learning-plan/step", json={"stepId": step["id"], "status": "completed"})
    for _ in range(2):
        manager.post("/api/validation", json={"evidenceId": submit(neha, "sk_1"), "status": "approved", "comment": "ok"})
    check = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA}).json()["assessment"]
    manager.post(f"/api/manager/post-assessment/{check['id']}/signoff", json={"decision": "cleared"})
    assert manager.get(f"/api/project-demand/{DEMAND}/resume-eligibility/{NEHA}").json()["eligible"] is True


def decide(client, **body):
    return client.post(f"{PATH}/decision", json=body)


def at(days_ago: int, time: str = "09:00:00") -> str:
    return f"{TODAY - timedelta(days=days_ago)}T{time}.000Z"


def move_dates(handed_days_ago: int, cleared_days_ago: int) -> None:
    """Put the handoff and the sign-off on earlier days, as if the case had taken that long."""
    execute("UPDATE skill_baselines SET capturedAt = ?, firstCapturedAt = ? WHERE userId = ? AND demandId = ?",
            (at(handed_days_ago), at(handed_days_ago), NEHA, DEMAND))
    move_signoff(cleared_days_ago)


def move_signoff(days_ago: int) -> None:
    execute("UPDATE post_assessments SET signedOffAt = ?, createdAt = ? WHERE employeeId = ? AND demandId = ?",
            (at(days_ago, "16:00:00"), at(days_ago, "10:00:00"), NEHA, DEMAND))


def dated_captures(monkeypatch, *days_ago: int) -> list[int]:
    """Each time a person's levels are saved for a project (a handoff, a learning track),
    date it on the next of `days_ago`. Returns what is left, to check they were all used."""
    left = list(days_ago)
    capture = baselines.capture_baselines

    def dated(user_id, levels, demand_id):
        with monkeypatch.context() as m:
            m.setattr(baselines, "now_iso", lambda day=left.pop(0): at(day))
            capture(user_id, levels, demand_id)

    monkeypatch.setattr(baselines, "capture_baselines", dated)
    return left


def test_the_decision_waits_for_the_client_resume(manager, neha):  # noqa: F811
    hand_off(manager)
    refused = decide(manager, outcome="started", startedOn=TODAY.isoformat())
    assert refused.status_code == 400 and "after the client resume" in refused.text
    assert query_one("SELECT COUNT(*) n FROM client_decisions")["n"] == 0
    run = query_one("SELECT status FROM agent_runs WHERE agent = 'client_decision' ORDER BY rowid DESC LIMIT 1")
    assert run["status"] == "refused"                                    # recorded like any refused run


def test_started_on_the_project_closes_the_case_with_both_times(manager, neha, leadership):  # noqa: F811
    cleared(manager, neha)
    move_dates(30, 9)
    case = manager.get(PATH).json()
    assert case["case"]["stage"] == "resume_ready" and case["case"]["nextAction"] == "Generate the client resume"
    assert case["times"] == {"timeToReadinessDays": 21, "timeToDeploymentDays": None}
    manager.post("/api/project-demand/generate-client-resume", json={"employeeId": NEHA, "demandId": DEMAND})
    assert manager.get(PATH).json()["case"]["nextAction"] == "Record the client interview, or the client's decision"

    started = (TODAY - timedelta(days=2)).isoformat()
    made = decide(manager, outcome="started", startedOn=started)
    assert made.status_code == 200, made.text
    assert (made.json()["timeToReadinessDays"], made.json()["timeToDeploymentDays"]) == (21, 28)
    case = manager.get(PATH).json()
    assert (case["case"]["stage"], case["case"]["stageLabel"], case["case"]["waitingFor"]) == ("started", "On the project", "nobody")
    assert case["case"]["waitingName"] is None and case["case"]["daysInStage"] == 2
    assert case["decision"]["recordedBy"] == "user_2" and case["decision"]["startedOn"] == started
    assert [t["label"] for t in case["timeline"]][-3:] == ["Client resume ready", "Client resume made", "Started on the project"]
    assert all(t["reached"] for t in case["timeline"])
    assert not any(c["userId"] == NEHA for c in manager.get("/api/workflow/cases").json()["cases"]
                   if c["waitingFor"] == "manager")                     # nothing waits on the manager any more

    overview = leadership.get("/api/analytics/leadership").json()
    assert overview["pipeline"]["started"] == 1
    assert overview["times"] == {
        "readiness": {"cases": 1, "medianDays": 21, "fastestDays": 21, "slowestDays": 21},
        "deployment": {"cases": 1, "medianDays": 28, "fastestDays": 28, "slowestDays": 28},
        "decisions": {"started": 1, "notSelected": 0},
    }
    context = analytics.org_context()
    assert "Time to readiness (handoff to sign-off as cleared): median 21 days over 1 case" in context
    assert "Time to deployment (handoff to starting on the project): median 28 days over 1 case" in context
    assert "started on the client's project 1" in context

    again = decide(manager, outcome="not_selected", note="Changed their mind.")
    assert again.status_code == 400 and "already recorded" in again.text


def test_the_times_count_from_the_first_handoff_not_the_track(manager, neha, leadership, monkeypatch):  # noqa: F811
    """Giving the learning track saves the levels again, days after the handoff. That later
    save must not move the day the two times count from."""
    left = dated_captures(monkeypatch, 30, 25)                          # handed off, then the track
    cleared(manager, neha)
    assert left == []                                                   # both saves happened
    move_signoff(9)
    progress = journey.case_progress(NEHA, DEMAND)
    assert (progress["handedOffAt"], progress["lastCapturedAt"]) == (at(30), at(25))
    assert talent.active_shortlist(NEHA)["shortlistedAt"] == at(25)     # the last save still names the active project

    case = manager.get(PATH).json()
    assert case["times"] == {"timeToReadinessDays": 21, "timeToDeploymentDays": None}
    assert next(t["at"] for t in case["timeline"] if t["label"] == "Handed off")[:10] == at(30)[:10]
    manager.post("/api/project-demand/generate-client-resume", json={"employeeId": NEHA, "demandId": DEMAND})
    made = decide(manager, outcome="started", startedOn=(TODAY - timedelta(days=2)).isoformat())
    assert made.status_code == 200, made.text
    assert (made.json()["timeToReadinessDays"], made.json()["timeToDeploymentDays"]) == (21, 28)
    times = leadership.get("/api/analytics/leadership").json()["times"]
    assert (times["readiness"]["medianDays"], times["deployment"]["medianDays"]) == (21, 28)


def test_a_repeat_handoff_keeps_the_first_day_and_makes_the_project_active(manager, monkeypatch):
    """Handed off to one project, then another, then the first again: the first project is
    the active one again, and each project still counts from its own first handoff."""
    other = "OPP-1001"
    left = dated_captures(monkeypatch, 30, 20, 10)
    for demand in (DEMAND, other, DEMAND):
        answer = manager.post("/api/project-demand/handoff-skillgap", json={"employeeId": NEHA, "demandId": demand})
        assert answer.status_code == 200, answer.text
    assert left == []
    assert talent.active_shortlist(NEHA)["demand"]["id"] == DEMAND
    assert talent.active_shortlist(NEHA)["shortlistedAt"] == at(10)
    first, second = journey.case_progress(NEHA, DEMAND), journey.case_progress(NEHA, other)
    assert (first["handedOffAt"], first["lastCapturedAt"]) == (at(30), at(10))
    assert (second["handedOffAt"], second["lastCapturedAt"]) == (at(20), at(20))


def test_not_selected_needs_what_the_client_said(manager, neha):  # noqa: F811
    cleared(manager, neha)
    refused = decide(manager, outcome="not_selected", note="  ")
    assert refused.status_code == 400 and "note is needed" in refused.text
    made = decide(manager, outcome="not_selected", note="They chose someone with more Gemini work.")
    assert made.status_code == 200 and made.json()["timeToDeploymentDays"] is None
    case = manager.get(PATH).json()["case"]
    assert (case["stage"], case["waitingFor"]) == ("not_selected", "nobody")
    assert case["timeToDeploymentDays"] is None and case["timeToReadinessDays"] == 0


@pytest.mark.parametrize("body, why", [
    ({"outcome": "hired"}, "Choose the client's decision"),
    ({"outcome": "started"}, "YYYY-MM-DD"),
    ({"outcome": "started", "startedOn": "2026-02-30"}, "not a real date"),
    ({"outcome": "started", "startedOn": (TODAY + timedelta(days=1)).isoformat()}, "cannot be in the future"),
    ({"outcome": "started", "startedOn": (TODAY - timedelta(days=20)).isoformat()}, "before the manager's sign-off"),
    ({"outcome": "started", "startedOn": TODAY.isoformat(), "note": "x" * 1001}, "at most 1000"),
])
def test_what_is_not_a_decision_is_refused(manager, neha, body, why):  # noqa: F811
    cleared(manager, neha)
    move_dates(30, 9)
    answer = decide(manager, **body)
    assert answer.status_code == 400 and why in answer.text, answer.text


def test_who_may_record_it(manager, neha, ld):  # noqa: F811
    cleared(manager, neha)
    assert decide(neha, outcome="started", startedOn=TODAY.isoformat()).status_code == 403     # not a manager
    other = sign_in("mgr_2")                                                                     # not Neha's manager
    assert decide(other, outcome="started", startedOn=TODAY.isoformat()).status_code == 403
    assert TestClient(app).post(f"{PATH}/decision", json={"outcome": "started"}).status_code == 401
    assert ld.post(f"/api/workflow/cases/{NEHA}/OPP-1016/decision",
                   json={"outcome": "started", "startedOn": TODAY.isoformat()}).status_code == 404   # no such case
    assert decide(ld, outcome="started", startedOn=TODAY.isoformat()).status_code == 200


def test_nobody_records_it_on_their_own_case(manager):
    marcus = {"id": "user_2", "role": "manager", "name": "Marcus"}
    with pytest.raises(Exception) as refused:
        orchestrator.record_decision(marcus, "user_2", DEMAND, {"outcome": "started"})
    assert "your own case" in str(refused.value)


def test_a_flagged_output_holds_the_decision(manager, neha):  # noqa: F811
    cleared(manager, neha)
    run = query_one("SELECT id FROM agent_runs WHERE userId = ? AND demandId = ? AND agent = 'post_training_check' "
                    "ORDER BY rowid DESC LIMIT 1", (NEHA, DEMAND))["id"]
    execute("UPDATE agent_runs SET verdict = 'needs_review', reviewedAt = NULL WHERE id = ?", (run,))
    held = decide(manager, outcome="started", startedOn=TODAY.isoformat())
    assert held.status_code == 409 and held.json()["needsReview"] == [run]
    manager.post(f"/api/workflow/runs/{run}/review", json={"note": "Checked the readiness figures by hand."})
    assert decide(manager, outcome="started", startedOn=TODAY.isoformat()).status_code == 200


def test_the_times_are_counted_in_calendar_days_and_only_where_reached():
    base = {"handedOffAt": "2026-11-01T23:30:00.000Z"}
    assert deployment.times(base) == {"timeToReadinessDays": None, "timeToDeploymentDays": None}
    not_ready = {**base, "check": {"status": "not_ready", "signedOffAt": "2026-11-20T08:00:00.000Z"}}
    assert deployment.times(not_ready)["timeToReadinessDays"] is None          # signed off, but not cleared
    done = {**base, "check": {"status": "cleared", "signedOffAt": "2026-11-20T00:10:00.000Z"},
            "decision": {"outcome": "started", "startedOn": "2026-11-25"}}
    assert deployment.times(done) == {"timeToReadinessDays": 19, "timeToDeploymentDays": 24}
    summary = deployment.summary([done, {**done, "check": {"status": "cleared", "signedOffAt": "2026-11-11"},
                                         "decision": {"outcome": "not_selected"}}, base])
    assert summary["readiness"] == {"cases": 2, "medianDays": 15, "fastestDays": 10, "slowestDays": 19}
    assert summary["deployment"] == {"cases": 1, "medianDays": 24, "fastestDays": 24, "slowestDays": 24}
    assert summary["decisions"] == {"started": 1, "notSelected": 1}
    assert deployment.summary([])["readiness"] == {"cases": 0, "medianDays": None, "fastestDays": None, "slowestDays": None}


def test_leaders_see_counts_and_days_only(manager, neha, leadership):  # noqa: F811
    cleared(manager, neha)
    decide(manager, outcome="started", startedOn=TODAY.isoformat())
    times = sign_in(ACCOUNTS["manager"]).get("/api/analytics/leadership").json()["times"]
    assert "Neha" not in str(times) and NEHA not in str(times)
