"""Certification records: recorded by the person or their manager, verified by a manager,
counted in the readiness index while current, and stated on a client resume only when
verified and not expired."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend.app.database import execute
from backend.app.repositories import users
from backend.app.services import analytics, certifications, copilot, talent, verifier
from backend.app.repositories import catalog

AARAV, NEHA, PRIYA = "E1000", "E1005", "E1001"        # Aarav and Neha report to Marcus, Priya does not
TODAY = date.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def cert(**changes):
    return {"name": "Certified Kubernetes Administrator (CKA)", "issuer": "The Linux Foundation",
            "issuedOn": day(-200), "expiresOn": day(530), "credentialId": "LF-1234567"} | changes


@pytest.fixture(autouse=True)
def _no_certifications():
    execute("DELETE FROM certifications")
    yield
    execute("DELETE FROM certifications")


def add(client, **changes):
    return client.post("/api/certifications", json=cert(**changes))


def review(client, cert_id, status="verified", comment="Checked the credential ID with the issuer."):
    return client.post(f"/api/certifications/{cert_id}/review", json={"status": status, "comment": comment})


def test_a_person_records_a_certification_and_it_waits_for_a_manager(employee):
    made = add(employee)
    assert made.status_code == 201, made.text
    c = made.json()["certification"]
    assert (c["userId"], c["status"], c["validity"], c["daysLeft"]) == (AARAV, "pending", "current", 530)
    assert [x["id"] for x in employee.get("/api/certifications").json()] == [c["id"]]


@pytest.mark.parametrize("changes, why", [
    ({"name": ""}, "Certification name is required"),
    ({"issuer": "  "}, "Issuer is required"),
    ({"issuedOn": ""}, "Date issued is required"),
    ({"issuedOn": "12/03/2025"}, "YYYY-MM-DD"),
    ({"issuedOn": "2025-02-30"}, "not a real date"),
    ({"issuedOn": day(3)}, "cannot be in the future"),
    ({"expiresOn": day(-300)}, "after the date issued"),
    ({"expiresOn": day(20 * 365)}, "15 years"),
    ({"credentialUrl": "javascript:alert(1)"}, "web link"),
    ({"skillId": "no-such-skill"}, "not in the catalogue"),
    ({"name": "x" * 161}, "Certification name can be at most 160"),
])
def test_what_is_not_a_certification_is_refused(employee, changes, why):
    answer = add(employee, **changes)
    assert answer.status_code == 400 and why in answer.text, answer.text


def test_one_certification_is_recorded_once(employee):
    assert add(employee).status_code == 201
    again = add(employee, name="certified kubernetes administrator (cka)")
    assert again.status_code == 400 and "already recorded" in again.text
    assert add(employee, issuedOn=day(-100)).status_code == 201          # renewed: another one


def test_one_without_an_expiry_date_does_not_expire(employee):
    c = add(employee, expiresOn=None, name="Professional Scrum Master I (PSM I)").json()["certification"]
    assert c["validity"] == "no_expiry" and "daysLeft" not in c


def test_the_manager_verifies_and_the_verdict_is_theirs(employee, manager):
    c = add(employee).json()["certification"]
    done = review(manager, c["id"])
    assert done.status_code == 200, done.text
    verified = done.json()["certification"]
    assert (verified["status"], verified["reviewedBy"]) == ("verified", "user_2")
    assert verified["reviewComment"] == "Checked the credential ID with the issuer."
    twice = review(manager, c["id"], "rejected")
    assert twice.status_code == 400 and "already been reviewed" in twice.text


def test_who_may_record_and_who_may_verify(employee, manager, ld):
    # Aarav cannot record one for Neha; Marcus can, for his report.
    assert employee.post("/api/certifications", json=cert(userId=NEHA)).status_code == 403
    for_neha = manager.post("/api/certifications", json=cert(userId=NEHA))
    assert for_neha.status_code == 201 and for_neha.json()["certification"]["userId"] == NEHA
    # Aarav cannot verify anything; Marcus not a certification of someone outside his team.
    theirs = ld.post("/api/certifications", json=cert(userId=PRIYA)).json()["certification"]
    assert review(employee, for_neha.json()["certification"]["id"]).status_code == 403
    assert review(manager, theirs["id"]).status_code == 403
    # Nobody verifies their own.
    own = manager.post("/api/certifications", json=cert()).json()["certification"]
    refused = review(manager, own["id"])
    assert refused.status_code == 403 and "Someone else" in refused.text
    # A verdict needs a known status and a note.
    assert review(manager, for_neha.json()["certification"]["id"], "approved").status_code == 400
    assert review(manager, for_neha.json()["certification"]["id"], comment=" ").status_code == 400
    assert manager.post("/api/certifications/cert_nothing/review",
                        json={"status": "verified", "comment": "x"}).status_code == 404


def test_who_sees_whose(employee, manager, ld, anon):
    mine = add(employee).json()["certification"]
    priyas = ld.post("/api/certifications", json=cert(userId=PRIYA)).json()["certification"]
    # An employee gets their own, whatever they ask for.
    assert [c["id"] for c in employee.get(f"/api/certifications?userId={PRIYA}").json()] == [mine["id"]]
    # A manager their team's, and not another team's.
    assert {c["id"] for c in manager.get("/api/certifications").json()} == {mine["id"]}
    assert manager.get(f"/api/certifications?userId={PRIYA}").status_code == 403
    listed = manager.get("/api/certifications").json()[0]
    assert listed["userName"] == users.get_user_by_id(AARAV)["name"]
    # L&D everyone's.
    assert {c["id"] for c in ld.get("/api/certifications").json()} == {mine["id"], priyas["id"]}
    assert anon.get("/api/certifications").status_code == 401


def test_certification_health_counts_verified_current_ones(employee, manager, ld):
    factor = lambda: next(f for f in analytics.readiness_index()["factors"] if f["key"] == "certificationHealth")
    assert factor()["measured"] is False                                   # nothing verified yet
    current = add(employee).json()["certification"]
    old = add(employee, issuedOn=day(-900), expiresOn=day(-10), name="CompTIA Security+", issuer="CompTIA").json()["certification"]
    soon = add(employee, issuedOn=day(-700), expiresOn=day(30), name="SAFe Agilist", issuer="Scaled Agile").json()["certification"]
    waiting = add(employee, name="SnowPro Core Certification", issuer="Snowflake").json()["certification"]
    assert factor()["measured"] is False                                   # waiting ones count for nothing
    for c in (current, old, soon):
        assert review(manager, c["id"]).status_code == 200
    f = factor()
    assert (f["score"], f["measured"]) == (67, True)                       # 2 of 3 not expired
    assert f["basis"] == "2 of 3 verified certifications are current (not expired); 1 expire within 90 days."
    assert analytics.readiness_index()["coverage"] >= 15
    overview = analytics.leadership_overview()
    assert overview["certifications"] == {"verified": 3, "current": 2, "expired": 1, "pending": 1, "score": 67, "expiring": 1}
    assert "Plan the renewal of 1 certification that expire" in " ".join(overview["directives"])
    assert "Verify 1 certification waiting" in " ".join(overview["directives"])
    # A turned-down one counts for nothing either.
    assert review(manager, waiting["id"], "rejected").status_code == 200
    assert factor()["score"] == 67
    # The organisation figures the analytics chat reads carry it too.
    assert "Certification health (15%): 67%" in analytics.org_context()


def test_validity_is_counted_from_today():
    c = {"status": "verified", "expiresOn": day(90)}
    assert certifications.validity(c)["validity"] == "expiring"
    assert certifications.validity({**c, "expiresOn": day(91)})["validity"] == "current"
    assert certifications.validity({**c, "expiresOn": day(0)})["validity"] == "expiring"
    assert certifications.validity({**c, "expiresOn": day(-1)})["validity"] == "expired"
    assert certifications.is_current({**c, "expiresOn": day(0)}) and not certifications.is_current({**c, "expiresOn": day(-1)})


def test_a_client_resume_may_state_a_verified_current_certification(employee, manager):
    good = add(employee, name="AWS Certified Solutions Architect – Associate", issuer="Amazon Web Services").json()["certification"]
    gone = add(employee, issuedOn=day(-900), expiresOn=day(-10), name="CompTIA Security+", issuer="CompTIA").json()["certification"]
    add(employee, name="SnowPro Core Certification", issuer="Snowflake")                   # never verified
    for c in (good, gone):
        review(manager, c["id"])
    aarav = users.get_user_by_id(AARAV)
    facts = talent.resume_facts(aarav, "OPP-1015", {"growthDetail": []})
    assert facts["certifications"] == [{"name": good["name"], "issuer": good["issuer"], "expiresOn": good["expiresOn"]}]
    facts_only = talent.facts_only_resume(facts)
    assert "### Verified certifications" in facts_only and good["name"] in facts_only and "Security+" not in facts_only

    skills = catalog.get_skills()
    written = (f"## {aarav['name']}\n\n### Certifications\n\n"
               f"- {good['name']} ({good['issuer']}), valid until {good['expiresOn']}\n")
    text, v = verifier.client_resume(written, facts, skills, facts_only)
    assert text == written and v.verdict == "passed", v.checks
    # The same name with a hyphen for its dash, and spaced differently, is the same name.
    hyphen = written.replace("–", "-").replace("Solutions Architect", "Solutions  Architect")
    assert verifier.client_resume(hyphen, facts, skills, facts_only)[0] == hyphen
    for claim in ("- CompTIA Security+ certified\n", "- Certified Kubernetes Administrator (CKA)\n"):
        text, v = verifier.client_resume(written + claim, facts, skills, facts_only)
        assert text == facts_only, claim
        found = next(c for c in v.checks if c.name == "Certifications are the recorded ones")
        assert "no record supports" in found.detail


def test_with_none_recorded_a_resume_claims_none(employee):
    facts = talent.resume_facts(users.get_user_by_id(AARAV), "OPP-1015", {"growthDetail": []})
    assert facts["certifications"] == [] and "### Verified certifications" not in talent.facts_only_resume(facts)
    text, v = verifier.client_resume("## Aarav\n\nAWS certified architect.\n", facts, catalog.get_skills(), "facts")
    assert text == "facts"
    assert any("none is recorded" in c.detail for c in v.checks)


def test_the_chat_knows_a_persons_certifications(employee, manager):
    c = add(employee).json()["certification"]
    review(manager, c["id"])
    add(employee, issuedOn=day(-900), expiresOn=day(-10), name="CompTIA Security+", issuer="CompTIA")
    lines = copilot.certification_lines(AARAV)
    assert f"- {c['name']} (The Linux Foundation): verified by a manager; valid until {c['expiresOn']}" in lines
    assert f"- CompTIA Security+ (CompTIA): waiting for a manager to verify it; expired on {day(-10)}" in lines
    assert copilot.certification_lines(NEHA) == "None recorded."
