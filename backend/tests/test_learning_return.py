"""Return on learning on the L&D page: the ten value metrics of the analytics
specification.

What the records hold is measured by a stated rule; what they do not (money, bench
time, hires from outside) is reported as not measured with the record that would
measure it; one the records half cover says which half; no person is named.
"""
from __future__ import annotations

from backend.app.database import query_all, query_one
from backend.app.services import learning_return as lr

ORDER = ["learningInvestment", "readinessImprovement", "gapClosure", "completionEffectiveness",
         "deploymentSuccess", "benchUtilisation", "internalMobility", "revenueEnabled",
         "learningToDeployment", "developmentRoi"]
NOT_RECORDED = {"benchUtilisation", "internalMobility", "revenueEnabled", "developmentRoi"}


def track(*, trained=True, trained_at="2026-11-01", at_handoff=50, now=75, closed=("Docker",),
          interview=None, decision=None, started_on=None) -> tuple[dict, dict]:
    progress = {"trained": trained, "trainedAt": trained_at if trained else None,
                "interview": {"outcome": interview} if interview else None,
                "decision": {"outcome": decision, "startedOn": started_on} if decision else None}
    return progress, {"atHandoff": at_handoff, "now": now, "closed": list(closed)}


def run(*, time_spent=None, tracks=(), gaps=(), approvals=()) -> dict[str, dict]:
    result = lr.learning_return(time_spent=time_spent or {}, tracks=list(tracks), gaps=list(gaps),
                                approvals=list(approvals))
    return {m["key"]: m for m in result["metrics"]}


def test_the_ten_metrics_come_in_the_specifications_order_and_say_how_they_are_measured():
    result = lr.learning_return(time_spent={}, tracks=[], gaps=[], approvals=[])
    assert [m["key"] for m in result["metrics"]] == ORDER
    for m in result["metrics"]:
        assert set(m) == {"key", "title", "state", "figure", "summary", "basis", "missing"}
        assert m["state"] in ("measured", "partial", "not_measured") and m["basis"] and m["summary"]
    assert result["measured"] + result["partial"] + result["notMeasured"] == 10


def test_what_the_records_do_not_hold_is_never_measured_and_says_what_would_measure_it():
    full = run(time_spent={"a": {"steps": 2, "minutes": 120}},
               tracks=[track(interview="passed", decision="started", started_on="2026-11-10")],
               gaps=[{"userId": "a", "skillId": "s", "foundAt": "2026-10-01"}],
               approvals=[{"userId": "a", "skillId": "s", "reviewedAt": "2026-10-11"}])
    for key in NOT_RECORDED:
        assert full[key]["state"] == "not_measured" and full[key]["figure"] is None
        assert full[key]["missing"].startswith("Record ")
    # Whatever the records hold is measured, and needs nothing more recorded.
    for key in set(ORDER) - NOT_RECORDED - {"learningInvestment"}:
        assert full[key]["state"] == "measured" and full[key]["missing"] is None, key


def test_learning_investment_is_time_per_person_with_a_plan_and_says_spend_is_missing():
    found = run(time_spent={"a": {"steps": 3, "minutes": 240}, "b": {"steps": 1, "minutes": 120},
                            "c": {"steps": 2, "minutes": 0}})["learningInvestment"]
    assert (found["state"], found["figure"]) == ("partial", "2.0 h")          # 360 minutes over 3 people
    assert "3 people" in found["summary"] and "Spend is not recorded" in found["summary"]
    assert found["missing"] == "Record what each course or track costs."
    assert run(time_spent={"a": {"steps": 2, "minutes": 0}})["learningInvestment"]["state"] == "not_measured"


def test_readiness_improvement_compares_handoff_with_now_over_complete_tracks_only():
    found = run(tracks=[track(at_handoff=40, now=80), track(at_handoff=60, now=80),
                        track(trained=False, at_handoff=0, now=100)])["readinessImprovement"]
    assert found["figure"] == "+30 points"                                    # 50% at handoff, 80% now
    assert "50% at handoff, 80% now" in found["summary"] and "2 completed project tracks" in found["summary"]
    assert run(tracks=[track(trained=False)])["readinessImprovement"]["state"] == "not_measured"
    # A case handed off before baselines were kept has no handoff share and is left out.
    assert run(tracks=[track(at_handoff=None)])["readinessImprovement"]["state"] == "not_measured"


def test_a_gap_closes_on_the_first_proof_approved_after_it_was_found():
    gaps = [{"userId": "a", "skillId": "s", "foundAt": "2026-10-05T09:00:00Z"},
            {"userId": "a", "skillId": "s", "foundAt": "2026-10-01T09:00:00Z"},     # found twice: the first counts
            {"userId": "b", "skillId": "s", "foundAt": "2026-10-01T09:00:00Z"},
            {"userId": "c", "skillId": "t", "foundAt": "2026-10-01T09:00:00Z"}]
    approvals = [{"userId": "a", "skillId": "s", "reviewedAt": "2026-10-21T10:00:00Z"},
                 {"userId": "a", "skillId": "s", "reviewedAt": "2026-10-11T10:00:00Z"},
                 {"userId": "b", "skillId": "s", "reviewedAt": "2026-09-20T10:00:00Z"},  # before it was found
                 {"userId": "c", "skillId": "x", "reviewedAt": "2026-10-03T10:00:00Z"}]  # another skill
    found = run(gaps=gaps, approvals=approvals)["gapClosure"]
    assert found["figure"] == "10 days" and "2 of 3 found are still open" in found["summary"]
    none = run(gaps=gaps[2:], approvals=approvals[2:])["gapClosure"]
    assert none["state"] == "not_measured" and none["summary"] == "2 gaps found; none closed with approved proof yet."


def test_tracks_that_closed_a_gap_count_those_meeting_a_requirement_they_did_not_at_handoff():
    found = run(tracks=[track(closed=("Docker",)), track(closed=()), track(trained=False, closed=("Kafka",)),
                        track(closed=())])["completionEffectiveness"]
    assert found["figure"] == "50%" and "2 of 4 project tracks" in found["summary"]
    assert "3 of the 4 are complete" in found["summary"]


def test_deployment_success_is_the_interviews_passed_after_a_track():
    found = run(tracks=[track(interview="passed"), track(interview="passed"), track(interview="not_passed"),
                        track()])["deploymentSuccess"]
    assert found["figure"] == "67%" and "2 of 3 client interviews" in found["summary"]
    assert run(tracks=[track()])["deploymentSuccess"]["state"] == "not_measured"


def test_learning_to_deployment_counts_from_the_tracks_last_step_to_the_start():
    found = run(tracks=[
        track(trained_at="2026-11-01T12:00:00Z", decision="started", started_on="2026-11-09"),
        track(trained_at="2026-11-01", decision="started", started_on="2026-11-21"),
        track(trained_at="2026-11-01", decision="started", started_on="2026-11-11"),
        track(trained_at="2026-11-01", decision="not_selected"),
    ])["learningToDeployment"]
    assert found["figure"] == "10 days" and "3 people" in found["summary"] and "(8 to 20 days)" in found["summary"]
    mobility = run(tracks=[track(decision="started", started_on="2026-11-09")])["internalMobility"]
    assert mobility["figure"] is None and "1 person started on a client project" in mobility["summary"]


# --------------------------------------------------------------------------- #
# On the L&D page, from the sample records
# --------------------------------------------------------------------------- #

def test_the_ld_page_has_the_ten_metrics_and_names_nobody(ld, leadership, manager):
    found = ld.get("/api/analytics/ld").json()["learningReturn"]
    assert [m["key"] for m in found["metrics"]] == ORDER
    assert leadership.get("/api/analytics/ld").status_code == manager.get("/api/analytics/ld").status_code == 200
    names = [r["name"] for r in query_all("SELECT name FROM users")]
    assert not [n for n in names if n in str(found)]


def test_the_time_per_person_is_what_the_learning_plans_hold(ld):
    found = next(m for m in ld.get("/api/analytics/ld").json()["learningReturn"]["metrics"]
                 if m["key"] == "learningInvestment")
    minutes, people = query_one(
        "SELECT SUM(COALESCE(timeSpentMins, 0)), COUNT(DISTINCT userId) FROM learning_plans")
    assert found["figure"] == f"{minutes / 60 / people:.1f} h"


def test_the_interview_pass_rate_after_a_track_is_what_the_records_hold(ld):
    found = next(m for m in ld.get("/api/analytics/ld").json()["learningReturn"]["metrics"]
                 if m["key"] == "deploymentSuccess")
    held, passed = query_one(
        "SELECT COUNT(*), SUM(i.outcome = 'passed') FROM client_interviews i WHERE EXISTS ("
        " SELECT 1 FROM learning_plans p WHERE p.userId = i.userId AND p.demandId = i.demandId"
        " AND p.purpose = 'project_hiring')"
        " AND EXISTS (SELECT 1 FROM skill_baselines b WHERE b.userId = i.userId AND b.demandId = i.demandId)")
    if held:
        assert found["figure"] == f"{int(100 * passed / held + 0.5)}%"          # halves up, as on screen
    else:
        assert found["state"] == "not_measured"


def test_the_analytics_copilot_is_given_the_return_on_learning():
    from backend.app.services import analytics
    context = analytics.org_context()
    assert "Return on learning" in context
    assert "Capability development ROI (not measured)" in context
    assert "Learning investment per person (partly measured)" in context
