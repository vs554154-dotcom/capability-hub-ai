"""Speaking pace (SKG-7, in part): words a minute in a spoken answer, as the browser timed
it, kept beside the grade and never changing it.

The rules on their own first, then through the routes: one answer, several at once, the
practice grader, a practical task, the stored result and what the copilots are told.
"""
from __future__ import annotations

import json
import math

import pytest

from backend.app.database import query_one
from backend.app.errors import Invalid
from backend.app.repositories import users
from backend.app.services import journey, speaking_pace as sp

from .test_agent_flow import NEHA, finish, neha, start  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import saved_database  # noqa: F401

WORDS = ("A careful answer that explains the design, the trade-offs, the failure modes and how it would be "
         "tested and monitored in production, with a concrete example from a recent project.")
RULE = {"slowBelow": 100, "fastAbove": 170}   # kept with each pace
SKILLS = "Java, React and SQL"            # one spoken question on each, from the bank
GRADE = {"overallScore": 75, "technicalScore": 75, "problemSolvingScore": 70, "communicationScore": 72,
         "strengths": ["Clear"], "missingConcepts": [], "feedback": "Good.", "recommendedLearning": []}


@pytest.fixture(autouse=True)
def _same_records(saved_database):  # noqa: F811 - every test leaves the records as it found them
    yield


# --------------------------------------------------------------------------- #
# The rules
# --------------------------------------------------------------------------- #

def test_the_pace_is_words_a_minute_in_one_of_three_bands():
    assert sp.pace(60, 30) == {"words": 60, "seconds": 30, "wordsPerMinute": 120, "band": "steady", **RULE}
    assert sp.pace(40, 30)["band"] == "slow" and sp.pace(40, 30)["wordsPerMinute"] == 80
    assert sp.pace(100, 30)["band"] == "fast" and sp.pace(100, 30)["wordsPerMinute"] == 200
    # The edges are steady: under 100 is slow, over 170 fast.
    assert sp.pace(50, 30)["band"] == "steady" and sp.pace(85, 30)["band"] == "steady"
    assert sp.pace(171, 60)["band"] == "fast" and sp.pace(99, 60)["band"] == "slow"


def test_too_little_speech_gets_no_figure_and_an_impossible_pace_is_no_measure():
    short = sp.pace(15, 20)                                  # under 20 words
    assert short == {"words": 15, "seconds": 20, "wordsPerMinute": None, "band": "too_short", **RULE}
    assert sp.pace(30, 8)["band"] == "too_short"            # under 10 seconds
    assert sp.pace(200, 20) is None                         # 600 a minute: the timing is wrong
    assert sp.pace(0, 20) is None and sp.pace(20, 0) is None


def test_the_browsers_measure_is_checked():
    assert sp.read(None) is None
    assert sp.read({"words": 0, "seconds": 12}) is None     # nothing heard: not spoken
    assert sp.read({"words": 60, "seconds": 30.04}) == {"words": 60, "seconds": 30.0}
    for bad in ("fast", [], {"words": -1, "seconds": 5}, {"words": True, "seconds": 5}, {"words": 5.5, "seconds": 5},
                {"words": 5, "seconds": "5"}, {"words": 5, "seconds": math.nan}, {"words": 5, "seconds": math.inf},
                {"words": 5, "seconds": sp.MOST_SECONDS + 1}, {"words": sp.MOST_WORDS + 1, "seconds": 5}, {"words": 5}):
        with pytest.raises(Invalid):
            sp.read(bad)


def test_the_overall_pace_is_all_the_words_over_all_the_seconds():
    answers = [{"pace": sp.pace(60, 30)}, {"pace": sp.pace(30, 30)}, {"overallScore": 70}]   # one typed
    assert sp.overall(answers) == {"words": 90, "seconds": 60, "wordsPerMinute": 90, "band": "slow", **RULE, "answers": 2}
    assert sp.overall([{"overallScore": 70}]) is None
    assert sp.overall([{"pace": sp.pace(8, 4)}, {"pace": sp.pace(8, 4)}])["band"] == "too_short"   # 16 words


def test_the_copilots_line_says_the_figure_and_the_rule():
    assert sp.line(sp.pace(60, 30)) == "120 words a minute (steady; under 100 is slow, over 170 fast)"
    assert sp.line(sp.pace(15, 20)) == "too little speech to measure (15 words over 20 seconds)"
    older = {**sp.pace(60, 30), "slowBelow": 90, "fastAbove": 160}          # judged by an earlier rule
    assert sp.line(older).endswith("(steady; under 90 is slow, over 160 fast)")


# --------------------------------------------------------------------------- #
# Through the routes
# --------------------------------------------------------------------------- #

def grade(client, a, q, answer=WORDS, **extra):
    return client.post("/api/agent/evaluate-interview-answer",
                       json={"assessmentId": a["id"], "questionId": q, "candidateAnswer": answer, **extra})


def stored_evaluations(a) -> dict:
    return json.loads(query_one("SELECT evaluations FROM skillgap_assessments WHERE id = ?", (a["id"],))["evaluations"])


def test_a_spoken_answer_keeps_its_pace_and_the_grade_is_the_models_own(neha, gemini):  # noqa: F811
    a = start(neha, targetRole="Engineer", jobDescription=SKILLS)       # from the bank: no model yet
    gemini.reply_text = json.dumps(GRADE)
    gemini.connect()
    spoken, typed = a["videoQuestions"][0]["id"], a["videoQuestions"][1]["id"]
    with_speech = grade(neha, a, spoken, speech={"words": 60, "seconds": 30})
    assert with_speech.status_code == 200, with_speech.text
    evaluation = with_speech.json()["evaluation"]
    assert evaluation["pace"] == {"words": 60, "seconds": 30.0, "wordsPerMinute": 120, "band": "steady", **RULE}
    assert evaluation["overallScore"] == 75 and evaluation["communicationScore"] == 72     # unchanged
    prompt = json.dumps(gemini.requests[-1]["body"])
    assert "a minute" not in prompt and "speech" not in prompt                          # the model is not told
    assert stored_evaluations(a)[spoken]["pace"]["wordsPerMinute"] == 120

    typed_eval = grade(neha, a, typed).json()["evaluation"]
    assert "pace" not in typed_eval and typed_eval["overallScore"] == 75


def test_a_measure_that_does_not_hold_is_refused_before_any_grading(neha):  # noqa: F811
    a = start(neha, targetRole="Engineer", jobDescription=SKILLS)
    q = a["videoQuestions"][0]["id"]
    runs = lambda: query_one("SELECT COUNT(*) AS n FROM agent_runs WHERE agent = 'answer_grader'")["n"]  # noqa: E731
    before = runs()
    for bad in ({"words": "many", "seconds": 30}, {"words": 60}, "fast"):
        refused = grade(neha, a, q, speech=bad)
        assert refused.status_code == 400 and "speech" in refused.json()["error"]
    assert runs() == before and stored_evaluations(a) == {}
    many = neha.post("/api/agent/evaluate-interview-answers", json={"assessmentId": a["id"], "answers": [
        {"questionId": q, "candidateAnswer": WORDS, "speech": {"words": -5, "seconds": 30}}]})
    assert many.status_code == 400 and runs() == before


def test_several_answers_at_once_each_keep_their_own_pace(neha):  # noqa: F811
    a = start(neha, targetRole="Engineer", jobDescription=SKILLS)
    first, second, third = [q["id"] for q in a["videoQuestions"][:3]]
    body = neha.post("/api/agent/evaluate-interview-answers", json={"assessmentId": a["id"], "answers": [
        {"questionId": first, "candidateAnswer": WORDS, "speech": {"words": 90, "seconds": 30}},
        {"questionId": second, "candidateAnswer": WORDS, "speech": {"words": 10, "seconds": 6}},
        {"questionId": third, "candidateAnswer": WORDS}]}).json()
    paces = {q: e.get("pace") for q, e in body["evaluations"].items()}
    assert paces[first]["band"] == "fast" and paces[first]["wordsPerMinute"] == 180
    assert paces[second]["band"] == "too_short" and paces[third] is None


def test_the_practice_grader_says_the_pace_and_keeps_nothing(neha):  # noqa: F811
    before = query_one("SELECT COUNT(*) AS n FROM skillgap_assessments")["n"]
    evaluation = neha.post("/api/agent/evaluate-interview-answer", json={
        "keyRubrics": ["Testing"], "candidateAnswer": WORDS, "speech": {"words": 45, "seconds": 30}}).json()["evaluation"]
    assert evaluation["pace"]["wordsPerMinute"] == 90 and evaluation["pace"]["band"] == "slow"
    assert query_one("SELECT COUNT(*) AS n FROM skillgap_assessments")["n"] == before


def test_written_code_has_no_pace(neha, gemini):  # noqa: F811
    gemini.reply_text = json.dumps({
        "mcqs": [{"question": "q", "options": ["a", "b"], "correctIndex": 0, "skillArea": "Java"}],
        "videoQuestions": [{"title": "T", "question": "Explain.", "keyRubrics": ["Depth"]}],
        "practicalExercise": {"title": "Fix it", "problemStatement": "Fix the bug.", "evaluationRubrics": ["Correct"]}})
    gemini.connect()
    a = start(neha, targetRole="Engineer", jobDescription=SKILLS)
    assert a["practicalExercise"]["title"] == "Fix it"
    gemini.reply_text = json.dumps(GRADE)
    evaluation = grade(neha, a, "practical", answer="def fix(): return 1",
                       speech={"words": 60, "seconds": 30}).json()["evaluation"]
    assert "pace" not in evaluation


def test_the_result_has_the_pace_over_the_spoken_answers_and_the_copilots_read_it(neha):  # noqa: F811
    a = start(neha, targetRole="Engineer", jobDescription=SKILLS)
    first, second, third = [q["id"] for q in a["videoQuestions"][:3]]
    grade(neha, a, first, speech={"words": 60, "seconds": 30})
    grade(neha, a, second, speech={"words": 30, "seconds": 30})
    grade(neha, a, third)                                               # typed
    result = finish(neha, a).json()["assessment"]["result"]
    assert result["speakingPace"] == {"words": 90, "seconds": 60.0, "wordsPerMinute": 90, "band": "slow", **RULE, "answers": 2}
    stored = json.loads(query_one("SELECT result FROM skillgap_assessments WHERE id = ?", (a["id"],))["result"])
    assert stored["speakingPace"] == result["speakingPace"]
    lines = journey.journey_lines(journey.journey(users.get_user_by_id(NEHA)))
    assert "Speaking pace in its spoken answers: 90 words a minute (slow; under 100 is slow, over 170 fast)" in lines


def test_a_result_with_every_answer_typed_has_no_pace(neha):  # noqa: F811
    a = start(neha, targetRole="Engineer", jobDescription=SKILLS)
    grade(neha, a, a["videoQuestions"][0]["id"])
    result = finish(neha, a).json()["assessment"]["result"]
    assert result["speakingPace"] is None
    lines = journey.journey_lines(journey.journey(users.get_user_by_id(NEHA)))
    assert not any(line.startswith("Speaking pace") for line in lines)
