"""The client interview on a case, as the client tells it to someone on our side: its rules,
who may record it, the reader of the client's e-mail, and the pass rate."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app import config
from backend.app.database import execute, query_one
from backend.app.main import app
from backend.app.services import interviews, orchestrator, verifier
from backend.app.repositories import catalog

from .test_agent_flow import DEMAND, NEHA, neha, submit  # noqa: F401
from .test_background import LATER, wait_for
from .test_client_decisions import PATH, at, cleared, decide, move_dates, sign_in

TODAY = date.today()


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


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def interview(client, **body):
    return client.post(f"{PATH}/interview", json=body)


def read(client, text: str, headers: dict | None = None):
    return client.post(f"{PATH}/interview/read", json={"text": text}, headers=headers or {})


def resume_made(manager, neha):  # noqa: F811
    """Neha cleared 9 days ago after a handoff 30 days ago, and her client resume made 8 days ago."""
    cleared(manager, neha)
    move_dates(30, 9)
    made = manager.post("/api/project-demand/generate-client-resume", json={"employeeId": NEHA, "demandId": DEMAND})
    assert made.status_code == 200, made.text
    execute("UPDATE agent_runs SET startedAt = ?, finishedAt = ? WHERE userId = ? AND demandId = ? AND agent = 'client_resume'",
            (at(8, "11:00:00"), at(8, "11:00:05"), NEHA, DEMAND))


EMAIL = (
    "Hi Marcus,\n\nThank you for putting Neha forward. We interviewed her on {day}.\n"
    "Unfortunately she was not selected after the technical round. Her Gemini API Integration answers were weak, "
    "and she needs more work on Enterprise TypeScript Development.\n\nRegards,\nPriya"
)


# --------------------------------------------------------------------------- #
# Recording
# --------------------------------------------------------------------------- #

def test_the_interview_waits_for_the_client_resume(manager, neha):  # noqa: F811
    from .test_agent_flow import hand_off
    hand_off(manager)
    refused = interview(manager, outcome="passed", heldOn=ago(1))
    assert refused.status_code == 400 and "after the client resume" in refused.text
    assert query_one("SELECT COUNT(*) n FROM client_interviews")["n"] == 0
    run = query_one("SELECT status FROM agent_runs WHERE agent = 'client_interview' ORDER BY rowid DESC LIMIT 1")
    assert run["status"] == "refused"                                    # recorded like any refused run


def test_a_passed_interview_is_kept_and_shown_on_the_case(manager, neha, leadership):  # noqa: F811
    resume_made(manager, neha)
    assert manager.get(PATH).json()["case"]["nextAction"] == "Record the client interview, or the client's decision"

    saved = interview(manager, outcome="passed", heldOn=ago(5), feedback="  Strong on the architecture questions.  ",
                      weakSkills="Gemini API Integration, gemini api integration, Kotlin Multiplatform")
    assert saved.status_code == 200, saved.text
    kept = saved.json()["interview"]
    assert kept["outcome"] == "passed" and kept["heldOn"] == ago(5)
    assert kept["feedback"] == "Strong on the architecture questions."
    assert kept["weakSkills"] == ["Gemini API Integration", "Kotlin Multiplatform"]     # once each; unknown kept as written
    assert kept["recordedBy"] == "user_2" and "readRunId" not in kept

    case = manager.get(PATH).json()
    assert case["interview"]["id"] == kept["id"]
    assert {"label": "Client interview: passed", "at": ago(5), "reached": True} in case["timeline"]
    assert case["case"]["nextAction"] == "Record the client's decision: started on the project, or not selected"
    held = date.fromisoformat(ago(5))
    assert f"Client interview passed on {held.day} {held.strftime('%b %Y')}" in case["case"]["notes"]
    listed = next(c for c in manager.get("/api/workflow/cases").json()["cases"] if c["userId"] == NEHA)
    assert listed["interview"]["outcome"] == "passed"

    again = interview(manager, outcome="not_passed", heldOn=ago(4), feedback="Changed our minds.")
    assert again.status_code == 400 and "already recorded" in again.text
    assert interview(manager, outcome="passed", heldOn=ago(5)).status_code == 400

    # Leadership sees the pass rate, counted from the records, and the analytics chat reads it too.
    rate = leadership.get("/api/analytics/leadership").json()["interviews"]
    assert rate["recorded"] >= 1 and rate["passed"] >= 1
    assert rate["passRatePct"] == round(100 * rate["passed"] / rate["recorded"])


def test_a_failed_interview_leaves_only_not_selected(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    needs_note = interview(manager, outcome="not_passed", heldOn=ago(3))
    assert needs_note.status_code == 400 and "a note is needed" in needs_note.text
    assert interview(manager, outcome="not_passed", heldOn=ago(3),
                     feedback="Not enough hands-on time with their platform.").status_code == 200
    assert manager.get(PATH).json()["case"]["nextAction"] == \
        "Record the client's decision: the interview was not passed, so not selected"

    started = decide(manager, outcome="started", startedOn=ago(1))
    assert started.status_code == 400 and "not passed, so they cannot have started" in started.text
    assert decide(manager, outcome="not_selected", note="The client chose another candidate.").status_code == 200
    timeline = [t["label"] for t in manager.get(PATH).json()["timeline"]]
    assert timeline[-2:] == ["Client interview: not passed", "Not selected by the client"]


def test_the_start_date_follows_the_interview(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    assert interview(manager, outcome="passed", heldOn=ago(3)).status_code == 200
    early = decide(manager, outcome="started", startedOn=ago(4))
    assert early.status_code == 400 and f"before the client interview on {ago(3)}" in early.text
    assert decide(manager, outcome="started", startedOn=ago(3)).status_code == 200


def test_the_interview_comes_before_the_decision(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    assert decide(manager, outcome="not_selected", note="The client filled the role elsewhere.").status_code == 200
    late = interview(manager, outcome="passed", heldOn=ago(1))
    assert late.status_code == 400 and "the interview comes before it" in late.text
    # A case decided without an interview shows no interview step.
    assert not any(t["label"].startswith("Client interview") for t in manager.get(PATH).json()["timeline"])


@pytest.mark.parametrize("body, why", [
    ({"heldOn": "{2}"}, "passed or not passed"),
    ({"outcome": "maybe", "heldOn": "{2}"}, "passed or not passed"),
    ({"outcome": "passed"}, "written YYYY-MM-DD"),
    ({"outcome": "passed", "heldOn": "03/12/2026"}, "written YYYY-MM-DD"),
    ({"outcome": "passed", "heldOn": "2026-02-30"}, "not a real date"),
    ({"outcome": "passed", "heldOn": "{-1}"}, "cannot be in the future"),
    ({"outcome": "passed", "heldOn": "{9}"}, "before the client resume was made"),
    ({"outcome": "passed", "heldOn": "{2}", "feedback": "x" * 1001}, "at most 1000 characters"),
    ({"outcome": "passed", "heldOn": "{2}", "weakSkills": 5}, "as names"),
    ({"outcome": "passed", "heldOn": "{2}", "weakSkills": [f"Skill {i}" for i in range(11)]}, "at most 10 skills"),
    ({"outcome": "passed", "heldOn": "{2}", "weakSkills": ["y" * 81]}, "at most 80 characters"),
])
def test_what_is_not_an_interview_is_refused(manager, neha, body, why):  # noqa: F811
    resume_made(manager, neha)
    body = {k: (ago(int(v[1:-1])) if isinstance(v, str) and v.startswith("{") else v) for k, v in body.items()}
    answer = interview(manager, **body)
    assert answer.status_code == 400 and why in answer.text, answer.text
    assert query_one("SELECT COUNT(*) n FROM client_interviews")["n"] == 0


def test_who_may_record_and_read_it(manager, neha, ld):  # noqa: F811
    resume_made(manager, neha)
    body = {"outcome": "passed", "heldOn": ago(2)}
    assert interview(neha, **body).status_code == 403                                   # not a manager
    other = sign_in("mgr_2")                                                            # not Neha's manager
    assert interview(other, **body).status_code == 403
    assert read(neha, EMAIL.format(day=ago(2))).status_code == 403
    assert read(other, EMAIL.format(day=ago(2))).status_code == 403
    assert TestClient(app).post(f"{PATH}/interview", json=body).status_code == 401
    assert TestClient(app).post(f"{PATH}/interview/read", json={"text": "Hello"}).status_code == 401
    assert ld.post(f"/api/workflow/cases/{NEHA}/OPP-1016/interview", json=body).status_code == 404   # no such case
    assert ld.post(f"/api/workflow/cases/{NEHA}/OPP-1016/interview/read", json={"text": "Hello"}).status_code == 404
    assert interview(ld, **body).status_code == 200


def test_nobody_records_or_reads_it_on_their_own_case(manager):
    marcus = {"id": "user_2", "role": "manager", "name": "Marcus"}
    for act in (lambda: orchestrator.record_interview(marcus, "user_2", DEMAND, {"outcome": "passed"}),
                lambda: orchestrator.read_interview_feedback(marcus, "user_2", DEMAND, "We interviewed him.")):
        with pytest.raises(Exception) as refused:
            act()
        assert "your own case" in str(refused.value)


def test_a_flagged_output_holds_the_interview(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    run = query_one("SELECT id FROM agent_runs WHERE userId = ? AND demandId = ? AND agent = 'post_training_check' "
                    "ORDER BY rowid DESC LIMIT 1", (NEHA, DEMAND))["id"]
    execute("UPDATE agent_runs SET verdict = 'needs_review', reviewedAt = NULL WHERE id = ?", (run,))
    held = interview(manager, outcome="passed", heldOn=ago(2))
    assert held.status_code == 409 and held.json()["needsReview"] == [run]
    manager.post(f"/api/workflow/runs/{run}/review", json={"note": "Checked the readiness figures by hand."})
    assert interview(manager, outcome="passed", heldOn=ago(2)).status_code == 200


# --------------------------------------------------------------------------- #
# What the client found weak, back into learning
# --------------------------------------------------------------------------- #

DOCKER = "sk_28"


def gaps(client) -> dict[str, list[str]]:
    """Neha's gaps, as every agent reads them: name -> the reasons for it."""
    return {g["skillName"]: g["sources"] for g in client.get(f"/api/users/{NEHA}/skillgap-assessment").json()["gaps"]}


def prove(neha, manager, skill_id: str) -> None:  # noqa: F811
    proof = submit(neha, skill_id)
    assert manager.post("/api/validation", json={"evidenceId": proof, "status": "approved", "comment": "ok"}).status_code == 200


def test_what_the_client_found_weak_becomes_a_gap_a_draft_and_a_message(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    prove(neha, manager, DOCKER)                        # shown before the interview: the client's word is later
    saved = interview(manager, outcome="passed", heldOn=ago(2), weakSkills="Docker, Kotlin Multiplatform")
    assert saved.status_code == 200, saved.text

    # Docker is one of Neha's gaps now, for the client's reason; a name the catalogue lacks is not.
    assert "client interview" in gaps(neha)["Docker"]
    assert "Kotlin Multiplatform" not in gaps(neha)

    # The orchestrator took its own step, once: a track drafted for the manager, and Neha told.
    step = query_one("SELECT status FROM case_steps WHERE userId = ? AND demandId = ? AND step = 'client_feedback'",
                     (NEHA, DEMAND))
    assert step["status"] == "done"
    draft = query_one("SELECT triggeredBy, status, output FROM agent_runs WHERE agent = 'track_builder' "
                      "AND userId = ? AND demandId = ? ORDER BY rowid DESC LIMIT 1", (NEHA, DEMAND))
    assert draft["triggeredBy"] is None and draft["status"] == "succeeded"
    told = query_one("SELECT title, message FROM reminders WHERE userId = ? ORDER BY rowid DESC LIMIT 1", (NEHA,))
    assert told["title"].startswith("The client's feedback from your")
    assert told["message"].startswith("The client found Docker weak, so it is now among your gaps.")
    assert "Kotlin" not in told["message"]
    assert orchestrator.move_on(NEHA, DEMAND) == []                       # not twice

    # The manager's project track starts with it, and the verifier counts it as a gap.
    track = manager.post("/api/learning-plan/suggest", json={"userId": NEHA, "demandId": DEMAND}).json()
    assert track["gaps"][0]["skillName"] == "Docker" and "client interview" in track["gaps"][0]["sources"]
    assert track["steps"][0]["skillFocus"] == "Docker"
    assert track["verification"]["verdict"] == "passed", track["verification"]

    # Proof a manager approves after the interview closes it.
    prove(neha, manager, DOCKER)
    assert "client interview" not in gaps(neha).get("Docker", [])
    assert orchestrator.move_on(NEHA, DEMAND) == []


def test_an_interview_with_nothing_weak_takes_no_step(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    assert interview(manager, outcome="passed", heldOn=ago(2)).status_code == 200
    assert query_one("SELECT COUNT(*) n FROM case_steps WHERE step = 'client_feedback'")["n"] == 0
    assert not any("client interview" in s for s in gaps(neha).values())


def test_only_that_clients_weak_skills_shape_its_project_track(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    execute("INSERT INTO client_interviews (id, userId, demandId, heldOn, outcome, weakSkills, recordedBy, recordedAt) "
            "SELECT 'int_other', ?, id, ?, 'passed', '[\"Docker\"]', 'user_2', ? FROM project_demands "
            "WHERE id != ? LIMIT 1", (NEHA, ago(20), at(20), DEMAND))
    assert "client interview" in gaps(neha)["Docker"]                     # a gap wherever it was found
    track = manager.post("/api/learning-plan/suggest", json={"userId": NEHA, "demandId": DEMAND}).json()
    assert not any("client interview" in g["sources"] for g in track["gaps"])  # not this project's client


def test_the_client_resume_is_ready_on_the_day_it_was_signed_off(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    execute("UPDATE learning_plans SET completedAt = ? WHERE userId = ? AND demandId = ?", (at(12), NEHA, DEMAND))
    timeline = {t["label"]: t for t in manager.get(PATH).json()["timeline"]}
    assert timeline["Client resume ready"] == {"label": "Client resume ready", "at": at(9, "16:00:00"), "reached": True}
    # A track that ended after the sign-off (an override) makes it ready only then.
    execute("UPDATE learning_plans SET completedAt = ? WHERE userId = ? AND demandId = ?", (at(5), NEHA, DEMAND))
    timeline = {t["label"]: t for t in manager.get(PATH).json()["timeline"]}
    assert timeline["Client resume ready"]["at"] == at(5)


# --------------------------------------------------------------------------- #
# Reading the client's e-mail
# --------------------------------------------------------------------------- #

def test_the_email_is_read_by_rules_without_the_model_and_nothing_is_kept(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    answer = read(manager, EMAIL.format(day=ago(4)))
    assert answer.status_code == 200, answer.text
    reading = answer.json()["reading"]
    assert reading["_fallback"] is True                                  # no model in the tests
    assert reading["outcome"] == "not_passed"
    assert reading["outcomeQuote"] == "Unfortunately she was not selected after the technical round."
    assert reading["heldOn"] == ago(4)
    assert reading["weakSkills"] == ["Gemini API Integration", "Enterprise TypeScript Development"]
    assert reading["summary"] == ""                                      # a person writes what the client said
    assert reading["verification"]["verdict"] == "passed"
    assert reading["runId"]
    assert query_one("SELECT COUNT(*) n FROM client_interviews")["n"] == 0
    run = query_one("SELECT agent, usedFallback, verdict FROM agent_runs WHERE id = ?", (reading["runId"],))
    assert (run["agent"], run["usedFallback"], run["verdict"]) == ("interview_reader", 1, "passed")

    # The person saves the form, naming the reading it started from; a reading of nothing is refused.
    body = {"outcome": "not_passed", "heldOn": reading["heldOn"], "feedback": "Weak on two of the project's skills.",
            "weakSkills": reading["weakSkills"]}
    wrong = interview(manager, **body, readRunId="run_not_there")
    assert wrong.status_code == 400 and "not one of this case" in wrong.text
    kept = interview(manager, **body, readRunId=reading["runId"]).json()["interview"]
    assert kept["readRunId"] == reading["runId"] and kept["weakSkills"] == reading["weakSkills"]


def test_the_reading_needs_an_email(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    assert read(manager, "   ").status_code == 400
    assert read(manager, "x" * (interviews.TEXT_LIMIT + 1)).status_code == 400


def model_says(monkeypatch, reading: dict) -> None:
    monkeypatch.setattr(interviews.ai, "generate_json", lambda *a, **k: reading)


def test_the_model_reading_keeps_only_what_the_email_says(manager, neha, monkeypatch):  # noqa: F811
    resume_made(manager, neha)
    model_says(monkeypatch, {
        "outcome": "passed", "outcomeQuote": "She impressed the whole panel.",                  # not in the e-mail
        "heldOn": ago(20),                                                                    # not a day it gives
        "weakSkills": ["Gemini API Integration", "Kubernetes"],                               # one it does not name
        "summary": "Scored 9 out of 10 on design.",                                           # a figure it lacks
    })
    reading = read(manager, EMAIL.format(day=ago(4))).json()["reading"]
    assert "_fallback" not in reading
    assert reading["outcome"] == "unclear" and reading["outcomeQuote"] == ""
    assert reading["heldOn"] == "" and reading["summary"] == ""
    assert reading["weakSkills"] == ["Gemini API Integration"]
    assert reading["verification"]["verdict"] == "fixed"
    assert {c["name"] for c in reading["verification"]["checks"] if c["result"] == "fixed"} == {
        "The result is said in the e-mail", "Weak skills are named in the e-mail",
        "The day is one the e-mail gives", "The summary says only what the e-mail does"}


def test_a_good_model_reading_passes_as_it_is(manager, neha, monkeypatch):  # noqa: F811
    resume_made(manager, neha)
    model_says(monkeypatch, {
        "outcome": "not_passed", "outcomeQuote": "she was not selected after the technical round",
        "heldOn": ago(4), "weakSkills": ["Gemini API Integration"],
        "summary": "The client found her answers on one of the project's skills weak.",
    })
    reading = read(manager, EMAIL.format(day=ago(4))).json()["reading"]
    assert reading["verification"]["verdict"] == "passed"
    assert (reading["outcome"], reading["heldOn"], reading["weakSkills"]) == ("not_passed", ago(4), ["Gemini API Integration"])


def test_words_that_say_the_opposite_leave_the_result_open():
    text = "Thanks. Sadly he was not selected for the role."
    out, v = verifier.interview_reading(
        {"outcome": "passed", "outcomeQuote": "selected for the role", "heldOn": "", "weakSkills": [], "summary": ""},
        text, catalog.get_skills(), TODAY)
    assert out["outcome"] == "unclear" and v.verdict == "fixed"         # "selected for the role" is inside a refusal
    out, v = verifier.interview_reading(
        {"outcome": "passed", "outcomeQuote": "he was not selected", "heldOn": "", "weakSkills": [], "summary": ""},
        text, catalog.get_skills(), TODAY)
    assert out["outcome"] == "unclear" and "opposite" in v.checks[0].detail


def test_a_day_ahead_is_cleared():
    ahead = TODAY + timedelta(days=3)
    out, v = verifier.interview_reading(
        {"outcome": "unclear", "outcomeQuote": "", "heldOn": ahead.isoformat(), "weakSkills": [], "summary": ""},
        f"The interview is set for {ahead.isoformat()}.", catalog.get_skills(), TODAY)
    assert out["heldOn"] == "" and v.verdict == "fixed"


def test_reading_in_the_background(manager, neha):  # noqa: F811
    resume_made(manager, neha)
    started = read(manager, EMAIL.format(day=ago(4)), headers=LATER)
    assert started.status_code == 202, started.text
    job = started.json()["job"]
    assert job["action"] == "read_interview" and job["label"] == "Reading the client's e-mail"
    done = wait_for(manager, job["id"])
    assert done["status"] == "succeeded" and done["result"]["reading"]["outcome"] == "not_passed"


# --------------------------------------------------------------------------- #
# How the e-mail's words and days are read, and the pass rate
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text, outcome", [
    ("Great news: she has been selected for the project. Please proceed with onboarding.", "passed"),
    ("He cleared the interview and we are happy to proceed.", "passed"),
    ("We regret to inform you that he did not clear the technical round.", "not_passed"),
    ("Thanks, but we will not be moving forward with this candidate.", "not_passed"),
    ("She was not selected; the role went to someone with more cloud time.", "not_passed"),
    ("We will get back to you next week.", "unclear"),
])
def test_how_a_client_says_it(text, outcome):
    assert interviews.said(text)[0] == outcome


def test_the_days_an_email_gives():
    today = date(2026, 12, 15)
    days = interviews.days_in("Held 3 December 2026, then Dec 9, then 2026-12-10, and 4/12/2026. Marketing 12 slides.",
                              today)
    assert days == [date(2026, 12, 3), date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 4), date(2026, 4, 12)]
    assert interviews.days_in("On 20 December", today) == [date(2025, 12, 20)]           # no year, and still ahead
    assert interviews.days_in("On 31 February 2026", today) == []


def test_the_pass_rate_counts_only_recorded_interviews():
    cases = [
        {"interview": {"outcome": "passed"}, "resumeAt": "x"},
        {"interview": {"outcome": "passed"}, "resumeAt": "x"},
        {"interview": {"outcome": "not_passed"}, "resumeAt": "x"},
        {"interview": None, "resumeAt": "x"},                                # a resume, no interview recorded
        {"interview": None, "resumeAt": None},                               # not that far yet
    ]
    assert interviews.summary(cases) == {"recorded": 3, "passed": 2, "notPassed": 1, "passRatePct": 67, "notRecorded": 1}
    assert interviews.summary([])["passRatePct"] is None


@pytest.mark.parametrize("sentence", [
    "He was a little light on Gemini API Integration, so please keep that in mind.",
    "Her Gemini API Integration is rusty.",
    "Not enough hands-on time with Gemini API Integration.",
])
def test_the_ways_a_client_names_a_weak_skill(sentence):
    """Read by rules, so these come through even when no model answers."""
    reading = interviews._read_by_rules(f"We interviewed her on 9 December 2026 and she did well. {sentence}",
                                        date(2026, 12, 15))
    assert reading["weakSkills"] == ["Gemini API Integration"]


@pytest.mark.parametrize("text, held", [
    ("We met Lalit on 11 December 2026. Unfortunately he was not selected.", "2026-12-11"),
    ("Thanks. The technical round on Dec 9 went well; we are happy to go ahead.", "2026-12-09"),
    ("He did well and starts with us. Sent 10 December 2026.", "2026-12-10"),          # the only day given
    ("Sent 10 December 2026, about the role we opened on 1 December 2026: he did well.", ""),  # two, none for the meeting
])
def test_the_day_read_by_rules(text, held):
    assert interviews._read_by_rules(text, date(2026, 12, 15))["heldOn"] == held
