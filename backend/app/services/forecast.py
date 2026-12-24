"""Who will be ready, and when: a forecast from the pace of past cases.

The rule, shown with every figure: a case still under way is expected to be ready on
its handoff day plus the median time to readiness of the cases already cleared. A case
past that day and not cleared is behind the usual pace. With fewer than MIN_HISTORY
cleared cases there is no pace to go by, and nothing is forecast.

It is a forecast from past cases, not a promise, and it says so. Each open demand's
people are set against its client interview date: ready (cleared, or started on the
project), expected by the interview, or behind the usual pace. No person is named.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any


def _day(moment: str | None) -> date | None:
    """The calendar day of a stored date or timestamp."""
    try:
        return date.fromisoformat(moment[:10]) if moment else None
    except ValueError:
        return None

MIN_HISTORY = 3
SHOWN = 8

COVERED, ON_TRACK, AT_RISK, DATE_PASSED = "covered", "on_track", "at_risk", "date_passed"
_ORDER = {AT_RISK: 0, DATE_PASSED: 1, ON_TRACK: 2, COVERED: 3}


def _state(progress: dict[str, Any]) -> str:
    """started, not_selected, ready (cleared), or under_way."""
    outcome = (progress.get("decision") or {}).get("outcome")
    if outcome in ("started", "not_selected"):
        return outcome
    if (progress.get("check") or {}).get("status") == "cleared":
        return "ready"
    return "under_way"


def readiness_forecast(cases: list[tuple[str, str, dict[str, Any]]], open_demands: list[dict[str, Any]],
                       readiness: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """`cases`: (userId, demandId, case progress) for every case; `readiness`: the time to
    readiness spread over cleared cases (deployment.summary()["readiness"])."""
    today = today or date.today()
    history, median_days = readiness["cases"], readiness["medianDays"]
    if history < MIN_HISTORY or median_days is None:
        return {
            "forecast": False,
            "history": history,
            "minHistory": MIN_HISTORY,
            "basis": f"Not forecast: {history} of the {MIN_HISTORY} cleared cases needed to know the usual pace.",
        }

    pace = timedelta(days=median_days)
    expected: dict[tuple[str, str], date | None] = {}
    states: dict[tuple[str, str], str] = {}
    for user_id, demand_id, progress in cases:
        key = (user_id, demand_id)
        states[key] = _state(progress)
        handed = _day(progress.get("handedOffAt"))
        expected[key] = handed + pace if states[key] == "under_way" and handed else None

    under_way = [k for k, s in states.items() if s == "under_way"]
    behind = [k for k in under_way if expected[k] is not None and expected[k] < today]
    on_pace = [k for k in under_way if expected[k] is not None and expected[k] >= today]
    due = sorted(expected[k] for k in on_pace)

    by_demand: dict[str, list[tuple[str, str]]] = {}
    for key in states:
        by_demand.setdefault(key[1], []).append(key)
    rows = []
    for demand in open_demands:
        keys = by_demand.get(demand["id"])
        if not keys:
            continue
        interview = _day(demand.get("clientInterviewDate"))
        ready = sum(1 for k in keys if states[k] in ("ready", "started"))
        late = sum(1 for k in keys if k in behind)
        by_interview = sum(1 for k in keys if states[k] == "under_way" and k not in behind
                           and expected[k] is not None and interview is not None and expected[k] <= interview)
        needed = demand["resourcesRequired"]
        # People a client has not turned down: the most the cases handed off can fill.
        open_to_fill = sum(1 for k in keys if states[k] != "not_selected")
        if ready >= needed:
            status = COVERED
        elif interview is not None and interview < today:
            status = DATE_PASSED
        elif ready + by_interview >= needed:
            status = ON_TRACK
        else:
            status = AT_RISK
        rows.append({
            "projectName": demand["projectName"],
            "customerName": demand["customerName"],
            "interviewDate": interview.isoformat() if interview else None,
            "needed": needed,
            "handedOff": len(keys),
            "ready": ready,
            "expectedByInterview": by_interview,
            "behindPace": late,
            "short": max(0, needed - ready - by_interview) if status == AT_RISK else 0,
            # How many more people would have to be handed off even if every case got there.
            "toHandOff": max(0, needed - open_to_fill),
            "status": status,
        })
    rows.sort(key=lambda r: (_ORDER[r["status"]], r["interviewDate"] or "9999", r["projectName"]))

    return {
        "forecast": True,
        "history": history,
        "minHistory": MIN_HISTORY,
        "medianDays": median_days,
        "basis": (f"A case under way is expected ready on its handoff day plus {median_days} days, the median "
                  f"time to readiness of the {history} cleared cases. A forecast from past cases, not a promise."),
        "underWay": len(under_way),
        "onPace": len(on_pace),
        "behindPace": len(behind),
        # When the cases on pace are expected ready: the earliest and the latest day.
        "nextReady": due[0].isoformat() if due else None,
        "lastReady": due[-1].isoformat() if due else None,
        "demands": rows[:SHOWN],
        "demandsShown": min(SHOWN, len(rows)),
        "demandsWithCases": len(rows),
        "atRisk": sum(1 for r in rows if r["status"] == AT_RISK),
        "demandsWithoutCases": sum(1 for d in open_demands if d["id"] not in by_demand),
    }
