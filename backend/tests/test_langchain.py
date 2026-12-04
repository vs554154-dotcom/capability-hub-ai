"""The agents on LangChain: every request through `ChatGoogleGenerativeAI` on our own client,
answers held to a shape, and chat copilots that may look things up with tools. Run against
the local Gemini stand-in through the real SDK, as test_ai.py does."""
from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, Field

from backend.app import ai
from backend.app.services import copilot_tools, shapes

from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in


class Score(BaseModel):
    score: int = Field(ge=0, le=100)
    reason: str


def config_of(request: dict) -> dict:
    return request["body"].get("generationConfig", {})


def test_every_request_goes_through_langchain(gemini):  # noqa: F811
    gemini.connect()
    assert ai.generate("What next?") == "Hello from the model."
    from langchain_google_genai import ChatGoogleGenerativeAI
    chat = ai._chat_model(ai.MODEL)
    assert isinstance(chat, ChatGoogleGenerativeAI)
    assert chat.client is ai._client                       # our client: its TLS, time limit, single attempt
    # v1beta, as before google-genai 3 changed its default: v1 has no preview or -latest models.
    assert gemini.requests[-1]["path"].startswith("/v1beta/models/")


def test_a_shape_is_sent_to_gemini_and_checked_here(gemini):  # noqa: F811
    gemini.connect()
    gemini.reply_text = '{"score": 72, "reason": "Covers the main points.", "extra": "ignored"}'
    assert ai.generate_json("Grade it.", schema=Score) == {"score": 72, "reason": "Covers the main points."}
    sent = config_of(gemini.requests[-1])
    assert sent["responseMimeType"] == "application/json"
    assert sent["responseJsonSchema"]["required"] == ["score", "reason"]
    assert sent["responseJsonSchema"]["properties"]["score"]["maximum"] == 100


def test_an_answer_that_does_not_fit_is_kept_as_sent_for_the_agent_to_clean(gemini):  # noqa: F811
    gemini.connect()
    gemini.reply_text = '{"score": 140, "reason": "Too generous."}'
    assert ai.generate_json("Grade it.", schema=Score) == {"score": 140, "reason": "Too generous."}


@pytest.mark.parametrize("shape", [shapes.JobDescriptionReading, shapes.LevelOneTest, shapes.AnswerGrade,
                                   shapes.AnswerKey, shapes.UnsupportedStatements])
def test_every_shape_is_sent_whole(shape):
    schema = ai.json_schema(shape)
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema and schema["required"]


def test_the_agents_ask_for_their_shapes(gemini, manager):  # noqa: F811
    gemini.connect()
    manager.post("/api/project-demand/parse-jd", json={"jobDescriptionText": "We need Java engineers, 5-9 years."})
    assert "experienceRangeMin" in config_of(gemini.requests[-1])["responseJsonSchema"]["properties"]


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #

def lookup(name: str, **args) -> dict:
    return {"functionCall": {"name": name, "args": args}}


def test_a_chat_may_look_something_up_before_it_answers(gemini):  # noqa: F811
    gemini.connect()
    gemini.replies = [lookup("search_courses", topic="Kafka"), {"text": "Take the Kafka course."}]
    with ai.counting() as tally:
        text = ai.converse("Any course on Kafka?", "You are a mentor.", copilot_tools.for_person("E1000"))
    assert text == "Take the Kafka course."
    assert len(gemini.requests) == 2
    first, second = (r["body"] for r in gemini.requests)
    assert {f["name"] for t in first["tools"] for f in t["functionDeclarations"]} == {"search_courses", "skill_record"}
    answered = [p for c in second["contents"] for p in c["parts"] if "functionResponse" in p]
    assert answered and answered[0]["functionResponse"]["name"] == "search_courses"
    # What the tool returned is part of what the answer was written from.
    assert (tally.calls, tally.answered) == (1, 1)
    assert "LOOKED UP WITH TOOLS" in tally.answered_with[-1]["prompt"]
    assert 'search_courses({"topic": "Kafka"})' in tally.answered_with[-1]["prompt"]


def test_a_tool_that_does_not_exist_or_fails_is_told_to_the_model(gemini):  # noqa: F811
    gemini.connect()
    gemini.replies = [lookup("delete_everything"), {"text": "I could not do that."}]
    assert ai.converse("Hi", None, copilot_tools.for_person("E1000")) == "I could not do that."
    told = [p["functionResponse"] for c in gemini.requests[-1]["body"]["contents"] for p in c["parts"]
            if "functionResponse" in p]
    assert "no tool called delete_everything" in json.dumps(told)


def test_a_model_that_keeps_looking_things_up_must_answer_in_the_end(gemini):  # noqa: F811
    gemini.connect()
    gemini.replies = [lookup("search_courses", topic=f"t{i}") for i in range(ai.TOOL_ROUNDS - 1)] + [{"text": "Done."}]
    assert ai.converse("Hi", None, copilot_tools.for_person("E1000")) == "Done."
    assert len(gemini.requests) == ai.TOOL_ROUNDS
    assert "tools" not in gemini.requests[-1]["body"]        # the last request may only answer


def test_a_busy_model_hands_the_conversation_to_the_next(gemini, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai, "BACKUP_MODELS", ["backup-1"])
    monkeypatch.setattr(ai, "_resting_until", {})
    gemini.connect()
    gemini.busy = {ai.MODEL: 503}
    assert ai.converse("Hi", None, copilot_tools.for_person("E1000")) == "Hello from the model."


def test_without_a_model_there_is_no_conversation():
    assert ai.converse("Hi", None, copilot_tools.for_person("E1000")) is None


# --------------------------------------------------------------------------- #
# What each tool may see
# --------------------------------------------------------------------------- #

def call(tools, tool, **args) -> str:
    return next(t for t in tools if t.name == tool).invoke(args)


def test_the_course_search_finds_by_skill_or_words():
    found = copilot_tools.search_courses("Java")
    assert found.startswith('Catalogue courses on "Java"') and "Udemy" in found
    assert copilot_tools.search_courses("underwater basket weaving") == 'No course in the catalogue on "underwater basket weaving".'


def test_a_persons_tools_read_only_that_person():
    record = call(copilot_tools.for_person("E1005"), "skill_record", skill="React")
    assert record.startswith("React: level") and "Courses:" in record
    missing = call(copilot_tools.for_person("E1005"), "skill_record", skill="Next.js App Architecture")
    assert missing.startswith("Next.js App Architecture: no record yet (level 0)")
    assert "not a skill in the catalogue" in call(copilot_tools.for_person("E1005"), "skill_record", skill="Juggling")


def test_a_managers_tools_reach_their_team_only():
    from backend.app.repositories import users
    team = [u for u in users.get_direct_reports("user_2") if u["role"] == "employee"]
    tools = copilot_tools.for_team(team)
    assert call(tools, "team_member", name="Neha").startswith("Neha (")
    assert call(tools, "team_member", name="Priya") == 'Nobody called "Priya" is on this team.'   # mgr_2's report
    listed = call(tools, "who_has_skill", skill="Java")
    assert listed.startswith("Java on the team:") and "Priya" not in listed


def test_the_organisations_tools_give_counts_not_names():
    text = call(copilot_tools.for_organisation(), "skill_supply", skill="Java")
    assert text.startswith("Java across") and "employees" in text
    from backend.app.repositories import users
    assert not any(u["name"] in text for u in users.get_users() if len(u["name"]) > 3)
