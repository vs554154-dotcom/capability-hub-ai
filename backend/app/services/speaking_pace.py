"""Speaking pace: how fast a spoken answer was said, in words a minute.

The browser measures it while it transcribes the answer: the words it heard after the
first, and the time from the first word heard to the last, added up over each time the
candidate recorded. Typed words are not in it, and neither are the pauses between
recordings. The server only checks the measure and works out the pace.

The pace never changes a grade. The model is not asked about it, and the candidate's
own browser reports it, so it is shown beside the grade and kept with the answer.

The band is this app's rule for an answer given to an interviewer, not a fact about
speech: under SLOW_BELOW words a minute is shown as slow, over FAST_ABOVE as fast.
Recorded phone conversations run faster (196 words a minute on average, from 111 to
291), and advice for talks slower (often 120 to 150).
"""
from __future__ import annotations

import math
from typing import Any

from ..errors import Invalid
from ..numeric import js_round

SLOW_BELOW = 100           # words a minute
FAST_ABOVE = 170
MIN_WORDS = 20             # less speech than this says nothing about a pace
MIN_SECONDS = 10
MOST_WORDS = 5000          # what one answer may report
MOST_SECONDS = 3600
FASTEST_CREDIBLE = 350     # above it the timing is wrong, not the speaker

BANDS = ("slow", "steady", "fast", "too_short")


def read(speech: Any) -> dict[str, Any] | None:
    """The browser's measure from a request, checked: `{words, seconds}`. None when the
    answer was not spoken."""
    if speech is None:
        return None
    if not isinstance(speech, dict):
        raise Invalid("speech must be {words, seconds}.")
    words, seconds = speech.get("words"), speech.get("seconds")
    if isinstance(words, bool) or not isinstance(words, int) or not 0 <= words <= MOST_WORDS:
        raise Invalid(f"speech.words must be a whole number from 0 to {MOST_WORDS}.")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
            or not math.isfinite(seconds) or not 0 <= seconds <= MOST_SECONDS:
        raise Invalid(f"speech.seconds must be a number from 0 to {MOST_SECONDS}.")
    if words == 0 or seconds == 0:
        return None
    return {"words": words, "seconds": round(float(seconds), 1)}


def pace(words: int, seconds: float) -> dict[str, Any] | None:
    """Words a minute and its band. Too short a sample gets no figure, only the band
    "too_short"; a pace no one speaks at is a broken measure, and None."""
    if words <= 0 or seconds <= 0:
        return None
    per_minute = js_round(words * 60 / seconds)
    if per_minute > FASTEST_CREDIBLE:
        return None
    # The rule it was judged by goes with it, so a record keeps its meaning if the rule changes.
    rule = {"slowBelow": SLOW_BELOW, "fastAbove": FAST_ABOVE}
    if words < MIN_WORDS or seconds < MIN_SECONDS:
        return {"words": words, "seconds": seconds, "wordsPerMinute": None, "band": "too_short", **rule}
    band = "slow" if per_minute < SLOW_BELOW else "fast" if per_minute > FAST_ABOVE else "steady"
    return {"words": words, "seconds": seconds, "wordsPerMinute": per_minute, "band": band, **rule}


def with_pace(evaluation: dict[str, Any], speech: dict[str, Any] | None) -> dict[str, Any]:
    """The evaluation with the answer's pace beside it, when the answer was spoken."""
    measured = pace(speech["words"], speech["seconds"]) if speech else None
    return {**evaluation, "pace": measured} if measured else evaluation


def overall(evaluations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The pace over every spoken answer that has one: all their words over all their
    seconds, so a long answer counts for more than a short one. None when no answer
    was spoken."""
    paced = [e["pace"] for e in evaluations if isinstance(e.get("pace"), dict)]
    if not paced:
        return None
    words = sum(p["words"] for p in paced)
    seconds = round(sum(p["seconds"] for p in paced), 1)
    combined = pace(words, seconds)
    return {**combined, "answers": len(paced)} if combined else None


def line(p: dict[str, Any]) -> str:
    """The pace in words, for the copilots' prompts."""
    if p.get("wordsPerMinute") is None:
        return f"too little speech to measure ({p['words']} words over {p['seconds']} seconds)"
    return f"{p['wordsPerMinute']} words a minute ({p['band']}; under {p['slowBelow']} is slow, over {p['fastAbove']} fast)"
