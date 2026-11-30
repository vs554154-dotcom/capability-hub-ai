"""The hard stop: an output the verifier marked "needs review" holds every later step of its
case - the orchestrator's own and a person's - until someone who may act on that person has
checked it and said what they checked. The output itself is left as it is."""
from __future__ import annotations

from backend.app.database import execute, query_one
from backend.app.services import verifier

from .test_agent_flow import DEMAND, NEHA, answer_all, finish, hand_off, neha, start, suggest  # noqa: F401
from .test_demo_tools import saved_database  # noqa: F401
from .test_next_steps import assessed, automatic_runs, case_row, trained
from .test_orchestrator import sign_in


def flag(agent: str) -> str:
    """Mark the latest run of `agent` on Neha's case as needing review; its id."""
    run = query_one("SELECT id FROM agent_runs WHERE agent = ? AND userId = ? AND demandId = ? AND status = 'succeeded' "
                    "ORDER BY rowid DESC LIMIT 1", (agent, NEHA, DEMAND))
    execute("UPDATE agent_runs SET verdict = 'needs_review' WHERE id = ?", (run["id"],))
    return run["id"]


def give_track(manager):
    track = suggest(manager, demandId=DEMAND)
    return manager.post("/api/learning-plan/assign", json={
        "userId": NEHA, "targetDeadline": track["suggestedDeadline"], "steps": track["steps"], "demandId": DEMAND})


def check(client, run_id: str, note: str = "Looked at the grades; they are fair."):
    return client.post(f"/api/workflow/runs/{run_id}/review", json={"note": note})


def test_a_flagged_level1_result_holds_the_track_until_someone_checks_it(saved_database, manager, neha, monkeypatch):  # noqa: F811
    def held(result, evaluations, levels, proven):
        v = verifier.Verification()
        v.add("The score follows from its parts", verifier.REVIEW, "It does not add up.")
        return result, v
    monkeypatch.setattr(verifier, "assessment_result", held)
    assessed(manager, neha)
    assert automatic_runs("track_builder") == []                        # the orchestrator did not draft one
    row = case_row(manager)
    assert row["stage"] == "assessed" and row["waitingFor"] == "manager"
    assert row["nextAction"] == "Check what the verifier marked first: Level-1 result" and len(row["held"]) == 1
    refused = give_track(manager)
    assert refused.status_code == 409 and refused.json()["needsReview"] == row["held"]
    assert "Workflow page" in refused.json()["error"] and "canOverride" not in refused.json()
    track = suggest(manager, demandId=DEMAND)
    assert manager.post("/api/learning-plan/assign", json={                # no reason sets it aside
        "userId": NEHA, "targetDeadline": track["suggestedDeadline"], "steps": track["steps"], "demandId": DEMAND,
        "overrideReason": "We are in a hurry for this client."}).status_code == 409

    assert check(manager, row["held"][0], "ok").status_code == 400          # say what was checked
    checked = check(manager, row["held"][0]).json()["run"]
    assert checked["reviewedBy"] == "Marcus Sterling" and checked["reviewNote"] == "Looked at the grades; they are fair."
    assert len(automatic_runs("track_builder")) == 1                     # released: drafted at once
    assert case_row(manager)["held"] == []
    assert give_track(manager).status_code == 200
    assert check(manager, row["held"][0], "Checked once more, anyway.").json()["run"]["reviewNote"] == checked["reviewNote"]


def test_a_flagged_handoff_holds_the_persons_test(saved_database, manager, neha):  # noqa: F811
    hand_off(manager)
    run_id = flag("handoff")
    refused = neha.post("/api/agent/generate-jd-assessment", json={"demandId": DEMAND, "assessmentMode": "project_hiring"})
    assert refused.status_code == 409 and refused.json()["needsReview"] == [run_id]
    assert case_row(manager)["waitingFor"] == "manager"
    check(manager, run_id)
    assert start(neha, demandId=DEMAND)["mcqs"]


def test_a_flagged_check_holds_the_sign_off_and_a_flagged_track_holds_the_check(saved_database, manager, neha):  # noqa: F811
    trained(manager, neha)
    pending = manager.get(f"/api/manager/post-assessment/pending/{NEHA}").json()["pending"]
    check_run = flag("post_training_check")
    refused = manager.post(f"/api/manager/post-assessment/{pending['assessment']['id']}/signoff", json={"decision": "cleared"})
    assert refused.status_code == 409 and refused.json()["needsReview"] == [check_run]
    track_run = flag("track_assigner")
    again = manager.post("/api/manager/post-assessment", json={"employeeId": NEHA})
    assert again.status_code == 409 and again.json()["needsReview"] == [track_run]   # the check builds on the track
    for run_id in (track_run, check_run):
        check(manager, run_id)
    assert manager.post(f"/api/manager/post-assessment/{pending['assessment']['id']}/signoff",
                        json={"decision": "cleared"}).status_code == 200


def test_a_later_output_of_the_same_kind_replaces_a_flagged_one(saved_database, manager, neha):  # noqa: F811
    assessed(manager, neha)
    flag("assessment_scorer")
    assert case_row(manager)["held"]
    retaken = start(neha, demandId=DEMAND)                               # she takes the test again
    answer_all(neha, retaken)
    finish(neha, retaken)
    assert case_row(manager)["held"] == []


def test_only_someone_who_may_act_on_the_person_checks_it(saved_database, manager, neha, employee):  # noqa: F811
    assessed(manager, neha)
    run_id = flag("assessment_scorer")
    other_team = query_one("SELECT email FROM users WHERE role = 'manager' AND id != "
                           "(SELECT managerId FROM users WHERE id = ?) AND email IS NOT NULL LIMIT 1", (NEHA,))["email"]
    assert check(employee, run_id).status_code == 403
    assert check(neha, run_id).status_code == 403
    assert check(sign_in(other_team), run_id).status_code == 403
    assert check(sign_in("sarah.jenkins@capabilityhub.ai"), run_id).status_code == 200   # L&D may
    assert check(manager, "run_nothing").status_code == 404


def test_only_a_flagged_output_is_checked_and_a_checked_one_leaves_the_list(saved_database, manager, neha):  # noqa: F811
    assessed(manager, neha)
    passed = query_one("SELECT id FROM agent_runs WHERE agent = 'handoff' AND userId = ?", (NEHA,))["id"]
    assert check(manager, passed).status_code == 400
    run_id = flag("assessment_scorer")
    overview = manager.get("/api/workflow/agents").json()
    assert run_id in [r["id"] for r in overview["toReview"]]
    check(manager, run_id)
    overview = manager.get("/api/workflow/agents").json()
    assert run_id not in [r["id"] for r in overview["toReview"]]
    detail = manager.get(f"/api/workflow/cases/{NEHA}/{DEMAND}").json()
    shown = next(r for r in detail["runs"] if r["id"] == run_id)
    assert shown["reviewedBy"] == "Marcus Sterling" and shown["reviewedAt"]
    assert case_row(manager)["toReview"] == 0
