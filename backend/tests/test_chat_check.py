"""A model-written chat answer or briefing is checked by rules, with no second model:
every percentage, score, count, date and person it names must be in the records it was
written from. Anything else is shown to a person; the answer is never changed."""
from __future__ import annotations

from backend.app.database import query_one
from backend.app.repositories import users
from backend.app.services.verifier import chat_answer

from .test_agent_flow import NEHA, neha  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import saved_database  # noqa: F401
from .test_orchestrator import sign_in

RECORDS = ("Employee: Neha Kapoor\nLevel-1 score 72.6%\nReact: Baseline Level 2/5 (Target 4/5)\n"
           "Client interview 2027-01-20\nTrack: 2 of 5 steps done")
PEOPLE = ["Neha Kapoor", "Priya Sharma"]


def check(answer: str):
    return chat_answer(answer, RECORDS, PEOPLE)


def test_figures_dates_and_names_from_the_records_pass():
    v = check("Neha Kapoor scored 73% on her Level-1 (rounded), has done 2 of 5 steps, "
              "and her interview is on 20 January 2027 - or January 20, 2027.")
    assert v.verdict == "passed" and "in the records" in v.checks[0].detail


def test_what_the_records_do_not_hold_is_listed_for_a_person():
    v = check("Your readiness is 87%, you scored 91 out of 100, you finished 3 of 5 steps, "
              "Priya Sharma is ahead of you, and the interview moved to 2027-02-03.")
    assert v.verdict == "needs_review"
    detail = v.checks[0].detail
    for figure in ("87%", "91 out of 100", "3 of 5", "Priya Sharma", "2027-02-03"):
        assert figure in detail, figure


def test_an_answer_with_nothing_to_check_passes_and_says_so():
    v = check("Practise React hooks with small components, then build a form with validation.")
    assert v.verdict == "passed" and v.checks[0].detail == "It names no figure, date or person to check."


def test_a_first_name_or_a_name_inside_a_word_is_not_taken_for_a_person():
    assert check("Priya is a common name; Priya Sharmaville is a town.").verdict == "passed"


def test_a_chat_answer_from_the_model_is_checked_and_left_as_it_is(saved_database, neha, gemini):  # noqa: F811
    said = "You are at 97% readiness and your interview is on 2031-05-05."
    gemini.reply_for = lambda path, body: said
    gemini.connect()
    answer = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"}).json()
    assert answer["response"] == said                                   # not changed
    assert answer["verification"]["verdict"] == "needs_review"
    assert "97%" in answer["verification"]["checks"][0]["detail"] and "2031-05-05" in answer["verification"]["checks"][0]["detail"]
    run = query_one("SELECT verdict, aiCalls FROM agent_runs WHERE agent = 'concierge_chat' ORDER BY rowid DESC LIMIT 1")
    assert (run["verdict"], run["aiCalls"]) == ("needs_review", 1)      # rules only: no second request


def test_a_chat_answer_true_to_the_records_passes(saved_database, neha, gemini):  # noqa: F811
    name = users.get_user_by_id(NEHA)["name"]
    gemini.reply_for = lambda path, body: f"{name}, keep going with your learning track."
    gemini.connect()
    answer = neha.post("/api/ai/orchestrator", json={"prompt": "Encourage me", "agent": "concierge"}).json()
    assert answer["verification"]["verdict"] == "passed"


def test_a_briefing_that_names_someone_outside_the_records_is_flagged(saved_database, manager, gemini):  # noqa: F811
    stranger = users.get_user_by_id("mgr_3")["name"]                   # a manager of another team
    gemini.reply_for = lambda path, body: f"Neha should pair with {stranger} on the next sprint."
    gemini.connect()
    made = manager.post("/api/manager/insight", json={"employeeId": NEHA}).json()
    assert made["verification"]["verdict"] == "needs_review" and stranger in made["verification"]["checks"][0]["detail"]


def test_an_answer_written_from_records_alone_is_not_checked(saved_database, neha):  # noqa: F811
    answer = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"}).json()
    assert "verification" not in answer


def test_the_agents_page_says_what_is_checked_on_chat_answers(saved_database):  # noqa: F811
    rows = {a["key"]: a for a in sign_in("sarah.jenkins@capabilityhub.ai").get("/api/workflow/agents").json()["agents"]}
    for key in ("skillgap_chat", "concierge_chat", "coach_chat", "analytics_chat", "manager_insight"):
        assert "percentage, score, date and person" in rows[key]["checks"]
