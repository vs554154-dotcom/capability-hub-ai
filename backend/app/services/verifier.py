"""The verifier: a quality gate on each agent's output before it is kept or used by the
next agent.

Rules only: no model is asked. For each kind of output it checks what stored records can
prove, and gives one of three verdicts:

    passed        every check held;
    fixed         something unsupported was removed - which, and why, is listed - and
                  the rest held;
    needs_review  something looks wrong that would change a score or a decision, so a
                  person looks; nothing was changed.

It only removes what nothing supports (a resume claim, a skill a job description does not
name, a gap the person has already proven); it never raises or lowers a score. The
orchestrator calls it after each agent run and records the verdict and every check with
the run, which makes the record an audit trail.

Each function takes an agent's output and what it needs to judge it, and returns the
output (changed only by a fix) and a Verification. Nothing here reads or writes the
database; the orchestrator passes the records in and stores any fix.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from ..numeric import js_round
from .interviews import UNCLEAR, days_in, quoted, said, sentence_of
from .matching import VERIFIED_LEVEL, find_skill, mentioned_skills, names_word

PASS, FIXED, REVIEW = "pass", "fixed", "review"
VERDICT = {PASS: "passed", FIXED: "fixed", REVIEW: "needs_review"}


@dataclass
class Check:
    name: str
    result: str          # pass | fixed | review
    detail: str = ""


@dataclass
class Verification:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, result: str, detail: str = "") -> None:
        self.checks.append(Check(name, result, detail))

    @property
    def verdict(self) -> str:
        results = {c.result for c in self.checks}
        return VERDICT[REVIEW if REVIEW in results else FIXED if FIXED in results else PASS]

    def public(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "checks": [asdict(c) for c in self.checks]}


def _names(items: list[str]) -> str:
    return ", ".join(items[:6]) + (f" and {len(items) - 6} more" if len(items) > 6 else "")


# --------------------------------------------------------------------------- #
# Reading a job description
# --------------------------------------------------------------------------- #

def jd_reading(parsed: dict[str, Any], text: str, catalogue: list[dict[str, Any]]) -> tuple[dict[str, Any], Verification]:
    """Every skill read from a job description must be in it, under its name or another
    name the catalogue knows; one that is not is taken off the draft. Experience must be
    a sensible range, and an interview date not already past."""
    v = Verification()
    named = {s["id"] for s in mentioned_skills(text, catalogue)}

    def supported(name: str) -> bool:
        skill = find_skill(name, catalogue)
        return (skill is not None and skill["id"] in named) or names_word(name, text) or name.lower() in text.lower()

    out = dict(parsed)
    for key, label in (("requiredSkills", "Required"), ("preferredSkills", "Preferred")):
        skills = list(out.get(key) or [])
        dropped = [s for s in skills if not supported(s)]
        out[key] = [s for s in skills if s not in dropped]
        if dropped:
            v.add(f"{label} skills are in the job description", FIXED,
                  f"Taken off, because the job description does not name them: {_names(dropped)}.")
        else:
            v.add(f"{label} skills are in the job description", PASS, f"{len(skills)} checked.")

    low, high = out.get("experienceRangeMin"), out.get("experienceRangeMax")
    if isinstance(low, (int, float)) and isinstance(high, (int, float)) and (low < 0 or high > 45 or (high and low > high)):
        out["experienceRangeMin"], out["experienceRangeMax"] = 0, 0
        v.add("Experience is a sensible range", FIXED, f"{low} to {high} years cannot be right, so it was cleared to fill in.")
    else:
        v.add("Experience is a sensible range", PASS)

    interview = str(out.get("clientInterviewDate") or "")[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", interview) and interview < date.today().isoformat():
        v.add("The interview date is ahead", REVIEW, f"{interview} has passed: check the date before publishing.")
    else:
        v.add("The interview date is ahead", PASS)
    return out, v


def interview_reading(reading: dict[str, Any], text: str, catalogue: list[dict[str, Any]],
                      today: date) -> tuple[dict[str, Any], Verification]:
    """A reading of a client's e-mail about an interview must say only what the e-mail
    does: the result in words the e-mail holds (and that do not say the opposite), weak
    skills it names, a day it gives that is not ahead, and a summary with no figure or day
    the e-mail lacks. What it does not support is taken off, for the person to fill in;
    nothing here needs a person's check, as nothing is kept until a person saves the form."""
    v = Verification()
    out = dict(reading)

    outcome, quote = out.get("outcome"), out.get("outcomeQuote") or ""
    if outcome == UNCLEAR:
        v.add("The result is said in the e-mail", PASS, "The e-mail does not say: choose it yourself.")
    elif not quoted(quote, text):
        out["outcome"], out["outcomeQuote"] = UNCLEAR, ""
        v.add("The result is said in the e-mail", FIXED,
              "Left for you to choose, because the words given for it are not in the e-mail.")
    elif said(sentence_of(quote, text))[0] not in (outcome, UNCLEAR):
        out["outcome"], out["outcomeQuote"] = UNCLEAR, ""
        v.add("The result is said in the e-mail", FIXED,
              f"Left for you to choose, because the e-mail's words there say the opposite: \"{quote}\".")
    else:
        v.add("The result is said in the e-mail", PASS, f"\"{quote}\"")

    named = {s["id"] for s in mentioned_skills(text, catalogue)}

    def supported(name: str) -> bool:
        skill = find_skill(name, catalogue)
        return (skill is not None and skill["id"] in named) or names_word(name, text) or name.lower() in text.lower()

    skills = list(out.get("weakSkills") or [])
    dropped = [s for s in skills if not supported(s)]
    out["weakSkills"] = [s for s in skills if s not in dropped]
    if dropped:
        v.add("Weak skills are named in the e-mail", FIXED,
              f"Taken off, because the e-mail does not name them: {_names(dropped)}.")
    else:
        v.add("Weak skills are named in the e-mail", PASS, f"{len(skills)} checked.")

    held = out.get("heldOn") or ""
    given = {d.isoformat() for d in days_in(text, today)}
    if not held:
        v.add("The day is one the e-mail gives", PASS, "No day read: fill it in.")
    elif held not in given:
        out["heldOn"] = ""
        v.add("The day is one the e-mail gives", FIXED, f"{held} is not a day the e-mail gives, so it was cleared to fill in.")
    elif held > today.isoformat():
        out["heldOn"] = ""
        v.add("The day is one the e-mail gives", FIXED, f"{held} is ahead, so it was cleared to fill in.")
    else:
        v.add("The day is one the e-mail gives", PASS, held)

    summary = out.get("summary") or ""
    figures = [n for n in re.findall(r"\d+(?:[.,]\d+)?", summary) if n not in text]
    days = [d for d in days_in(summary, today) if d.isoformat() not in given]
    if summary and (figures or days):
        out["summary"] = ""
        v.add("The summary says only what the e-mail does", FIXED,
              "Taken off, because it gives a figure or a day the e-mail does not: write it yourself.")
    else:
        v.add("The summary says only what the e-mail does", PASS)
    return out, v


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #

STRONG = 80


def matching(ranking: dict[str, Any]) -> tuple[dict[str, Any], Verification]:
    """Each score must follow its formula, the ranking must be in order, and anyone in the
    Strong band who still misses a required skill is marked for the person deciding."""
    v = Verification()
    matches = ranking["matches"]
    off = [
        m["fullName"] for m in matches
        if m["overallMatchPct"] != min(99, js_round(
            m["technicalMatchPct"] * 0.45 + m["domainMatchPct"] * 0.20
            + m["experienceMatchPct"] * 0.15 + m["capabilityReadiness"] * 0.20))
    ]
    v.add("Every score follows its formula", REVIEW if off else PASS,
          f"Does not add up for {_names(off)}." if off else f"{len(matches)} scores recomputed.")
    ordered = all(a["overallMatchPct"] >= b["overallMatchPct"] for a, b in zip(matches, matches[1:]))
    v.add("The ranking is in order", PASS if ordered else REVIEW)
    strong_short = []
    for m in matches:
        if m["overallMatchPct"] >= STRONG and m["missingSkills"]:
            m["verifierNotes"] = [f"Strong overall, but misses a required skill: {', '.join(m['missingSkills'])}."]
            strong_short.append(m["fullName"])
    v.add(
        "Strong matches meet every required skill", REVIEW if strong_short else PASS,
        (f"{len(strong_short)} strong match{'es' if len(strong_short) != 1 else ''} still miss a required skill "
         f"and are marked: {_names(strong_short)}.") if strong_short else "",
    )
    return ranking, v


# --------------------------------------------------------------------------- #
# The Level-1 assessment
# --------------------------------------------------------------------------- #

def assessment_built(public: dict[str, Any], content: dict[str, Any]) -> Verification:
    """What reaches the browser has no answer key; the questions are well formed, cover
    the skills being assessed, and their right answers are not given away by length."""
    v = Verification()
    leaked = [q.get("id") for q in public.get("mcqs", []) if {"correctIndex", "explanation", "correct"} & set(q)]
    v.add("No answer key reaches the browser", REVIEW if leaked else PASS,
          f"Questions carrying their answer: {_names(leaked)}." if leaked else "")
    mcqs = content["mcqs"]
    texts = [q["question"].strip().lower() for q in mcqs]
    bad = [q["id"] for q in mcqs if len(set(o.strip().lower() for o in q["options"])) != len(q["options"])
           or not 0 <= q["correctIndex"] < len(q["options"])]
    repeated = len(texts) - len(set(texts))
    v.add("Questions are well formed", REVIEW if bad or repeated else PASS,
          ("; ".join(x for x in (f"repeated options or no right answer in {_names(bad)}" if bad else "",
                                  f"{repeated} question(s) asked twice" if repeated else "") if x)) or f"{len(mcqs)} checked.")
    asked = {(q.get("skillArea") or "").lower() for q in mcqs}
    uncovered = [s for s in content.get("skills") or [] if s.lower() not in asked]
    v.add("Every skill being assessed has a question", REVIEW if uncovered else PASS,
          f"No question on: {_names(uncovered)}." if uncovered else "")
    longest = sum(
        1 for q in mcqs
        if len(q["options"][q["correctIndex"]]) > max(len(o) for i, o in enumerate(q["options"]) if i != q["correctIndex"])
    )
    guessable = len(mcqs) >= 4 and longest / len(mcqs) > 0.6
    v.add("Right answers are not given away by length", REVIEW if guessable else PASS,
          f"The right option is the longest in {longest} of {len(mcqs)} questions." if guessable else "")
    return v


WORDS_FOR_A_HIGH_SCORE = 15


def answer_graded(evaluation: dict[str, Any], answer: str, rubrics: list[str]) -> tuple[dict[str, Any], Verification]:
    """A grade from the model must fit the answer: a very short answer cannot score high,
    and the score must roughly follow how much of the marking guide the answer covers.
    A grade that does not fit is marked for a person; the score is left as it is."""
    from .skillgap import _mentions   # the same rule the fallback grade uses
    v = Verification()
    if evaluation.get("_fallback"):
        v.add("The grade is provisional", PASS, "Graded from the marking guide without a model; not counted.")
        return evaluation, v
    score, words = evaluation.get("overallScore"), len(answer.split())
    covered = sum(_mentions(r, answer) for r in rubrics) / len(rubrics) if rubrics else None
    problems = []
    if score is not None and words < WORDS_FOR_A_HIGH_SCORE and score >= 60:
        problems.append(f"{score} for an answer of {words} words")
    if score is not None and covered is not None and score >= 80 and covered < 0.25:
        problems.append(f"{score} while the answer covers {round(covered * 100)}% of the marking guide")
    if score is not None and covered is not None and score <= 30 and covered >= 0.75:
        problems.append(f"{score} while the answer covers {round(covered * 100)}% of the marking guide")
    if problems:
        evaluation = {**evaluation, "needsReview": problems}
        v.add("The grade fits the answer", REVIEW, "; ".join(problems).capitalize() + ".")
    else:
        v.add("The grade fits the answer", PASS,
              f"{score} for {words} words" + (f", covering {round(covered * 100)}% of the marking guide" if covered is not None else "") + ".")
    return evaluation, v


def assessment_result(
    result: dict[str, Any], evaluations: dict[str, Any], held: dict[str, int], proven: set[str],
) -> tuple[dict[str, Any], Verification]:
    """The overall score must follow from its parts; a gap in a skill the person holds at
    the verified level with approved proof is not a gap and is taken off; grades a person
    must still look at are counted."""
    v = Verification()
    parts = [(result.get("mcqScore"), result["weights"]["mcqsWeight"]),
             (result.get("spokenScore"), result["weights"]["scenariosWeight"]),
             (result.get("practicalScore"), result["weights"]["practicalWeight"])]
    taken = [(s, w) for s, w in parts if s is not None and w]
    expected = js_round(sum(s * w for s, w in taken) / sum(w for _, w in taken)) if taken else None
    v.add("The overall score follows from its parts", PASS if expected == result.get("overallScore") else REVIEW,
          "" if expected == result.get("overallScore") else f"Expected {expected}, stored {result.get('overallScore')}.")

    gaps, kept, dropped = result.get("gaps") or [], [], []
    for g in gaps:
        if g.get("skillId") and held.get(g["skillId"], 0) >= VERIFIED_LEVEL and g["skillId"] in proven:
            dropped.append(g.get("skillName") or g["label"])
        else:
            kept.append(g)
    out = dict(result)
    notes = []
    if dropped:
        out["gaps"] = kept
        notes.append(f"Not counted as gaps, because they are held at level {VERIFIED_LEVEL} or above with approved proof: {_names(dropped)}.")
        v.add("Every gap is a real gap", FIXED, notes[-1])
    else:
        v.add("Every gap is a real gap", PASS, f"{len(gaps)} checked.")

    flagged = [qid for qid, e in evaluations.items() if e.get("needsReview")]
    if flagged:
        notes.append(f"{len(flagged)} graded answer{'s' if len(flagged) != 1 else ''} marked for a person to check.")
        v.add("Grades need no second look", REVIEW, notes[-1])
    else:
        v.add("Grades need no second look", PASS)
    if notes:
        out["verifierNotes"] = notes
    return out, v


# --------------------------------------------------------------------------- #
# Learning
# --------------------------------------------------------------------------- #

OWN_STEPS = {"Learning Concierge", "Your own project work"}


def learning_track(
    steps: list[dict[str, Any]], gap_names: list[str], course_titles: set[str], interview: str | None,
    deadline: str | None,
) -> Verification:
    """Every step works on one of the person's gaps, every course is in the catalogue (or
    is the Concierge's own study or real work), and the track ends before the interview."""
    v = Verification()
    wanted = {g.lower() for g in gap_names}
    off = [s.get("skillFocus") or s.get("title") for s in steps
           if wanted and (s.get("skillFocus") or "").lower() not in wanted]
    v.add("Every step works on a gap", REVIEW if off else PASS,
          f"Not one of this person's gaps: {_names(sorted(set(off)))}." if off else f"{len(steps)} steps checked.")
    unknown = [s.get("courseName") for s in steps
               if s.get("provider") not in OWN_STEPS and s.get("courseName") not in course_titles]
    v.add("Every course is in the catalogue", REVIEW if unknown else PASS,
          f"Not in the catalogue: {_names(sorted(set(unknown)))}." if unknown else "")
    day = (interview or "")[:10]
    late = bool(day and deadline and day >= date.today().isoformat() and str(deadline)[:10] > day)
    v.add("The track ends before the interview", REVIEW if late else PASS,
          f"Due {str(deadline)[:10]}, after the interview on {day}." if late else "")
    return v


# --------------------------------------------------------------------------- #
# The post-training check
# --------------------------------------------------------------------------- #

PERCENT = re.compile(r"(\d{1,3})\s?%")


def post_check(result: dict[str, Any], recomputed: dict[str, Any] | None) -> Verification:
    """The readiness figures are the ones the records give, and the brief quotes no
    percentage the records do not hold."""
    v = Verification()
    readiness = result.get("readiness")
    if readiness and recomputed:
        same = (readiness.get("now"), readiness.get("atHandoff")) == (recomputed.get("now"), recomputed.get("atHandoff"))
        v.add("Readiness figures match the records", PASS if same else REVIEW,
              "" if same else f"Stated {readiness.get('now')}% now and {readiness.get('atHandoff')}% at handoff; "
                              f"the records give {recomputed.get('now')}% and {recomputed.get('atHandoff')}%.")
    known = {int(n) for n in re.findall(r"\d+", json.dumps({k: v for k, v in result.items() if k != "narrative"}))}
    quoted = {int(n) for n in PERCENT.findall(result.get("narrative") or "")}
    unknown = sorted(quoted - known)
    v.add("The brief quotes only recorded figures", REVIEW if unknown else PASS,
          f"Percentages not in the records: {', '.join(f'{n}%' for n in unknown)}." if unknown else "")
    return v


# --------------------------------------------------------------------------- #
# The client resume
# --------------------------------------------------------------------------- #

LEVEL = re.compile(r"([A-Za-z][\w .+#/&()-]{1,60}?)\s*[:\-–]\s*level\s+(\d)(?:\s*(?:of|/)\s*5|\s+to\s+(\d))", re.I)
YEARS = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\+?\s*years?", re.I)
CALENDAR = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
CERTIFIED = re.compile(r"\bcertif(?:ied|ication|icate)", re.I)
DID = re.compile(r"\b(worked|delivered|led|built|contributed|implemented|developed|deployed)\b", re.I)


def _plain(text: str) -> str:
    """For comparing names: lower case, any dash a hyphen, single spaces."""
    return " ".join(re.sub(r"[‐-―−]", "-", text.lower()).split())


def client_resume(
    text: str, facts: dict[str, Any], catalogue: list[dict[str, Any]], facts_only: str,
) -> tuple[str, Verification]:
    """Every claim in a written resume must be one of the verified facts: the skills and
    their levels, the years of experience, no other dates, only the certifications on
    record, and no work for the client it is being proposed to. A resume claiming anything else is replaced
    by `facts_only`, the one assembled from the facts alone, and the claims are listed."""
    v = Verification()
    source = json.dumps(facts, ensure_ascii=False)
    levels = {r["skillName"].lower(): {r["level"]} for r in facts["verified"]}
    for g in facts["growth"]:
        levels.setdefault(g["skillName"].lower(), set()).update({g["from"], g["to"]})
    unsupported: list[str] = []

    wrong_levels = []
    for name, first, second in LEVEL.findall(text):
        name = name.strip().lstrip("-*# ").rstrip(" -*")      # a Markdown bullet or heading, not "C#"
        skill = name.lower()
        stated = {int(first)} | ({int(second)} if second else set())
        # The skill of exactly that name, else the longest recorded name inside it:
        # "Azure DevOps" is not "Azure".
        inside = sorted((k for k in levels if k in skill), key=len, reverse=True)
        allowed = levels.get(skill) if skill in levels else (levels[inside[0]] if inside else None)
        if allowed is None or not stated <= allowed:
            wrong_levels.append(f"{name} at level {first}" + (f" to {second}" if second else ""))
    if wrong_levels:
        unsupported.append(f"levels not on record: {_names(wrong_levels)}")
    v.add("Skill levels are the recorded ones", FIXED if wrong_levels else PASS, unsupported[-1] if wrong_levels else "")

    allowed_skills = {s["id"] for s in mentioned_skills(source, catalogue)}
    extra = [s["name"] for s in mentioned_skills(text, catalogue) if s["id"] not in allowed_skills]
    if extra:
        unsupported.append(f"skills no fact supports: {_names(extra)}")
    v.add("Only verified skills are named", FIXED if extra else PASS, unsupported[-1] if extra else "")

    # Years the facts state themselves (their own evidence may say "5 years") are fine.
    recorded_years = {float(y) for y in YEARS.findall(source)} | ({float(facts["years"])} if facts["years"] is not None else set())
    wrong_years = sorted({float(y) for y in YEARS.findall(text)} - recorded_years)
    found = []
    if wrong_years:
        found.append(f"years of experience not on record: {', '.join(f'{y:g}' for y in wrong_years)}")
    dates = sorted(set(CALENDAR.findall(text)) - set(CALENDAR.findall(source)))
    if dates:
        found.append(f"dates not on record: {', '.join(dates)}")
    unsupported += found
    v.add("Experience and dates are the recorded ones", FIXED if found else PASS, "; ".join(found))

    # A line that speaks of a certification must name one on record: a verified, current
    # certification, or approved evidence that mentions one. Headings claim nothing.
    on_record = [_plain(c["name"]) for c in facts.get("certifications") or []] + [
        _plain(e[part]) for e in facts.get("evidence") or [] for part in ("title", "description")
        if CERTIFIED.search(e[part])
    ]
    certificates = [
        line.strip(" -*") for line in text.splitlines()
        if CERTIFIED.search(line) and not line.lstrip().startswith("#")
        and not any(name in _plain(line) for name in on_record)
    ]
    if certificates:
        unsupported.append(
            "a certification no record supports" if on_record else "a certification, and none is recorded"
        )
    v.add("Certifications are the recorded ones", FIXED if certificates else PASS,
          unsupported[-1] if certificates else "")

    client = facts.get("customerName") or ""
    claims_work = [
        s.strip() for s in re.split(r"(?<=[.!?\n])", text)
        if client and client.lower() in s.lower() and DID.search(s) and "propos" not in s.lower()
    ]
    if claims_work:
        unsupported.append(f"work for {client}, who it is being proposed to")
    v.add("It claims no work for the client", FIXED if claims_work else PASS, unsupported[-1] if claims_work else "")
    if unsupported:
        v.add("Replaced with the resume built from the facts alone", FIXED,
              "The written one claimed " + "; ".join(unsupported) + ".")
        return facts_only, v
    return text, v


# --------------------------------------------------------------------------- #
# Chat answers and briefings
# --------------------------------------------------------------------------- #
# A model-written answer is free text, so rules cannot judge what it says - but they can
# check what it says about the records: every percentage, score, count, date and person
# it names must be in the records it was written from (the instructions and the question
# it was given). A figure off by rounding counts as found. Anything else is shown to a
# person; the answer is never changed. A second model can look further (second_opinion).

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
_PERCENT = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s?(?:%|per ?cent\b)", re.I)
_OUT_OF = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s?(?:/|out of )\s?100\b", re.I)
_SCORED = re.compile(r"\bscor(?:ed|e of|ing)\s+(\d{1,3}(?:\.\d+)?)\b", re.I)
_X_OF_Y = re.compile(r"(?<![\w.])(\d{1,3}) of (\d{1,3})(?![\w.%])")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)? {_MONTH},? (\d{{4}})\b", re.I)
_MONTH_DAY = re.compile(rf"\b{_MONTH} (\d{{1,2}})(?:st|nd|rd|th)?,? (\d{{4}})\b", re.I)
_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?")


def _dates(text: str) -> list[tuple[str, str]]:
    """Each date written in the text, as (how it was written, YYYY-MM-DD)."""
    found = [(m.group(0), f"{m.group(1)}-{m.group(2)}-{m.group(3)}") for m in _ISO_DATE.finditer(text)]
    for m in _DAY_MONTH.finditer(text):
        found.append((m.group(0), f"{m.group(3)}-{_MONTHS.index(m.group(2)[:3].lower()) + 1:02d}-{int(m.group(1)):02d}"))
    for m in _MONTH_DAY.finditer(text):
        found.append((m.group(0), f"{m.group(3)}-{_MONTHS.index(m.group(1)[:3].lower()) + 1:02d}-{int(m.group(2)):02d}"))
    return found


def chat_answer(answer: str, records: str, people: list[str]) -> Verification:
    """Every percentage, score, count, date and person a model-written answer names is in
    the records it was written from; anything else is listed for a person."""
    v = Verification()
    numbers = [float(n) for n in _NUMBER.findall(records)]
    known_dates = {iso for _, iso in _dates(records)}

    def known(value: str) -> bool:                  # a figure off by rounding is the same figure
        return any(abs(float(value) - n) < 0.5 for n in numbers)

    named, missing, seen = [], [], []

    def new(m: re.Match) -> bool:                   # "scored 91 out of 100" is one figure, not two
        if any(m.start() < end and start < m.end() for start, end in seen):
            return False
        seen.append(m.span())
        return True

    for pattern in (_OUT_OF, _PERCENT, _SCORED):
        for m in pattern.finditer(answer):
            if new(m):
                named.append(m.group(0))
                if not known(m.group(1)):
                    missing.append(m.group(0).strip())
    pairs = {(a, b) for a, b in re.findall(r"(?<![\w.])(\d{1,3})\s?(?:of|/)\s?(\d{1,3})(?![\w.%])", records)}
    for m in _X_OF_Y.finditer(answer):
        if new(m):
            named.append(m.group(0))
            if (m.group(1), m.group(2)) not in pairs:   # a count is the pair, not two numbers anywhere
                missing.append(m.group(0))
    for written, iso in _dates(answer):
        named.append(written)
        if iso not in known_dates:
            missing.append(written)
    for person in people:
        if person and person in answer and re.search(rf"(?<!\w){re.escape(person)}(?!\w)", answer):
            named.append(person)
            if person not in records:
                missing.append(person)
    missing = list(dict.fromkeys(missing))
    name = "Its figures, dates and names are in the records"
    if missing:
        v.add(name, REVIEW, "Not in the records it was written from: "
              + "; ".join(f"\u201c{m}\u201d" for m in missing) + ". A person should check them; the answer is as written.")
    elif named:
        v.add(name, PASS, "Every figure, date and person it names is in the records it was written from.")
    else:
        v.add(name, PASS, "It names no figure, date or person to check.")
    return v
