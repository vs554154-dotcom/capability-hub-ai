"""The verifier: each agent's output is checked against the records before it is kept or
passed on. It removes only what nothing supports, never changes a score, and sends to a
person what would change one; every verdict is recorded with the run."""
from __future__ import annotations

import json
from datetime import date, timedelta

from backend.app.database import query_all
from backend.app.repositories import catalog
from backend.app.services import talent, verifier

from .test_agent_flow import DEMAND, MISSING, NEHA, answer_all, bank_answers, finish, hand_off, neha, start, submit, suggest  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import company, saved_database  # noqa: F401

PAST = (date.today() - timedelta(days=3)).isoformat()


def results(v: verifier.Verification) -> dict[str, str]:
    return {c.name: c.result for c in v.checks}


# --------------------------------------------------------------------------- #
# Each rule
# --------------------------------------------------------------------------- #

def test_a_skill_the_job_description_does_not_name_is_taken_off():
    text = "We need Java and Kubernetes (K8s) engineers. React is nice to have."
    parsed = {"requiredSkills": ["Java", "Kubernetes", "Rust"], "preferredSkills": ["React", "Go"],
              "experienceRangeMin": 9, "experienceRangeMax": 3, "clientInterviewDate": PAST}
    out, v = verifier.jd_reading(parsed, text, catalog.get_skills())
    assert out["requiredSkills"] == ["Java", "Kubernetes"] and out["preferredSkills"] == ["React"]
    assert (out["experienceRangeMin"], out["experienceRangeMax"]) == (0, 0)
    assert v.verdict == "needs_review"                               # the past date is for a person
    assert results(v)["Required skills are in the job description"] == "fixed"
    assert "Rust" in v.checks[0].detail and "Go" in v.checks[1].detail


def candidate(name, overall, technical, missing=()):
    return {"fullName": name, "overallMatchPct": overall, "technicalMatchPct": technical, "domainMatchPct": 75,
            "experienceMatchPct": 100, "capabilityReadiness": 80, "missingSkills": list(missing)}


def test_a_strong_match_missing_a_required_skill_is_marked():
    good = candidate("Asha", 0, 100)
    good["overallMatchPct"] = 91                     # 45 + 15 + 15 + 16
    short = candidate("Ben", 0, 100, ["Kafka"])
    short["overallMatchPct"] = 91
    ranking, v = verifier.matching({"matches": [good, short]})
    assert results(v) == {"Every score follows its formula": "pass", "The ranking is in order": "pass",
                          "Strong matches meet every required skill": "review"}
    assert "Kafka" in short["verifierNotes"][0] and "verifierNotes" not in good
    wrong = candidate("Cy", 70, 100)
    assert results(verifier.matching({"matches": [wrong]})[1])["Every score follows its formula"] == "review"


def test_an_assessment_must_not_carry_its_answers_or_give_them_away():
    mcqs = [{"id": f"q{i}", "question": f"Question {i}?", "skillArea": "Java", "correctIndex": 0,
             "options": ["the right answer, which is long", "no", "nope", "never"]} for i in range(4)]
    content = {"mcqs": mcqs, "skills": ["Java", "SQL"]}
    leaked = {"mcqs": [{**mcqs[0]}]}
    v = verifier.assessment_built(leaked, content)
    assert results(v) == {"No answer key reaches the browser": "review", "Questions are well formed": "pass",
                          "Every skill being assessed has a question": "review",
                          "Right answers are not given away by length": "review"}
    hidden = {"mcqs": [{k: x for k, x in q.items() if k != "correctIndex"} for q in mcqs]}
    assert results(verifier.assessment_built(hidden, content))["No answer key reaches the browser"] == "pass"


def test_a_grade_that_does_not_fit_the_answer_is_marked_and_kept():
    rubrics = ["Explain retrieval augmented generation", "Mention vector databases"]
    high = {"overallScore": 92}
    out, v = verifier.answer_graded(high, "It depends.", rubrics)
    assert v.verdict == "needs_review" and out["overallScore"] == 92 and out["needsReview"]
    fair = {"overallScore": 78}
    answer = ("I would use retrieval augmented generation: embed the documents, keep them in a vector "
              "database, retrieve the closest passages for each question and give them to the model.")
    assert verifier.answer_graded(fair, answer, rubrics)[1].verdict == "passed"
    assert verifier.answer_graded({"overallScore": 50, "_fallback": True}, "x", rubrics)[1].verdict == "passed"


def test_a_gap_already_proven_is_not_counted_and_the_score_is_rechecked():
    result = {"overallScore": 70, "mcqScore": 50, "spokenScore": 83, "practicalScore": None,
              "weights": {"mcqsWeight": 40, "scenariosWeight": 60, "practicalWeight": 0},
              "gaps": [{"label": "Java", "skillId": "sk_15", "skillName": "Java", "source": "mcq"},
                       {"label": "SQL", "skillId": "sk_9", "skillName": "SQL", "source": "mcq"}]}
    out, v = verifier.assessment_result(result, {}, {"sk_15": 4, "sk_9": 4}, {"sk_15"})
    assert [g["skillName"] for g in out["gaps"]] == ["SQL"]           # held, but not proven
    assert v.verdict == "fixed" and out["overallScore"] == 70 and "Java" in out["verifierNotes"][0]
    off = {**result, "overallScore": 99}
    assert results(verifier.assessment_result(off, {}, {}, set())[1])["The overall score follows from its parts"] == "review"
    flagged = verifier.assessment_result(result, {"s1": {"needsReview": ["x"]}}, {}, set())[1]
    assert flagged.verdict == "needs_review"


def test_a_track_must_work_on_gaps_with_real_courses_before_the_interview():
    soon = (date.today() + timedelta(days=10)).isoformat()
    later = (date.today() + timedelta(days=40)).isoformat()
    steps = [{"skillFocus": "Kafka", "courseName": "Kafka in depth", "provider": "Udemy"},
             {"skillFocus": "SQL", "courseName": "Guided study of SQL", "provider": "Learning Concierge"}]
    v = verifier.learning_track(steps, ["SQL"], {"SQL basics"}, soon, later)
    assert results(v) == {"Every step works on a gap": "review", "Every course is in the catalogue": "review",
                          "The track ends before the interview": "review"}
    good = verifier.learning_track(steps[1:], ["SQL"], set(), soon, soon)
    assert good.verdict == "passed"


def test_a_brief_may_quote_only_recorded_figures():
    result = {"readiness": {"now": 67, "atHandoff": 33}, "narrative": "Readiness rose from 33% to 67%; a 95% pass is likely."}
    v = verifier.post_check(result, {"now": 67, "atHandoff": 33})
    assert results(v) == {"Readiness figures match the records": "pass", "The brief quotes only recorded figures": "review"}
    assert "95%" in v.checks[1].detail


FACTS = {"name": "Neha", "title": "Lead Engineer", "years": 8.5, "projectName": "NorthBridge Platform",
         "customerName": "NorthBridge Financial Group",
         "verified": [{"skillName": "Java", "level": 5}, {"skillName": "React", "level": 4}],
         "growth": [{"skillName": "Next.js App Architecture", "from": 1, "to": 3}],
         "evidence": [{"title": "Banking API", "description": "Typed REST services in Java."}]}


def test_the_resume_built_from_facts_passes_every_check():
    text = talent.facts_only_resume(FACTS)
    out, v = verifier.client_resume(text, FACTS, catalog.get_skills(), text)
    assert out == text and v.verdict == "passed"


def test_years_the_facts_state_themselves_are_not_a_claim():
    facts = {**FACTS, "evidence": [{"title": "Migration", "description": "Moved 5 years of records to the new store."}]}
    text = talent.facts_only_resume(facts)
    assert verifier.client_resume(text, facts, catalog.get_skills(), text)[1].verdict == "passed"


def test_every_sample_persons_resume_from_facts_passes_its_own_checks(company):  # noqa: F811
    from backend.app import seed_data
    from backend.app.repositories import users
    for user_id, j in seed_data.journeys().items():
        person = users.get_user_by_id(user_id)
        facts = talent.resume_facts(person, j["demandId"], talent.resume_eligibility(user_id, j["demandId"]))
        text = talent.facts_only_resume(facts)
        verdict = verifier.client_resume(text, facts, catalog.get_skills(), text)[1]
        assert verdict.verdict == "passed", (user_id, verdict.public())


def test_a_resume_claiming_more_than_the_facts_is_replaced():
    facts_only = talent.facts_only_resume(FACTS)
    claims = (
        "## Neha\n\nA certified engineer with 12 years of experience.\n\n"
        "- Java: level 5 of 5\n- React: level 5 of 5\n- Kubernetes expert since 2019.\n"
        "Neha delivered the core platform for NorthBridge Financial Group.\n"
    )
    out, v = verifier.client_resume(claims, FACTS, catalog.get_skills(), facts_only)
    assert out == facts_only and v.verdict == "fixed"
    why = v.checks[-1].detail
    for claim in ("React at level 5", "Kubernetes", "12", "2019", "certification", "work for NorthBridge Financial Group"):
        assert claim in why, claim


# --------------------------------------------------------------------------- #
# Through the application
# --------------------------------------------------------------------------- #

def verdicts(user_id=NEHA, demand_id=DEMAND):
    rows = query_all("SELECT agent, verdict, checks FROM agent_runs WHERE userId = ? AND demandId IS ? ORDER BY rowid",
                     (user_id, demand_id))
    return [(r["agent"], r["verdict"], json.loads(r["checks"])) for r in rows]


def test_every_checked_run_records_its_verdict_and_the_screen_gets_it(saved_database, manager, neha):  # noqa: F811
    hand_off(manager)
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    finished = finish(neha, a).json()["assessment"]
    track = suggest(manager, demandId=DEMAND)
    assert track["verification"]["verdict"] == "passed"
    recorded = {agent: (verdict, checks) for agent, verdict, checks in verdicts()}
    assert recorded["handoff"][0] == "passed"
    assert recorded["assessment_builder"][1] and finished["verification"]["checks"]
    assert recorded["track_builder"][0] == "passed"
    ranking = manager.post("/api/project-demand/match", json={"demandId": DEMAND}).json()
    assert ranking["verification"]["checks"][0]["name"] == "Every score follows its formula"
    assert ranking["verification"]["checks"][0]["result"] == "pass"
    detail = manager.get(f"/api/workflow/cases/{NEHA}/{DEMAND}").json()
    assert all("verdict" in r and "checks" in r for r in detail["runs"])


def test_a_model_grade_that_does_not_fit_is_kept_and_marked_for_a_person(saved_database, manager, neha, gemini):  # noqa: F811
    hand_off(manager)
    a = start(neha, demandId=DEMAND)
    gemini.reply_text = json.dumps({"overallScore": 95, "technicalScore": 95, "missingConcepts": []})
    gemini.connect()
    graded = neha.post("/api/agent/evaluate-interview-answer", json={
        "assessmentId": a["id"], "questionId": a["videoQuestions"][0]["id"], "candidateAnswer": "Not sure."}).json()["evaluation"]
    assert graded["overallScore"] == 95 and graded["needsReview"]
    assert graded["verification"]["verdict"] == "needs_review"
    answer_all(neha, a)
    result = finish(neha, a).json()["assessment"]
    assert result["result"]["spokenScore"] is not None                # still counted
    assert "marked for a person" in " ".join(result["result"]["verifierNotes"])
    overview = manager.get("/api/workflow/agents").json()
    assert any(r["agent"] == "answer_grader" for r in overview["toReview"])


def test_a_written_resume_that_claims_too_much_is_replaced_by_the_facts(saved_database, manager, neha, gemini):  # noqa: F811
    hand_off(manager)
    a = start(neha, demandId=DEMAND)
    answer_all(neha, a)
    finish(neha, a)
    plan = manager.post("/api/learning-plan/assign", json={
        "userId": NEHA, "targetDeadline": suggest(manager, demandId=DEMAND)["suggestedDeadline"],
        "steps": suggest(manager, demandId=DEMAND)["steps"], "demandId": DEMAND}).json()["plan"]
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

    gemini.reply_text = "## Neha\n\nAWS certified architect. Built the NorthBridge Financial Group platform in 2021.\n"
    gemini.connect()
    made = manager.post("/api/project-demand/generate-client-resume", json={"employeeId": NEHA, "demandId": DEMAND}).json()
    assert made["verification"]["verdict"] == "fixed"
    assert "certified" not in made["resume"] and "2021" not in made["resume"]
    assert "### Verified project skills" in made["resume"]            # the version built from the facts
    assert verdicts()[-1][:2] == ("client_resume", "fixed")
