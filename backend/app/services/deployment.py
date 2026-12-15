"""From the client resume to the client's project, and the two signature times.

Once the client has the resume, a manager records the client's decision: the person
started on the project (on a given day), or was not selected. When the client interview
was recorded first (services/interviews.py), the decision follows it: nobody starts after
an interview they did not pass, or before the interview. From the records of a case:

* time to readiness  - days from the handoff to the manager's sign-off as cleared;
* time to deployment - days from the handoff to the day the person started on the project.

Both are counted in calendar days between the stored dates, and only for cases that have
reached that point; nothing is estimated for a case still under way.
"""
from __future__ import annotations

import re
from datetime import date
from statistics import median
from typing import Any

from ..database import transaction
from ..errors import Invalid
from ..numeric import js_round
from ..repositories import client_decisions as records
from ..repositories.client_decisions import NOT_SELECTED, STARTED
from ..repositories.client_interviews import NOT_PASSED

OUTCOMES = (STARTED, NOT_SELECTED)
NOTE_LIMIT = 1000
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _day(moment: str | None) -> date | None:
    """The calendar day of a stored date or timestamp."""
    try:
        return date.fromisoformat(moment[:10]) if moment else None
    except ValueError:
        return None


def times(progress: dict[str, Any]) -> dict[str, int | None]:
    """A case's time to readiness and time to deployment, in days, where it has them."""
    handed = _day(progress.get("handedOffAt"))
    check = progress.get("check") or {}
    cleared = _day(check.get("signedOffAt")) if check.get("status") == "cleared" else None
    decision = progress.get("decision") or {}
    started = _day(decision.get("startedOn")) if decision.get("outcome") == STARTED else None
    return {
        "timeToReadinessDays": (cleared - handed).days if handed and cleared else None,
        "timeToDeploymentDays": (started - handed).days if handed and started else None,
    }


def _spread(values: list[int]) -> dict[str, Any]:
    return {
        "cases": len(values),
        "medianDays": js_round(median(values)) if values else None,
        "fastestDays": min(values) if values else None,
        "slowestDays": max(values) if values else None,
    }


def summary(progresses: list[dict[str, Any]]) -> dict[str, Any]:
    """Over many cases: the median, fastest and slowest of each time, over the cases that
    have it, and how the client decided."""
    measured = [times(p) for p in progresses]
    decided = [p["decision"]["outcome"] for p in progresses if p.get("decision")]
    return {
        "readiness": _spread([t["timeToReadinessDays"] for t in measured if t["timeToReadinessDays"] is not None]),
        "deployment": _spread([t["timeToDeploymentDays"] for t in measured if t["timeToDeploymentDays"] is not None]),
        "decisions": {"started": decided.count(STARTED), "notSelected": decided.count(NOT_SELECTED)},
    }


def record(user_id: str, demand_id: str, recorder_id: str, body: dict[str, Any],
           progress: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """Keep the client's decision on a case whose resume is ready. The caller (the
    orchestrator) has checked the order of the flow; this checks the decision itself."""
    today = today or date.today()
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        raise Invalid("Choose the client's decision: started on the project, or not selected.")
    note = body.get("note").strip() if isinstance(body.get("note"), str) else ""
    if len(note) > NOTE_LIMIT:
        raise Invalid(f"The note can be at most {NOTE_LIMIT} characters.")
    started_on = None
    if outcome == STARTED:
        raw = body.get("startedOn")
        if not isinstance(raw, str) or not _DATE.match(raw):
            raise Invalid("Give the day they started on the project, written YYYY-MM-DD.")
        started = _day(raw)
        if started is None:
            raise Invalid("The start date is not a real date.")
        if started > today:
            raise Invalid("The start date cannot be in the future: record it once they have started.")
        signed = _day((progress.get("check") or {}).get("signedOffAt"))
        if signed and started < signed:
            raise Invalid(f"The start date cannot be before the manager's sign-off on {signed.isoformat()}.")
        interview = progress.get("interview") or {}
        if interview.get("outcome") == NOT_PASSED:
            raise Invalid("The client interview is recorded as not passed, so they cannot have started: "
                          "record Not selected.")
        held = _day(interview.get("heldOn"))
        if held and started < held:
            raise Invalid(f"The start date cannot be before the client interview on {held.isoformat()}.")
        started_on = started.isoformat()
    elif not note:
        raise Invalid("Write what the client said: a note is needed when they did not select the person.")
    with transaction():
        if not records.insert(user_id, demand_id, outcome, started_on, note or None, recorder_id):
            raise Invalid("The client's decision on this case is already recorded.")
        return records.get(user_id, demand_id)
