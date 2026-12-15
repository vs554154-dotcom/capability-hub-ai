"""The client interview, as the client tells it to someone on our side.

The client does not use CyBridge. Once the client has the resume, whoever hears back from
them - the person's manager, L&D or a leader - records the interview on the case, before
the client's decision: the day it was held, passed or not, what the client said, and the
skills they found weak.

The client's e-mail can be pasted first. The interview reader (the model, or rules when
there is none) fills in the form from it, the verifier takes off what the e-mail does not
say, and nothing is kept until the person saves the form - so every interview on record
was entered or confirmed by a person.

The pass rate is interviews passed over interviews recorded. Cases whose client resume
was made but have no interview recorded are counted beside it, so missing entries show.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from .. import ai
from ..database import transaction
from ..errors import Invalid
from ..numeric import js_round
from ..repositories import catalog
from ..repositories import client_interviews as records
from ..repositories.client_interviews import NOT_PASSED, PASSED
from . import shapes
from .matching import catalogue_names, mentioned_skills
from .talent import JD_SECONDS as READ_SECONDS     # a person waits for it, as for a job description

OUTCOMES = (PASSED, NOT_PASSED)
UNCLEAR = "unclear"
FEEDBACK_LIMIT = 1000
WEAK_LIMIT = 10
SKILL_NAME_LIMIT = 80
TEXT_LIMIT = 20_000         # the longest e-mail the reader takes
QUOTE_LIMIT = 300
SUMMARY_LIMIT = 600
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def today() -> date:
    return date.today()


def _day(moment: str | None) -> date | None:
    """The calendar day of a stored date or timestamp."""
    try:
        return date.fromisoformat(moment[:10]) if moment else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Recording
# --------------------------------------------------------------------------- #

def weak_skills(value: Any) -> list[str]:
    """The skills the client found weak, from a list or a comma-separated line: each once,
    under its catalogue name where the catalogue knows it."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Invalid("List the skills the client found weak as names.")
    names = [v.strip() for v in value if v.strip()]
    if any(len(n) > SKILL_NAME_LIMIT for n in names):
        raise Invalid(f"A skill's name can be at most {SKILL_NAME_LIMIT} characters.")
    names = catalogue_names(names, catalog.get_skills())
    if len(names) > WEAK_LIMIT:
        raise Invalid(f"Name at most {WEAK_LIMIT} skills the client found weak.")
    return names


def record(user_id: str, demand_id: str, recorder_id: str, body: dict[str, Any], progress: dict[str, Any],
           read_run_id: str | None = None, today: date | None = None) -> dict[str, Any]:
    """Keep the client interview on a case whose client resume is ready. The caller (the
    orchestrator) has checked the order of the flow and the reading it started from; this
    checks the interview itself."""
    today = today or date.today()
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        raise Invalid("Choose the interview's result: passed or not passed.")
    raw = body.get("heldOn")
    if not isinstance(raw, str) or not _DATE.match(raw):
        raise Invalid("Give the day of the interview, written YYYY-MM-DD.")
    held = _day(raw)
    if held is None:
        raise Invalid("The interview day is not a real date.")
    if held > today:
        raise Invalid("The interview day cannot be in the future: record it once it has been held.")
    # The client interviews someone from the resume it was sent, which comes after the sign-off.
    made = _day(progress.get("resumeAt"))
    if made and held < made:
        raise Invalid(f"The interview day cannot be before the client resume was made, on {made.isoformat()}.")
    feedback = body.get("feedback").strip() if isinstance(body.get("feedback"), str) else ""
    if len(feedback) > FEEDBACK_LIMIT:
        raise Invalid(f"What the client said can be at most {FEEDBACK_LIMIT} characters.")
    if outcome == NOT_PASSED and not feedback:
        raise Invalid("Write what the client said: a note is needed when the interview was not passed.")
    weak = weak_skills(body.get("weakSkills"))
    with transaction():
        if not records.insert(user_id, demand_id, held.isoformat(), outcome, feedback or None, weak, read_run_id,
                              recorder_id):
            raise Invalid("The client interview on this case is already recorded.")
        return records.get(user_id, demand_id)


def summary(progresses: list[dict[str, Any]]) -> dict[str, Any]:
    """Over many cases: the interviews recorded, how many were passed, the pass rate, and
    the cases whose client resume was made with no interview recorded."""
    held = [p["interview"] for p in progresses if p.get("interview")]
    passed = sum(i["outcome"] == PASSED for i in held)
    return {
        "recorded": len(held),
        "passed": passed,
        "notPassed": len(held) - passed,
        "passRatePct": js_round(100 * passed / len(held)) if held else None,
        "notRecorded": sum(1 for p in progresses if p.get("resumeAt") and not p.get("interview")),
    }


# --------------------------------------------------------------------------- #
# Reading the client's e-mail
# --------------------------------------------------------------------------- #

_MONTHS = {m: i + 1 for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
_MONTH = (r"(january|february|march|april|may|june|july|august|september|october|november|december"
          r"|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?")
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:,?\s+(\d{{4}}))?\b", re.I)
_MONTH_DAY = re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I)
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUMERIC = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")


def _make(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _without_year(month: int, day: int, today: date) -> date | None:
    """A day written without its year: this year's, or last year's if that is still ahead."""
    found = _make(today.year, month, day)
    if found and found > today:
        found = _make(today.year - 1, month, day)
    return found


def days_in(text: str, today: date) -> list[date]:
    """Every day the text gives, in the order it gives them: 2026-12-03, 3 December 2026,
    3rd Dec, December 3, 03/12/2026. A day written 03/12/2026 could be either way round,
    so both readings are given, day first."""
    found: list[tuple[int, date]] = []
    for m in _ISO.finditer(text):
        d = _make(int(m[1]), int(m[2]), int(m[3]))
        if d:
            found.append((m.start(), d))
    for pattern, day_group, month_group in ((_DAY_MONTH, 1, 2), (_MONTH_DAY, 2, 1)):
        for m in pattern.finditer(text):
            month = _MONTHS[m[month_group][:3].lower()]
            day = int(m[day_group])
            d = _make(int(m[3]), month, day) if m[3] else _without_year(month, day, today)
            if d:
                found.append((m.start(), d))
    for m in _NUMERIC.finditer(text):
        for a, b in ((m[1], m[2]), (m[2], m[1])):
            d = _make(int(m[3]), int(b), int(a))
            if d:
                found.append((m.start(), d))
    return list(dict.fromkeys(d for _, d in sorted(found, key=lambda f: f[0])))


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def quoted(quote: str, text: str) -> bool:
    """Are these words in the text, as written (spacing and case aside)?"""
    words = _plain(quote).strip(" \"'.,;:!")
    return len(words) >= 3 and words in _plain(text)


def sentence_of(quote: str, text: str) -> str:
    """The sentence of the text the quoted words come from, so they are judged with the
    words around them ("selected for the role" inside "he was not selected for the role");
    the quote itself when it runs over more than one."""
    words = _plain(quote).strip(" \"'.,;:!")
    return next((s for s in _sentences(text) if words in _plain(s)), quote)


# How a client says it. "Not selected" is read before "selected", so a refusal is never
# taken for its opposite; a sentence that says neither leaves the result for a person.
_NOT_PASSED = re.compile(
    r"\b(?:not\s+(?:been\s+)?(?:selected|shortlisted|cleared|successful|suitable|a\s+(?:good\s+)?fit)"
    r"|(?:did\s+not|didn't|could\s+not|couldn't)\s+(?:clear|pass|qualify|make\s+it|meet)"
    r"|(?:will|would)\s+not\s+(?:be\s+)?(?:moving|going|proceeding|taking)\s+(?:forward|ahead)"
    r"|won't\s+be\s+(?:moving|going|proceeding)|unable\s+to\s+(?:proceed|move\s+forward|take\s+(?:this|him|her|them)\s+forward)"
    r"|decided\s+not\s+to|rejected|regret\s+to)\b", re.I)
_PASSED = re.compile(
    r"\b(?:(?:has|have)\s+been\s+(?:selected|shortlisted)|(?:is|was)\s+selected|cleared\s+the\s+(?:interview|round)"
    r"|(?:passed|cleared)\s+(?:the\s+)?(?:interview|round|technical)"
    r"|(?:happy|pleased|glad|like)\s+to\s+(?:proceed|move\s+forward|go\s+ahead|onboard|offer)"
    r"|go\s+ahead\s+with|(?:please\s+)?(?:proceed\s+with\s+(?:the\s+)?onboarding)|selected\s+for)\b", re.I)


def said(text: str) -> tuple[str, str]:
    """The result a text says by rules, and the sentence that says it: not_passed when any
    sentence says so, else passed, else unclear with no sentence."""
    sentences = _sentences(text)
    for pattern, outcome in ((_NOT_PASSED, NOT_PASSED), (_PASSED, PASSED)):
        for sentence in sentences:
            if pattern.search(sentence):
                return outcome, sentence[:QUOTE_LIMIT]
    return UNCLEAR, ""


_WEAK_WORDS = re.compile(
    r"\b(?:weak|weaker|lack|lacked|lacking|gaps?|struggled|struggle|improve|improvement|limited|shallow|basic|below"
    r"|not\s+(?:strong|confident|clear|deep|enough)|could\s+not|couldn't|unable|needs?\s+(?:more|work)|missing"
    r"|(?:light|thin)\s+on|rusty|less\s+(?:experience|depth))\b", re.I)


_MEETING_WORDS = re.compile(r"\b(?:interview\w*|met|meet|meeting|spoke|round|call|session)\b", re.I)


def _read_by_rules(text: str, today: date) -> dict[str, Any]:
    """What can be read from the e-mail without a model: the result by its words, the
    first day it gives near a word for the meeting ("interview", "met", "round"), or else
    the only day it gives, and the skills named in a sentence that calls something weak.
    No summary: a person writes what the client said."""
    outcome, quote = said(text)
    held = ""
    for m in _MEETING_WORDS.finditer(text):
        near = days_in(text[max(0, m.start() - 60): m.end() + 60], today)
        if near:
            held = near[0].isoformat()
            break
    if not held:
        every = set(days_in(text, today))
        held = every.pop().isoformat() if len(every) == 1 else ""
    catalogue = catalog.get_skills()
    weak: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if _WEAK_WORDS.search(sentence):
            found = [s["name"] for s in mentioned_skills(sentence, catalogue)]
            where = sentence.lower()
            weak += sorted(found, key=lambda n: where.find(n.lower()) % (len(where) + 1))   # in the e-mail's order
    return {"outcome": outcome, "outcomeQuote": quote, "heldOn": held, "weakSkills": weak, "summary": ""}


def clean(reading: dict[str, Any]) -> dict[str, Any]:
    """A reading with the right types and nothing made up: what is absent or unusable
    becomes empty. Used for the model's output and for the rules' alike."""
    outcome = reading.get("outcome")
    held = reading.get("heldOn") if isinstance(reading.get("heldOn"), str) else ""
    held = held.strip()[:10]
    names = [n.strip()[:SKILL_NAME_LIMIT] for n in reading.get("weakSkills") or [] if isinstance(n, str) and n.strip()]
    text = lambda key, limit: (reading.get(key).strip()[:limit] if isinstance(reading.get(key), str) else "")
    return {
        "outcome": outcome if outcome in (*OUTCOMES, UNCLEAR) else UNCLEAR,
        "outcomeQuote": text("outcomeQuote", QUOTE_LIMIT),
        "heldOn": held if _DATE.match(held) and _day(held) else "",
        "weakSkills": catalogue_names(names, catalog.get_skills())[:WEAK_LIMIT],
        "summary": text("summary", SUMMARY_LIMIT),
    }


def read_feedback(text: str, today: date | None = None) -> dict[str, Any]:
    """Read a client's e-mail about an interview into the interview form. Without a model
    the result, the day and the weak skills are read by rules, and the reading is marked
    as a fallback. Nothing is kept: the person checks the form and saves it."""
    today = today or date.today()
    prompt = (
        "A client interviewed a candidate we put forward for their project, and wrote back. "
        "Read their e-mail and say only what it states; leave a field empty when it does not say.\n"
        f"Today is {today.isoformat()}, for dates written without a year.\n\n"
        f"E-mail:\n{text}\n\n"
        "Return JSON only, shaped as:\n"
        '{"outcome": "passed" | "not_passed" | "unclear", "outcomeQuote": string, "heldOn": "YYYY-MM-DD", '
        '"weakSkills": [string], "summary": string}'
    )
    parsed = ai.generate_json(prompt, temperature=0.2, within=READ_SECONDS, schema=shapes.InterviewFeedbackReading)
    if isinstance(parsed, dict):
        return clean(parsed)
    return {**clean(_read_by_rules(text, today)), "_fallback": True}
