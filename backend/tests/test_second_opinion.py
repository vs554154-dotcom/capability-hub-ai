"""A second model's opinion on what rules cannot judge: AI-written answer keys, and the
facts in chat answers. Off by default; when on, a question whose key the two models
disagree on is replaced before anyone answers it, and a chat statement the records do not
hold is shown to a person - the answer itself is left as it is."""
from __future__ import annotations

import json

import pytest

from backend.app import config
from backend.app.database import query_all, query_one
from backend.app.services import questions, second_opinion

from .test_agent_flow import DEMAND, NEHA, hand_off, neha, start  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import saved_database  # noqa: F401
from .test_orchestrator import sign_in

CHECKER = "checker-model"
SKILLS = ["Java", "SQL", "Python"]


def mcq(skill: str, n: int) -> dict:
    return {"question": f"Model question {n} on {skill}?", "options": ["Right", "Wrong A", "Wrong B", "Wrong C"],
            "correctIndex": 0, "explanation": "Because.", "skillArea": skill}


def written_by_model(path: str, body: dict, skills: list[str] = SKILLS) -> str | None:
    if "structured Level-1 interview assessment" in json.dumps(body["contents"]):
        return json.dumps({"roleTitle": "Engineer", "mcqs": [mcq(s, n) for n, s in enumerate(skills, 1)],
                           "videoQuestions": [{"title": "Scenario", "question": "Explain it.", "keyRubrics": ["Depth"]}]})
    return None


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "SECOND_OPINION", True)
    monkeypatch.setattr(config, "SECOND_OPINION_MODEL", CHECKER)


def last_run(agent: str, user_id: str = NEHA) -> dict:
    return dict(query_one("SELECT * FROM agent_runs WHERE agent = ? AND userId = ? ORDER BY rowid DESC LIMIT 1", (agent, user_id)))


def test_it_is_off_unless_switched_on(saved_database, neha, gemini):  # noqa: F811
    gemini.reply_for = lambda path, body: written_by_model(path, body) or "{}"
    gemini.connect()
    start(neha, targetRole="Engineer", jobDescription="Java, SQL and Python")
    assert not second_opinion.enabled()
    assert len(gemini.requests) == 1                                     # the questions only
    assert not any(CHECKER in r["path"] for r in gemini.requests)


def test_a_question_the_second_model_answers_differently_is_replaced_before_anyone_answers(saved_database, neha, gemini, on):  # noqa: F811
    def reply(path, body):
        if CHECKER in path and "answer key" in json.dumps(body):
            return json.dumps({"answers": [0, 2, None]})                 # agrees on Java only
        return written_by_model(path, body) or "{}"
    gemini.reply_for = reply
    gemini.connect()
    made = start(neha, targetRole="Engineer", jobDescription="Java, SQL and Python")
    shown = [q["question"] for q in made["mcqs"]]
    assert shown[0] == "Model question 1 on Java?"
    bank = {b["question"] for s in ("SQL", "Python") for b in questions.for_skill(s)}
    assert shown[1] in bank and shown[2] in bank                         # replaced from the bank
    assert all("correctIndex" not in q for q in made["mcqs"])            # still no key in the browser
    stored = json.loads(query_one("SELECT content FROM skillgap_assessments WHERE id = ?", (made["id"],))["content"])
    assert [q.get("fromBank", False) for q in stored["mcqs"]] == [False, True, True]
    assert made["verification"]["verdict"] == "fixed"
    run = last_run("assessment_builder")
    assert (run["verdict"], run["aiCalls"], run["aiAnswered"]) == ("fixed", 2, 2)
    assert "SQL" in run["checks"] and "Python" in run["checks"]


def test_a_second_model_that_does_not_answer_decides_nothing(saved_database, neha, gemini, on):  # noqa: F811
    gemini.reply_for = lambda path, body: "not json" if CHECKER in path else (written_by_model(path, body) or "{}")
    gemini.connect()
    made = start(neha, targetRole="Engineer", jobDescription="Java, SQL and Python")
    assert [q["question"] for q in made["mcqs"]] == [f"Model question {n} on {s}?" for n, s in enumerate(SKILLS, 1)]
    check = next(c for c in made["verification"]["checks"] if c["name"].startswith("A second model"))
    assert check["result"] == "pass" and "did not answer" in check["detail"]


def test_a_doubtful_question_with_nothing_to_replace_it_goes_to_a_person(saved_database, neha, gemini, monkeypatch, on):  # noqa: F811
    skills = ["Java", "Underwater Basket Weaving", "SQL"]
    def reply(path, body):
        if CHECKER in path:
            asked = [line for line in json.loads(json.dumps(body))["contents"][0]["parts"][0]["text"].splitlines()
                     if line.startswith("Question ")]
            return json.dumps({"answers": [3 if "Basket" in q else 0 for q in asked]})
        return written_by_model(path, body, skills) or "{}"
    gemini.reply_for = reply
    gemini.connect()
    made = start(neha, targetRole="Engineer", jobDescription="Java and SQL")
    assert "Model question 2 on Underwater Basket Weaving?" in [q["question"] for q in made["mcqs"]]   # kept
    assert made["verification"]["verdict"] == "needs_review"


def test_a_chat_statement_the_records_do_not_hold_is_shown_and_the_answer_kept(saved_database, neha, gemini, on):  # noqa: F811
    said = "Neha holds Kubernetes at level 5 and scored 97% on her Level-1 assessment."
    def reply(path, body):
        if CHECKER in path:
            assert "=== RECORDS ===" in json.dumps(body) and "Neha" in json.dumps(body)
            return json.dumps({"unsupported": ["Kubernetes at level 5", "scored 97%"]})
        return said
    gemini.reply_for = reply
    gemini.connect()
    answer = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"}).json()
    assert answer["response"] == said                                   # left as it is
    assert answer["verification"]["verdict"] == "needs_review"
    second = next(c for c in answer["verification"]["checks"] if c["name"] == "Its statements are in the records")
    assert "Kubernetes at level 5" in second["detail"]
    rules = next(c for c in answer["verification"]["checks"] if c["name"].startswith("Its figures"))
    assert "97%" in rules["detail"]                                     # the rules catch the figure too
    run = last_run("concierge_chat")
    assert (run["verdict"], run["aiCalls"], run["aiAnswered"]) == ("needs_review", 2, 2)


def test_a_chat_answer_from_records_alone_needs_no_second_opinion(saved_database, neha, on):  # noqa: F811
    answer = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"}).json()
    assert "verification" not in answer
    assert last_run("concierge_chat")["verdict"] is None


def test_a_managers_insight_is_checked_too(saved_database, manager, gemini, on):  # noqa: F811
    gemini.reply_for = lambda path, body: json.dumps({"unsupported": []}) if CHECKER in path else "Neha is doing well."
    gemini.connect()
    made = manager.post("/api/manager/insight", json={"employeeId": NEHA}).json()
    assert made["insight"] == "Neha is doing well." and made["verification"]["verdict"] == "passed"


def test_the_agents_page_says_whether_the_second_opinion_is_on(saved_database, gemini, on):  # noqa: F811
    gemini.connect()
    overview = sign_in("sarah.jenkins@capabilityhub.ai").get("/api/workflow/agents").json()
    assert overview["secondOpinion"] == {"on": True, "model": CHECKER}
    rows = {a["key"]: a for a in overview["agents"]}
    assert rows["assessment_builder"]["secondOpinion"] and rows["concierge_chat"]["secondOpinion"]
    assert rows["client_resume"]["secondOpinion"] is None
