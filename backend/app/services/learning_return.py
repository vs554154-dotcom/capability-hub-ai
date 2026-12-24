"""Return on learning: the ten value metrics of the analytics specification, from stored
records.

What the records hold is measured and says how; what they do not hold (money, bench
time, hires from outside) is reported as not measured, with the record that would
measure it. One metric the records half cover (time spent, but no spend) is measured
for the half they cover and says which half is missing. Nothing is estimated, and no
person is named: a manager may read these figures too.

Each metric reads:  key, title, state ("measured", "partial" or "not_measured"),
figure (short, or None), summary (one sentence), basis (how it is measured) and
missing (the record to keep that would measure it, or complete it; None when nothing
is missing from the records, only data in them).
"""
from __future__ import annotations

from datetime import date
from statistics import mean, median
from typing import Any

from ..numeric import js_round
from ..repositories.client_decisions import STARTED
from ..repositories.client_interviews import PASSED

MEASURED, PARTIAL, NOT_MEASURED = "measured", "partial", "not_measured"


def _day(moment: str | None) -> date | None:
    try:
        return date.fromisoformat(moment[:10]) if moment else None
    except ValueError:
        return None


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _metric(key: str, title: str, state: str, figure: str | None, summary: str, basis: str,
            missing: str | None = None) -> dict[str, Any]:
    return {"key": key, "title": title, "state": state, "figure": figure, "summary": summary,
            "basis": basis, "missing": missing}


def _days(values: list[int]) -> str:
    return _plural(js_round(median(values)), "day")


def learning_investment(time_spent: dict[str, dict[str, int]]) -> dict[str, Any]:
    """1. Time put into learning per person with a plan. Spend is not recorded."""
    people = [t for t in time_spent.values() if t["steps"]]
    minutes = sum(t["minutes"] for t in people)
    missing = "Record what each course or track costs."
    basis = ("The minutes people enter when they finish a learning step, added up and divided by "
             "the people with a learning plan.")
    if not people or not minutes:
        return _metric("learningInvestment", "Learning investment per person", NOT_MEASURED, None,
                       "Nobody has recorded time on a learning step yet.", basis, missing)
    return _metric(
        "learningInvestment", "Learning investment per person", PARTIAL, f"{minutes / 60 / len(people):.1f} h",
        f"{js_round(minutes / 60):,} hours recorded by {_plural(len(people), 'person', 'people')} "
        "with a learning plan. Spend is not recorded, so this is time only.", basis, missing)


def readiness_improvement(tracks: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """2. For project tracks that are complete: the share of the project's requirements
    met at handoff against now."""
    done = [r for p, r in tracks if p["trained"] and r.get("atHandoff") is not None and r.get("now") is not None]
    basis = ("For each project learning track that is complete: the share of the project's required "
             "skills the person met at handoff against the share met now, averaged. The specification "
             "compares readiness before and after training; this is that comparison for the project the "
             "training was for.")
    if not done:
        return _metric("readinessImprovement", "Readiness improvement", NOT_MEASURED, None,
                       "No learning track for a project is complete yet.", basis)
    before, after = mean(r["atHandoff"] for r in done), mean(r["now"] for r in done)
    gain = js_round(after - before)
    return _metric(
        "readinessImprovement", "Readiness improvement", MEASURED, f"{gain:+d} points",
        f"Requirements met: {js_round(before)}% at handoff, {js_round(after)}% now, over "
        f"{_plural(len(done), 'completed project track')}.", basis)


def gap_closure(gaps: list[dict[str, Any]], approvals: list[dict[str, Any]]) -> dict[str, Any]:
    """3. Days from a gap being found to a manager approving proof of that skill."""
    found: dict[tuple[str, str], str] = {}
    for g in gaps:
        key = (g["userId"], g["skillId"])
        if g.get("foundAt") and (key not in found or g["foundAt"] < found[key]):
            found[key] = g["foundAt"]
    proof: dict[tuple[str, str], list[str]] = {}
    for a in approvals:
        if a.get("reviewedAt"):
            proof.setdefault((a["userId"], a["skillId"]), []).append(a["reviewedAt"])
    closed = []
    for key, at in found.items():
        after = sorted(r for r in proof.get(key, []) if r > at)
        if after and _day(after[0]) and _day(at):
            closed.append((_day(after[0]) - _day(at)).days)
    basis = ("A gap is found when a Level-1 assessment names a skill, or a client interview finds it weak. "
             "It is closed on the day a manager approves proof of that skill after it was found: the same "
             "rule the Learning Concierge uses. Calendar days, the median over the gaps closed.")
    title = "Time to close a skill gap"
    if not found:
        return _metric("gapClosure", title, NOT_MEASURED, None,
                       "No assessment or client interview has found a gap yet.", basis)
    still = len(found) - len(closed)
    if not closed:
        return _metric("gapClosure", title, NOT_MEASURED, None,
                       f"{_plural(len(found), 'gap')} found; none closed with approved proof yet.", basis)
    return _metric(
        "gapClosure", title, MEASURED, _days(closed),
        f"The median over {_plural(len(closed), 'gap')} closed with approved proof "
        f"({min(closed)} to {max(closed)} days); {still} of {len(found)} found are still open.", basis)


def completion_effectiveness(tracks: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """4. Of the project tracks given, those that closed at least one of the project's
    requirements since handoff."""
    basis = ("Of the learning tracks given for a client project, those whose person now meets at least "
             "one of the project's requirements they did not meet at handoff.")
    title = "Tracks that closed a gap"
    if not tracks:
        return _metric("completionEffectiveness", title, NOT_MEASURED, None,
                       "No learning track has been given for a project yet.", basis)
    closing = sum(1 for _, r in tracks if r.get("closed"))
    finished = sum(1 for p, _ in tracks if p["trained"])
    return _metric(
        "completionEffectiveness", title, MEASURED, f"{js_round(100 * closing / len(tracks))}%",
        f"{closing} of {_plural(len(tracks), 'project track')} closed one of the project's requirements; "
        f"{finished} of the {len(tracks)} are complete.", basis)


def deployment_success(tracks: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """5. Client interviews passed by people given a learning track for that project."""
    held = [p["interview"] for p, _ in tracks if p.get("interview")]
    basis = ("Client interviews passed ÷ client interviews recorded, for people given a learning track "
             "for that project. A manager records each interview as the client tells them.")
    title = "Deployment success rate"
    if not held:
        return _metric("deploymentSuccess", title, NOT_MEASURED, None,
                       "No client interview is recorded yet for someone given a track.", basis)
    passed = sum(1 for i in held if i["outcome"] == PASSED)
    return _metric("deploymentSuccess", title, MEASURED, f"{js_round(100 * passed / len(held))}%",
                   f"{passed} of {_plural(len(held), 'client interview')} passed after a learning track.", basis)


def bench_utilisation() -> dict[str, Any]:
    """6. Not in the records: bench days."""
    return _metric(
        "benchUtilisation", "Bench utilisation improvement", NOT_MEASURED, None,
        "CyBridge does not record who is waiting for a project, or since when.",
        "Fewer days on the bench after upskilling needs each person's availability and the day it began.",
        "Record each person's availability and the day it began.")


def internal_mobility(tracks: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """7. Not in the records: roles filled from outside. What is known is said."""
    started = sum(1 for p, _ in tracks if (p.get("decision") or {}).get("outcome") == STARTED)
    return _metric(
        "internalMobility", "Internal mobility conversion", NOT_MEASURED, None,
        f"Hires from outside are not recorded. {_plural(started, 'person', 'people')} "
        "started on a client project after a learning track.",
        "The share of project roles filled by reskilling people already here needs the roles filled "
        "by hiring from outside as well.",
        "Record the project roles filled by hiring from outside.")


def revenue_enabled() -> dict[str, Any]:
    """8. Not in the records: contract values."""
    return _metric(
        "revenueEnabled", "Revenue enabled by readiness", NOT_MEASURED, None,
        "The value of client contracts is not recorded.",
        "The value of the contracts that people met the readiness bar for needs each project's contract value.",
        "Record each project's contract value.")


def learning_to_deployment(tracks: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """9. Days from finishing a project's track to starting on the project."""
    days = []
    for p, _ in tracks:
        decision = p.get("decision") or {}
        done, started = _day(p.get("trainedAt")), _day(decision.get("startedOn"))
        if decision.get("outcome") == STARTED and done and started:
            days.append((started - done).days)
    basis = ("Calendar days from the last step of a project's learning track to the day the person "
             "started on the project, as the manager recorded it: the median over the people who started.")
    title = "Learning to deployment"
    if not days:
        return _metric("learningToDeployment", title, NOT_MEASURED, None,
                       "Nobody has started on a project after finishing its track yet.", basis)
    return _metric("learningToDeployment", title, MEASURED, _days(days),
                   f"The median over {_plural(len(days), 'person', 'people')} who started on the project "
                   f"({min(days)} to {max(days)} days).", basis)


def development_roi() -> dict[str, Any]:
    """10. Not in the records: costs and financial benefits."""
    return _metric(
        "developmentRoi", "Capability development ROI", NOT_MEASURED, None,
        "Learning costs and the money each placement brings are not recorded.",
        "Net financial benefit (billing and hiring savings) ÷ learning and mentoring costs needs all of "
        "those amounts.",
        "Record learning spend, and the billing or hiring savings each placement brings.")


def learning_return(*, time_spent: dict[str, dict[str, int]],
                    tracks: list[tuple[dict[str, Any], dict[str, Any]]],
                    gaps: list[dict[str, Any]], approvals: list[dict[str, Any]]) -> dict[str, Any]:
    """The ten metrics in the specification's order, and how many are measured.

    `tracks`: (case progress, project readiness) for every case given a learning track
    for its project. `gaps`: {userId, skillId, foundAt}; `approvals`: approved proof,
    {userId, skillId, reviewedAt}; `time_spent`: {userId: {steps, minutes}}."""
    metrics = [
        learning_investment(time_spent),
        readiness_improvement(tracks),
        gap_closure(gaps, approvals),
        completion_effectiveness(tracks),
        deployment_success(tracks),
        bench_utilisation(),
        internal_mobility(tracks),
        revenue_enabled(),
        learning_to_deployment(tracks),
        development_roi(),
    ]
    return {
        "metrics": metrics,
        "measured": sum(m["state"] == MEASURED for m in metrics),
        "partial": sum(m["state"] == PARTIAL for m in metrics),
        "notMeasured": sum(m["state"] == NOT_MEASURED for m in metrics),
        "notRecorded": sum(m["missing"] is not None and m["state"] == NOT_MEASURED for m in metrics),
    }
