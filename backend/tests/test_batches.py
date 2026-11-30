"""Several at once, with the results put together: a candidate's spoken answers graded side
by side, and several candidates handed off to one project in one go. Each piece is still
its own agent run, ruled and checked as if done alone."""
from __future__ import annotations

import json
import re
import time
from collections import Counter

from backend.app.database import query_all, query_one
from backend.app.numeric import js_round
from backend.app.repositories import users

from .test_agent_flow import DEMAND, NEHA, hand_off, neha  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import saved_database  # noqa: F401

LATER = {"Prefer": "respond-async"}
WORDS = ("A careful answer that explains the design, the trade-offs, the failure modes and how it would be "
         "tested and monitored in production, with a concrete example from a recent project and the reasons "
         "for each choice made along the way. ")
SCORES = {"alpha": 70, "beta": 80, "gamma": 90}


def self_assessment(client) -> dict:
    made = client.post("/api/agent/generate-jd-assessment", json={
        "assessmentMode": "self_upskilling", "targetRole": "Engineer", "targetSkillsToUpgrade": "Java, SQL, Python"})
    assert made.status_code == 200, made.text
    return made.json()["assessment"]


def answers_for(assessment: dict) -> list[dict]:
    marks = list(SCORES)
    return [{"questionId": q["id"], "candidateAnswer": f"{marks[i % 3]} {WORDS}"}
            for i, q in enumerate(assessment["videoQuestions"])]


def grader(path, body):
    text = json.dumps(body)
    if "Evaluate this candidate's interview answer" not in text:
        return "{}"                                                # the questions: from the bank
    time.sleep(0.3)                                                # long enough for the grades to overlap
    mark = re.search(r"<<<\\n(alpha|beta|gamma)", text).group(1)
    return json.dumps({"overallScore": SCORES[mark], "technicalScore": SCORES[mark], "problemSolvingScore": 70,
                       "communicationScore": 70, "strengths": ["Clear structure", f"Depth on {mark}"],
                       "missingConcepts": ["Observability"], "feedback": "Good.", "recommendedLearning": []})


# --------------------------------------------------------------------------- #
# Grading several answers at once
# --------------------------------------------------------------------------- #

def test_several_answers_are_graded_side_by_side_and_put_together(saved_database, neha, gemini):  # noqa: F811
    gemini.reply_for = grader
    gemini.connect()
    assessment = self_assessment(neha)
    answers = answers_for(assessment)
    assert len(answers) >= 2
    graded = neha.post("/api/agent/evaluate-interview-answers", json={"assessmentId": assessment["id"], "answers": answers})
    assert graded.status_code == 200, graded.text
    body = graded.json()
    wanted = [SCORES[a["candidateAnswer"].split()[0]] for a in answers]
    assert set(body["evaluations"]) == {a["questionId"] for a in answers} and body["errors"] == {}
    assert [body["evaluations"][a["questionId"]]["overallScore"] for a in answers] == wanted
    stored = json.loads(query_one("SELECT evaluations FROM skillgap_assessments WHERE id = ?",
                                  (assessment["id"],))["evaluations"])
    assert set(stored) == {a["questionId"] for a in answers}          # every grade kept: none lost to another
    combined = body["combined"]
    assert (combined["graded"], combined["notGraded"], combined["counted"]) == (len(answers), 0, len(answers))
    assert combined["averageScore"] == js_round(sum(wanted) / len(wanted))
    assert combined["missingConcepts"] == ["Observability"] and combined["strengths"][0] == "Clear structure"
    assert combined["toReview"] == sum(bool(e.get("needsReview")) for e in body["evaluations"].values())
    runs = query_all("SELECT status FROM agent_runs WHERE agent = 'answer_grader' AND userId = ? ORDER BY rowid DESC LIMIT ?",
                     (NEHA, len(answers)))
    assert [r["status"] for r in runs] == ["succeeded"] * len(answers)  # each its own run


def test_without_a_model_the_grades_are_provisional_and_no_average_is_made(saved_database, neha):  # noqa: F811
    assessment = self_assessment(neha)
    answers = answers_for(assessment)
    combined = neha.post("/api/agent/evaluate-interview-answers",
                         json={"assessmentId": assessment["id"], "answers": answers}).json()["combined"]
    assert combined["averageScore"] is None and combined["counted"] == 0
    assert combined["provisional"] == combined["graded"] == len(answers)


def test_an_answer_that_cannot_be_graded_is_reported_and_the_others_stand(saved_database, neha):  # noqa: F811
    assessment = self_assessment(neha)
    answers = answers_for(assessment)[:1] + [{"questionId": "no-such-question", "candidateAnswer": WORDS}]
    body = neha.post("/api/agent/evaluate-interview-answers",
                     json={"assessmentId": assessment["id"], "answers": answers}).json()
    assert list(body["evaluations"]) == [answers[0]["questionId"]]
    assert body["errors"] == {"no-such-question": "Question not found."}


def test_grading_several_is_for_ones_own_assessment_and_the_input_is_checked_first(saved_database, neha, employee):  # noqa: F811
    assessment = self_assessment(neha)
    answers = answers_for(assessment)
    url = "/api/agent/evaluate-interview-answers"
    assert employee.post(url, json={"assessmentId": assessment["id"], "answers": answers}, headers=LATER).status_code in (403, 404)
    assert neha.post(url, json={"assessmentId": assessment["id"], "answers": []}).status_code == 400
    assert neha.post(url, json={"assessmentId": assessment["id"], "answers": answers[:1] * 2}).status_code == 400
    assert neha.post(url, json={"assessmentId": assessment["id"], "answers": [{"questionId": "x"}]}).status_code == 400
    assert query_one("SELECT COUNT(*) AS n FROM agent_jobs")["n"] == 0


def test_grading_several_can_run_in_the_background(saved_database, neha):  # noqa: F811
    assessment = self_assessment(neha)
    job = neha.post("/api/agent/evaluate-interview-answers", headers=LATER,
                    json={"assessmentId": assessment["id"], "answers": answers_for(assessment)}).json()["job"]
    assert job["label"] == "Grading the answers"
    done = neha.get(f"/api/jobs/{job['id']}").json()["job"]
    assert done["status"] == "succeeded" and done["result"]["combined"]["graded"] == len(assessment["videoQuestions"])


# --------------------------------------------------------------------------- #
# Handing off several candidates at once
# --------------------------------------------------------------------------- #

def others(n: int) -> list[str]:
    """Employees not yet handed off to anything."""
    rows = query_all(
        "SELECT id FROM users WHERE role = 'employee' AND id != ? AND id NOT IN "
        "(SELECT DISTINCT userId FROM skill_baselines) ORDER BY id LIMIT ?", (NEHA, n))
    return [r["id"] for r in rows]


def test_several_candidates_are_handed_off_in_one_go_with_the_results_put_together(saved_database, manager):  # noqa: F811
    hand_off(manager)                                                   # Neha already is
    fresh = others(2)
    a_manager = users.find_user_by_identifier("marcus.sterling@capabilityhub.ai")["id"]
    told = lambda who: query_one("SELECT COUNT(*) AS n FROM reminders WHERE userId = ?", (who,))["n"]  # noqa: E731
    neha_told = told(NEHA)
    done = manager.post("/api/project-demand/handoff-skillgap-many",
                        json={"demandId": DEMAND, "employeeIds": [NEHA, *fresh, a_manager]})
    assert done.status_code == 200, done.text
    body = done.json()
    status = {r["employeeId"]: r["status"] for r in body["results"]}
    assert status == {NEHA: "already", fresh[0]: "handed_off", fresh[1]: "handed_off", a_manager: "refused"}
    assert (body["handedOff"], body["already"], body["refused"]) == (2, 1, 1)
    assert told(NEHA) == neha_told                                      # not told twice
    assert all(told(e) >= 1 for e in fresh)
    missing = Counter(s for r in body["results"] if r["status"] == "handed_off" for s in r["missingSkills"])
    assert {m["skill"]: m["people"] for m in body["missingSkills"]} == dict(missing)
    assert [m["people"] for m in body["missingSkills"]] == sorted(missing.values(), reverse=True)
    runs = query_all("SELECT userId, status FROM agent_runs WHERE agent = 'handoff' ORDER BY rowid DESC LIMIT 3")
    assert sorted(r["status"] for r in runs) == ["refused", "succeeded", "succeeded"]   # each its own run


def test_handing_off_several_needs_a_manager_a_project_and_a_sensible_list(saved_database, manager, employee):  # noqa: F811
    url = "/api/project-demand/handoff-skillgap-many"
    fresh = others(2)
    assert employee.post(url, json={"demandId": DEMAND, "employeeIds": fresh}).status_code == 403
    assert manager.post(url, json={"demandId": "OPP-NONE", "employeeIds": fresh}).status_code == 404
    assert manager.post(url, json={"demandId": DEMAND, "employeeIds": []}).status_code == 400
    assert manager.post(url, json={"demandId": DEMAND, "employeeIds": [fresh[0], fresh[0]]}).status_code == 400
    assert manager.post(url, json={"demandId": DEMAND, "employeeIds": [f"E{n}" for n in range(26)]}).status_code == 400
