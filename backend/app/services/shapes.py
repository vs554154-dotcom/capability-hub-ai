"""The shapes the agents ask the model to answer in.

Each is passed to `ai.generate_json(..., schema=...)`: Gemini is held to it, and the
answer is checked against it (LangChain over Gemini's structured output). An answer that
does not fit is kept as sent, and the agent's own clean-up still applies, so these shapes
make a good answer likelier and never let a bad one through unchecked.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# Demand-to-Deployment: reading a job description
# --------------------------------------------------------------------------- #

class JobDescriptionReading(BaseModel):
    projectName: str = Field(description="The project's name; empty if the text does not state it.")
    customerName: str = Field(description="The client's name; empty if not stated.")
    businessUnit: str = Field(description="The business unit; empty if not stated.")
    projectDescription: str = Field(description="One or two sentences on the project; empty if not stated.")
    requiredSkills: list[str] = Field(description="Skills the text requires, each a short skill name.")
    preferredSkills: list[str] = Field(description="Skills the text calls a plus or nice to have.")
    experienceRangeMin: int | None = Field(None, ge=0, le=50, description="Fewest years of experience asked for; null if not stated.")
    experienceRangeMax: int | None = Field(None, ge=0, le=50, description="Most years of experience asked for; null if not stated.")
    technologyStack: list[str] = Field(description="Technologies named, each a short name.")
    resourcesRequired: int | None = Field(None, ge=1, le=500, description="How many people are needed; null if not stated.")
    clientInterviewDate: str = Field(description="The client interview date as YYYY-MM-DD; empty if not stated.")
    expectedJoiningDate: str = Field(description="The joining date as YYYY-MM-DD; empty if not stated.")
    projectPriority: str = Field(description="CRITICAL, HIGH, MEDIUM or LOW; empty if not stated.")
    location: str = Field(description="Where the work is; empty if not stated.")
    domain: str = Field(description="The industry or domain; empty if not stated.")
    employmentType: str = Field(description="Full-Time, Contract and so on; empty if not stated.")


# --------------------------------------------------------------------------- #
# Demand-to-Deployment: reading a client's feedback on an interview
# --------------------------------------------------------------------------- #

class InterviewFeedbackReading(BaseModel):
    outcome: Literal["passed", "not_passed", "unclear"] = Field(
        description="passed if the client says the candidate cleared the interview or will go ahead; not_passed if "
                    "they say the candidate did not; unclear if the e-mail does not say.")
    outcomeQuote: str = Field(description="The exact words of the e-mail that say the result, copied as written; "
                                          "empty when the outcome is unclear.")
    heldOn: str = Field(description="The day the interview was held as YYYY-MM-DD, only when the e-mail gives that "
                                    "date; empty otherwise.")
    weakSkills: list[str] = Field(description="Skills the client found weak or missing, each a short skill name as "
                                              "the e-mail names it; empty if none.")
    summary: str = Field(description="One or two plain sentences on what the client said about the candidate, "
                                     "without anyone's name; empty if the e-mail says nothing about them.")


# --------------------------------------------------------------------------- #
# SkillGap-to-Growth: the Level-1 test, and grading a spoken answer
# --------------------------------------------------------------------------- #

class MultipleChoice(BaseModel):
    question: str
    options: list[str] = Field(min_length=4, max_length=4, description="Four options alike in length and detail.")
    correctIndex: int = Field(ge=0, le=3, description="The position (0 to 3) of the one right option.")
    explanation: str = Field(description="Why the right option is right, in a sentence or two.")
    skillArea: str = Field(description="The skill the question tests, named exactly as given.")


class SpokenQuestion(BaseModel):
    title: str
    question: str
    keyRubrics: list[str] = Field(max_length=5, description="What a good answer covers, a few words each.")


class PracticalExercise(BaseModel):
    type: Literal["coding", "architecture", "functional"]
    title: str
    problemStatement: str
    requirements: list[str]
    evaluationRubrics: list[str]
    starterTemplate: str


class LevelOneTest(BaseModel):
    roleTitle: str
    mcqs: list[MultipleChoice] = Field(min_length=1, max_length=8)
    videoQuestions: list[SpokenQuestion] = Field(max_length=3)
    practicalExercise: PracticalExercise | None = Field(None, description="Only if the role calls for one; else null.")


class AnswerGrade(BaseModel):
    overallScore: int = Field(ge=0, le=100)
    technicalScore: int = Field(ge=0, le=100)
    problemSolvingScore: int = Field(ge=0, le=100)
    communicationScore: int = Field(ge=0, le=100)
    strengths: list[str]
    missingConcepts: list[str] = Field(max_length=3, description="Technical topics left out, at most six words each.")
    communicationGaps: list[str] = Field(description="How the answer could be told better; not technical topics.")
    feedback: str
    recommendedLearning: list[str]


# --------------------------------------------------------------------------- #
# The second opinion
# --------------------------------------------------------------------------- #

class AnswerKey(BaseModel):
    answers: list[int | None] = Field(description="For each question in order, the number of the one right option, or null.")


class UnsupportedStatements(BaseModel):
    unsupported: list[str] = Field(description="Each statement the records do not hold or contradict, quoted briefly.")
