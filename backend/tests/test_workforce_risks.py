"""The eight workforce risks and the readiness forecast on the Readiness page.

Each risk is worked out from stored records by a stated rule; one the records cannot
show is reported as not measured; no person is named. The forecast dates a case by the
pace of cleared cases and makes none without enough of them.
"""
from __future__ import annotations

from datetime import date

from backend.app.database import query_all, query_one
from backend.app.services import forecast, risks

TODAY = date(2027, 1, 10)


def person(pid: str, levels: dict[str, int], *, team: str = "m1", department: str = "Cloud",
           role: str | None = None, skill: int = 50, will: int = 70) -> dict:
    return {"id": pid, "managerId": team, "department": department, "targetRoleId": role,
            "skill": skill, "will": will,
            "levels": [{"skillId": s, "currentLevel": lvl, "targetLevel": 4} for s, lvl in levels.items()]}


def supply_row(skill_id: str, needed: int, ready: int, developing: int = 0, demands: int = 1) -> dict:
    return {"skillId": skill_id, "skillName": skill_id.title(), "openDemands": demands,
            "resourcesNeeded": needed, "ready": ready, "developing": developing}


NAMES = {s: s.title() for s in ("docker", "kafka", "rust", "go", "sql")}


def run(people, roles=(), supply=(), certs=None, waiting=(), interviews=None) -> dict[str, dict]:
    found = risks.workforce_risks(
        people=list(people), skills=[{"id": k, "name": v} for k, v in NAMES.items()], roles=list(roles),
        supply=list(supply), certs=certs or {"verified": 0, "expired": 0, "expiringSoon": []}, window_days=90,
        waiting=list(waiting), interviews=interviews or {"recorded": 0, "passed": 0, "notPassed": 0},
    )
    return {r["key"]: r for r in found}


# --------------------------------------------------------------------------- #
# The eight risks, one rule each
# --------------------------------------------------------------------------- #

def test_all_eight_come_in_the_specifications_order_each_saying_how_it_is_measured():
    found = run([person("a", {"docker": 3})])
    assert list(found) == ["singlePoint", "certificationExpiry", "benchShelfLife", "knowledgeConcentration",
                           "demandAheadOfSupply", "clientRejection", "capabilityAttrition", "succession"]
    for r in found.values():
        assert r["level"] in ("act", "watch", "clear", "not_measured")
        assert r["basis"] and r["action"] and r["summary"]
        assert len(r["items"]) <= risks.ITEMS


def test_a_skill_an_open_demand_needs_held_by_one_or_two_people_is_a_single_point():
    people = [person("a", {"docker": 3, "kafka": 4}), person("b", {"kafka": 5}), person("c", {"kafka": 3}),
              person("d", {"docker": 2})]                       # below the verified level: not a holder
    found = run(people, supply=[supply_row("docker", 1, 1), supply_row("kafka", 1, 3)])["singlePoint"]
    assert found["level"] == "act"
    assert found["items"] == ["Docker: 1 person at level 3+, needed by 1 open demand"]


def test_a_single_point_only_a_target_role_needs_is_watched_and_nobody_holding_it_is_not_one():
    role = {"id": "r1", "title": "Platform Engineer", "requiredSkills": [{"skillId": "rust", "minLevel": 3},
                                                                       {"skillId": "go", "minLevel": 3}]}
    people = [person("a", {"rust": 4}, role="r1")]
    found = run(people, roles=[role])["singlePoint"]
    assert found["level"] == "watch"
    assert [i.split(":")[0] for i in found["items"]] == ["Rust"]          # Go is held by nobody
    assert run(people, roles=[{**role, "id": "r2"}])["singlePoint"]["level"] == "clear"   # nobody works toward it


def test_certifications_act_within_thirty_days_and_are_not_measured_before_any_is_verified():
    assert run([])["certificationExpiry"]["level"] == "not_measured"
    soon = {"verified": 5, "expired": 1, "expiringSoon": [{"daysLeft": 12}, {"daysLeft": 70}]}
    found = run([], certs=soon)["certificationExpiry"]
    assert (found["level"], found["figure"]) == ("act", "2 within 90 days")
    assert found["items"] == ["1 certification expires within 30 days", "1 certification in 31 to 90 days",
                              "1 certification already expired"]
    assert run([], certs={**soon, "expiringSoon": [{"daysLeft": 70}]})["certificationExpiry"]["level"] == "watch"
    assert run([], certs={"verified": 5, "expired": 0, "expiringSoon": []})["certificationExpiry"]["level"] == "clear"


def test_the_bench_is_not_measured_and_says_what_would_measure_it():
    found = run([person("a", {"docker": 3})])["benchShelfLife"]
    assert (found["level"], found["figure"], found["items"]) == ("not_measured", None, [])
    assert found["action"].startswith("To measure it")


def test_a_skill_whose_every_holder_is_in_one_team_is_concentrated():
    team = [person(p, {"kafka": 4}, team="m1", department="Data") for p in "abc"]
    found = run(team, supply=[supply_row("kafka", 1, 3)])["knowledgeConcentration"]
    assert found["level"] == "watch"
    assert found["items"] == ["Kafka: all 3 holders in one team (Data), needed by 1 open demand"]
    spread = team[:2] + [person("c", {"kafka": 4}, team="m2")]
    assert run(spread, supply=[supply_row("kafka", 1, 3)])["knowledgeConcentration"]["level"] == "clear"
    # Two holders are a single point, not a concentration.
    assert run(team[:2], supply=[supply_row("kafka", 1, 2)])["knowledgeConcentration"]["level"] == "clear"


def test_demand_ahead_of_supply_acts_where_the_people_developing_cannot_close_the_gap():
    covered_by_learners = supply_row("go", 4, 2, developing=2)
    found = run([], supply=[covered_by_learners])["demandAheadOfSupply"]
    assert (found["level"], found["items"]) == ("watch", ["Go: 4 needed, 2 ready, 2 developing"])
    found = run([], supply=[covered_by_learners, supply_row("rust", 3, 0, developing=1)])["demandAheadOfSupply"]
    assert found["level"] == "act" and found["items"][0].startswith("Rust: 3 needed")
    assert run([], supply=[supply_row("sql", 2, 5)])["demandAheadOfSupply"]["level"] == "clear"


def test_a_resume_ready_to_send_for_someone_below_eighty_percent_is_acted_on():
    waiting = [{"projectName": "Claims", "readinessNow": 67}, {"projectName": "Ledger", "readinessNow": 80}]
    found = run([], waiting=waiting)["clientRejection"]
    assert (found["level"], found["items"]) == ("act", ["Claims: 67% of the project's required skills met"])
    not_passed = run([], waiting=waiting[1:], interviews={"recorded": 4, "passed": 3, "notPassed": 1})
    assert not_passed["clientRejection"]["level"] == "watch"
    assert run([], waiting=waiting[1:])["clientRejection"]["level"] == "clear"


def test_attrition_is_measured_by_high_skill_and_low_will_and_acts_when_a_scarce_holder_is_among_them():
    people = [person("a", {"docker": 3}, skill=80, will=40),          # Retain & Coach, holds a scarce skill
              person("b", {"kafka": 3}, skill=80, will=40),
              person("c", {"kafka": 3}, skill=80, will=90),
              person("d", {"kafka": 3}, skill=40, will=40)]
    found = run(people, supply=[supply_row("docker", 1, 1), supply_row("kafka", 1, 3)])["capabilityAttrition"]
    assert (found["level"], found["figure"]) == ("act", "2 people")
    assert "no resignation or turnover records" in found["basis"]
    calm = run(people[1:], supply=[supply_row("kafka", 1, 3)])["capabilityAttrition"]
    assert calm["level"] == "watch"


def test_a_leading_role_with_nobody_meeting_all_its_skills_has_no_successor():
    architect = {"id": "arch", "title": "Cloud Architect", "requiredSkills": [{"skillId": "go", "minLevel": 3},
                                                                            {"skillId": "sql", "minLevel": 4}]}
    developer = {"id": "dev", "title": "Go Developer", "requiredSkills": [{"skillId": "go", "minLevel": 3}]}
    almost = person("a", {"go": 5, "sql": 3}, role="arch")             # sql below the role's level
    found = run([almost], roles=[architect, developer])["succession"]
    assert (found["level"], found["figure"]) == ("act", "1 of 1 roles")          # the developer role is not leading
    assert found["items"] == ["Cloud Architect: 0 ready of 1 working toward it"]
    ready = person("b", {"go": 3, "sql": 4}, role="arch")
    assert run([almost, ready], roles=[architect])["succession"]["level"] == "watch"
    assert run([almost, ready, {**ready, "id": "c"}], roles=[architect])["succession"]["level"] == "clear"


# --------------------------------------------------------------------------- #
# The forecast
# --------------------------------------------------------------------------- #

def case(handed: str, *, cleared: bool = False, outcome: str | None = None) -> dict:
    return {"handedOffAt": f"{handed}T09:00:00Z",
            "check": {"status": "cleared", "signedOffAt": "2027-01-01"} if cleared else None,
            "decision": {"outcome": outcome} if outcome else None}


def demand(did: str, needed: int, interview: str) -> dict:
    return {"id": did, "projectName": did.title(), "customerName": "Client", "resourcesRequired": needed,
            "clientInterviewDate": f"{interview}T10:00:00Z"}


PACE = {"cases": 4, "medianDays": 20}


def test_nothing_is_forecast_without_three_cleared_cases():
    found = forecast.readiness_forecast([("u", "d", case("2027-01-01"))], [demand("d", 1, "2027-02-01")],
                                        {"cases": 2, "medianDays": 25}, TODAY)
    assert found["forecast"] is False and "2 of the 3" in found["basis"]


def test_a_case_is_expected_ready_its_handoff_day_plus_the_usual_pace():
    cases = [("a", "d", case("2027-01-01")),       # expected 21 Jan: before the interview
             ("b", "d", case("2027-01-05")),       # expected 25 Jan: after it
             ("c", "d", case("2026-12-01"))]       # expected 21 Dec: behind the usual pace
    found = forecast.readiness_forecast(cases, [demand("d", 2, "2027-01-22")], PACE, TODAY)
    assert (found["underWay"], found["onPace"], found["behindPace"]) == (3, 2, 1)
    assert (found["nextReady"], found["lastReady"]) == ("2027-01-21", "2027-01-25")
    (row,) = found["demands"]
    assert (row["ready"], row["expectedByInterview"], row["behindPace"], row["status"], row["short"]) == \
        (0, 1, 1, "at_risk", 1)
    assert "20 days" in found["basis"] and "not a promise" in found["basis"]


def test_a_demand_is_covered_on_track_or_past_its_date_and_not_selected_fills_nothing():
    pace = forecast.readiness_forecast
    covered = pace([("a", "d", case("2027-01-01", cleared=True)), ("b", "d", case("2027-01-01", outcome="started"))],
                   [demand("d", 2, "2027-01-12")], PACE, TODAY)
    assert covered["demands"][0]["status"] == "covered"
    on_track = pace([("a", "d", case("2027-01-01", cleared=True)), ("b", "d", case("2027-01-02"))],
                    [demand("d", 2, "2027-01-30")], PACE, TODAY)
    assert on_track["demands"][0]["status"] == "on_track"
    passed = pace([("a", "d", case("2027-01-01", outcome="not_selected"))], [demand("d", 1, "2027-01-05")], PACE, TODAY)
    assert (passed["demands"][0]["ready"], passed["demands"][0]["status"]) == (0, "date_passed")
    assert passed["demands"][0]["toHandOff"] == 1                     # the one handed off was turned down
    few = pace([("a", "d", case("2027-01-02"))], [demand("d", 3, "2027-02-01")], PACE, TODAY)["demands"][0]
    assert (few["status"], few["short"], few["toHandOff"]) == ("at_risk", 2, 2)
    none = pace([("a", "d", case("2027-01-01"))], [demand("d", 1, "2027-02-01"), demand("e", 1, "2027-02-01")],
                PACE, TODAY)
    assert (none["demandsWithCases"], none["demandsWithoutCases"]) == (1, 1)


# --------------------------------------------------------------------------- #
# On the Readiness page, from the sample records
# --------------------------------------------------------------------------- #

def test_the_readiness_page_has_the_eight_risks_and_the_forecast_and_names_nobody(leadership, manager):
    overview = leadership.get("/api/analytics/leadership").json()
    assert [r["key"] for r in overview["risks"]][0] == "singlePoint" and len(overview["risks"]) == 8
    assert overview["forecast"]["forecast"] in (True, False)
    assert manager.get("/api/analytics/leadership").status_code == 200

    text = str(overview["risks"]) + str(overview["forecast"])
    names = [r["name"] for r in query_all("SELECT name FROM users")]
    assert not [n for n in names if n in text]


def test_each_single_point_skill_has_the_holders_it_states(leadership):
    found = next(r for r in leadership.get("/api/analytics/leadership").json()["risks"] if r["key"] == "singlePoint")
    for item in found["items"]:
        skill, rest = item.split(": ", 1)
        stated = int(rest.split(" ")[0])
        held = query_one(
            "SELECT COUNT(*) FROM user_skills us JOIN users u ON u.id = us.userId JOIN skills s ON s.id = us.skillId "
            "WHERE u.role = 'employee' AND s.name = ? AND us.currentLevel >= 3", (skill,))[0]
        assert held == stated <= 2


def test_the_analytics_copilot_is_given_the_risks_and_the_forecast(leadership):
    from backend.app.services import analytics
    context = analytics.org_context()
    assert "Workforce risks" in context and "Readiness forecast" in context
    assert "Bench readiness and shelf life (not measured)" in context
