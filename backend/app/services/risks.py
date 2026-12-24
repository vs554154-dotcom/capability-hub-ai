"""The eight workforce risks of the analytics specification, from stored records.

Each risk is worked out from records the analytics service has already read, and says
how. A risk the records cannot show is reported as not measured, with what would
measure it; where only a nearby signal is stored, the risk is measured by that signal
and says so. Nothing is estimated, and no person is named: a manager may read these
figures too.

Each risk reads:  key, title, level ("act", "watch", "clear" or "not_measured"),
figure (short, or None), summary (one sentence), items (at most five lines),
basis (how it is measured) and action (what to do, or what would measure it).
"""
from __future__ import annotations

import re
from typing import Any

from .matching import VERIFIED_LEVEL

ACT, WATCH, CLEAR, NOT_MEASURED = "act", "watch", "clear", "not_measured"

# Below this share of a project's required skills, the matching engine says a person
# needs upskilling before the client interview.
READY_SHARE = 80
# Skill and Will at or above this: the Skill-vs-Will matrix's line.
MATRIX_LINE = 60
# Certifications expiring within this many days need action now; within
# certifications.EXPIRING_DAYS, watching.
URGENT_DAYS = 30
# A skill this few people hold at the verified level depends on them.
FEW_HOLDERS = 2
# Target roles that lead others or own a design.
LEADERSHIP_ROLE = re.compile(r"\b(Architect|Manager|Lead|Head|Principal|Director)\b", re.I)
ITEMS = 5


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _risk(key: str, title: str, level: str, figure: str | None, summary: str,
          items: list[str], basis: str, action: str) -> dict[str, Any]:
    return {"key": key, "title": title, "level": level, "figure": figure, "summary": summary,
            "items": items[:ITEMS], "basis": basis, "action": action}


def _holders(people: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Who holds each skill at the verified level."""
    held: dict[str, list[dict[str, Any]]] = {}
    for p in people:
        for s in p["levels"]:
            if s["currentLevel"] >= VERIFIED_LEVEL:
                held.setdefault(s["skillId"], []).append(p)
    return held


def _critical(people: list[dict[str, Any]], roles: list[dict[str, Any]],
              supply: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """The skills that matter now: those open demands need, and those a target role
    someone is working toward requires. For each, how many open demands and how many
    such roles name it."""
    critical: dict[str, dict[str, int]] = {}
    for row in supply:
        if row.get("skillId"):
            critical.setdefault(row["skillId"], {"demands": 0, "roles": 0})["demands"] += row["openDemands"]
    targeted = {p["targetRoleId"] for p in people if p.get("targetRoleId")}
    for role in roles:
        if role["id"] in targeted:
            for r in role["requiredSkills"]:
                critical.setdefault(r["skillId"], {"demands": 0, "roles": 0})["roles"] += 1
    return critical


def _needed_by(need: dict[str, int]) -> str:
    if need["demands"]:
        return f"needed by {_plural(need['demands'], 'open demand')}"
    return f"required by {_plural(need['roles'], 'target role')}"


# --------------------------------------------------------------------------- #
# The eight risks
# --------------------------------------------------------------------------- #

def single_point(critical: dict[str, dict[str, int]], holders: dict[str, list[dict[str, Any]]],
                 names: dict[str, str]) -> tuple[dict[str, Any], set[str]]:
    """1. Skills that matter now held at the verified level by only one or two people.
    Also returns those skills, for the attrition risk."""
    flagged = sorted(
        (sid for sid, need in critical.items() if 0 < len(holders.get(sid, [])) <= FEW_HOLDERS),
        key=lambda sid: (-critical[sid]["demands"], len(holders[sid]), -critical[sid]["roles"], names.get(sid, sid)),
    )
    for_demand = [sid for sid in flagged if critical[sid]["demands"]]
    level = ACT if for_demand else WATCH if flagged else CLEAR
    return _risk(
        "singlePoint", "Single-point dependency", level,
        _plural(len(flagged), "skill") if flagged else None,
        (f"{_plural(len(flagged), 'skill')} that {'matters' if len(flagged) == 1 else 'matter'} now "
         f"{'rests' if len(flagged) == 1 else 'rest'} on one or two people"
         + (f", {len(for_demand)} of them needed by open demands." if for_demand else ".")
         if flagged else "Every skill open demands need or a target role requires is held by three people or more, or by nobody yet."),
        [f"{names.get(sid, sid)}: {_plural(len(holders[sid]), 'person', 'people')} at level {VERIFIED_LEVEL}+, "
         f"{_needed_by(critical[sid])}" for sid in flagged],
        f"Skills open demands need, or a target role someone works toward requires, held at level "
        f"{VERIFIED_LEVEL} or more (the level matching treats as verified) by only one or two employees.",
        "Pair a second and third person with each holder, starting with the skills open demands need.",
    ), set(flagged)


def certification_expiry(certs: dict[str, Any], window_days: int) -> dict[str, Any]:
    """2. Verified certifications about to lapse, or lapsed."""
    if not certs["verified"]:
        return _risk("certificationExpiry", "Certification expiry", NOT_MEASURED, None,
                     "No certification has been verified yet.", [],
                     "Verified certifications by expiry date.",
                     "Managers verify the certifications people add; then their expiry dates count here.")
    soon = certs["expiringSoon"]
    urgent = sum(1 for c in soon if c["daysLeft"] <= URGENT_DAYS)
    later = len(soon) - urgent
    expired = certs["expired"]
    level = ACT if urgent else WATCH if later or expired else CLEAR
    items = [line for n, line in (
        (urgent, f"{_plural(urgent, 'certification')} expire{'s' if urgent == 1 else ''} within {URGENT_DAYS} days"),
        (later, f"{_plural(later, 'certification')} in {URGENT_DAYS + 1} to {window_days} days"),
        (expired, f"{_plural(expired, 'certification')} already expired"),
    ) if n]
    return _risk(
        "certificationExpiry", "Certification expiry", level,
        f"{len(soon)} within {window_days} days" if soon else (f"{expired} expired" if expired else None),
        (f"{_plural(len(soon), 'verified certification')} expire{'s' if len(soon) == 1 else ''} within {window_days} days."
         if soon else f"None of the {certs['verified']} verified certifications expires within {window_days} days."),
        items,
        f"The expiry dates of the {certs['verified']} verified certifications. Which ones a client requires "
        "is not recorded, so every verified certification counts.",
        "Plan each renewal with the holder's manager before the date.",
    )


def bench_shelf_life() -> dict[str, Any]:
    """3. Not in the records: who is on the bench, and since when."""
    return _risk(
        "benchShelfLife", "Bench readiness and shelf life", NOT_MEASURED, None,
        "Not measured: CyBridge does not record who is waiting for a project, or since when.", [],
        "How long people wait without a project while their skills age needs each person's "
        "availability and the day it began. Neither is stored.",
        "To measure it, record each person's availability and the day it began.",
    )


def knowledge_concentration(critical: dict[str, dict[str, int]], holders: dict[str, list[dict[str, Any]]],
                            names: dict[str, str]) -> dict[str, Any]:
    """4. Skills that matter now whose every holder is in one manager's team."""
    found = []
    for sid in critical:
        people = holders.get(sid, [])
        teams = {p.get("managerId") for p in people}
        if len(people) > FEW_HOLDERS and len(teams) == 1 and None not in teams:
            departments = sorted({p.get("department") or "" for p in people} - {""})
            found.append((sid, len(people), ", ".join(departments)))
    found.sort(key=lambda f: (-critical[f[0]]["demands"], -f[1], names.get(f[0], f[0])))
    return _risk(
        "knowledgeConcentration", "Knowledge concentration", WATCH if found else CLEAR,
        _plural(len(found), "skill") if found else None,
        (f"{_plural(len(found), 'skill')} that {'matters' if len(found) == 1 else 'matter'} now "
         f"{'is' if len(found) == 1 else 'are'} held only inside one team."
         if found else "Every skill that matters now and is held by three people or more is spread over two teams or more."),
        [f"{names.get(sid, sid)}: all {n} holders in one team" + (f" ({dept})" if dept else "")
         + f", {_needed_by(critical[sid])}" for sid, n, dept in found],
        "Knowledge-transfer records are not kept, so a skill counts as concentrated when everyone who "
        f"holds it at level {VERIFIED_LEVEL}+ reports to the same manager. Skills held by one or two people "
        "are under single-point dependency instead.",
        "Pair one holder with someone in another team, or run a learning campaign for the skill.",
    )


def demand_ahead_of_supply(supply: list[dict[str, Any]]) -> dict[str, Any]:
    """5. Skills open demands need faster than people reach them."""
    short = sorted((r for r in supply if r["ready"] < r["resourcesNeeded"]),
                   key=lambda r: (r["ready"] - r["resourcesNeeded"], -r["resourcesNeeded"], r["skillName"]))
    outside = [r for r in short if r["developing"] < r["resourcesNeeded"] - r["ready"]]
    level = ACT if outside else WATCH if short else CLEAR
    return _risk(
        "demandAheadOfSupply", "Emerging technology adoption", level,
        _plural(len(short), "skill") + " short" if short else None,
        (f"Open demands need more people than are ready in {_plural(len(short), 'skill')}"
         + (f"; in {len(outside)}, the people developing them cannot close the gap either." if outside else ".")
         if short else "For every skill open demands need, enough people are ready now."),
        [f"{r['skillName']}: {r['resourcesNeeded']} needed, {r['ready']} ready, {r['developing']} developing"
         for r in short],
        f"Skills open client demands need, against the people at level {VERIFIED_LEVEL}+ now. The catalogue "
        "does not mark a technology as emerging, so every skill demand has outrun counts.",
        "Start tracks for the people developing these skills now; source from outside where they cannot cover the gap.",
    )


def client_rejection(waiting: list[dict[str, Any]], interviews: dict[str, Any]) -> dict[str, Any]:
    """6. Client resumes ready to send for people who meet too little of the project.
    `waiting`: each case whose resume can be sent and the client has not answered,
    as {projectName, readinessNow}."""
    low = sorted((w for w in waiting if w["readinessNow"] is not None and w["readinessNow"] < READY_SHARE),
                 key=lambda w: (w["readinessNow"], w["projectName"]))
    not_passed = interviews["notPassed"]
    level = ACT if low else WATCH if not_passed else CLEAR
    items = [f"{w['projectName']}: {w['readinessNow']}% of the project's required skills met" for w in low]
    if not_passed:
        items.append(f"{not_passed} of {interviews['recorded']} recorded client interviews not passed")
    return _risk(
        "clientRejection", "Project staffing and client rejection", level,
        f"{len(low)} below {READY_SHARE}%" if low else (f"{not_passed} not passed" if not_passed else None),
        (f"{_plural(len(low), 'client resume')} ready to send for someone who meets less than {READY_SHARE}% of the project."
         if low else
         f"Of {_plural(len(waiting), 'client resume')} ready to send, none is for someone below {READY_SHARE}% of the project."
         if waiting else "No client resume is waiting for the client's answer."),
        items,
        f"Cases whose client resume can be sent and the client has not answered, with the share of the "
        f"project's required skills the person meets today. Below {READY_SHARE}%, matching says a person "
        "needs upskilling before the interview.",
        "Close the open skills before the interview, or agree a later date with the client.",
    )


def capability_attrition(people: list[dict[str, Any]], scarce: set[str]) -> dict[str, Any]:
    """7. Measured by its closest stored signal: high skill, low will."""
    retain = [p for p in people if p["skill"] >= MATRIX_LINE and p["will"] < MATRIX_LINE]
    scarce_holders = [p for p in retain
                      if any(s["skillId"] in scarce and s["currentLevel"] >= VERIFIED_LEVEL for s in p["levels"])]
    level = ACT if scarce_holders else WATCH if retain else CLEAR
    return _risk(
        "capabilityAttrition", "Critical capability attrition", level,
        _plural(len(retain), "person", "people") if retain else None,
        (f"{_plural(len(retain), 'person', 'people')} with high skill and low will"
         + (f"; {len(scarce_holders)} of them hold a skill only one or two people hold." if scarce_holders else ".")
         if retain else "Nobody has high skill with low will."),
        [line for n, line in (
            (len(retain), f"{_plural(len(retain), 'person', 'people')} in Retain & Coach "
                          f"(skill {MATRIX_LINE}+, will under {MATRIX_LINE})"),
            (len(scarce_holders), f"{len(scarce_holders)} of them hold a single-point skill"),
        ) if n],
        "CyBridge holds no resignation or turnover records. Its closest signal is high skill with low "
        f"will: skill {MATRIX_LINE} or more and will under {MATRIX_LINE}, the Retain & Coach quadrant.",
        "Ask their managers for a coaching conversation, starting with those who hold a scarce skill.",
    )


def succession(people: list[dict[str, Any]], roles: list[dict[str, Any]]) -> dict[str, Any]:
    """8. Leadership roles with nobody ready to step into them."""
    lead_roles = [r for r in roles if LEADERSHIP_ROLE.search(r["title"]) and r["requiredSkills"]]
    if not lead_roles:
        return _risk("succession", "Succession and leadership continuity", NOT_MEASURED, None,
                     "No target role names an architect, manager, lead, head, principal or director.", [],
                     "Target roles whose title names a leading position.",
                     "Add the leading roles to the catalogue of target roles.")
    rows = []
    for role in lead_roles:
        toward = [p for p in people if p.get("targetRoleId") == role["id"]]
        ready = [p for p in toward if all(
            next((s["currentLevel"] for s in p["levels"] if s["skillId"] == r["skillId"]), 0) >= r["minLevel"]
            for r in role["requiredSkills"])]
        rows.append((role["title"], len(toward), len(ready)))
    rows.sort(key=lambda r: (r[2], r[1], r[0]))
    none = [r for r in rows if r[2] == 0]
    one = [r for r in rows if r[2] == 1]
    level = ACT if none else WATCH if one else CLEAR
    return _risk(
        "succession", "Succession and leadership continuity", level,
        f"{len(none)} of {len(rows)} roles" if none else None,
        (f"{len(none)} of {_plural(len(rows), 'leading role')} {'has' if len(none) == 1 else 'have'} nobody ready to step in."
         if none else f"Each of the {_plural(len(rows), 'leading role')} has someone ready to step in."),
        [f"{title}: " + (f"{ready} ready of {toward} working toward it" if toward else "nobody working toward it")
         for title, toward, ready in rows if ready <= 1],
        "Target roles whose title names an architect, manager, lead, head, principal or director. A ready "
        "successor works toward the role and meets every skill it requires, at the role's level.",
        "Give the people working toward these roles a track on the skills they still miss.",
    )


def workforce_risks(*, people: list[dict[str, Any]], skills: list[dict[str, Any]], roles: list[dict[str, Any]],
                    supply: list[dict[str, Any]], certs: dict[str, Any], window_days: int,
                    waiting: list[dict[str, Any]], interviews: dict[str, Any]) -> list[dict[str, Any]]:
    """All eight, in the specification's order. `people` as analytics reads them (with
    levels, department, managerId, targetRoleId, skill and will); `supply` every skill row of open
    demand against supply; `certs` certifications.health(); `waiting` the client
    resumes waiting for an answer; `interviews` interviews.summary()."""
    names = {s["id"]: s["name"] for s in skills}
    holders = _holders(people)
    critical = _critical(people, roles, supply)
    first, scarce = single_point(critical, holders, names)
    return [
        first,
        certification_expiry(certs, window_days),
        bench_shelf_life(),
        knowledge_concentration(critical, holders, names),
        demand_ahead_of_supply(supply),
        client_rejection(waiting, interviews),
        capability_attrition(people, scarce),
        succession(people, roles),
    ]
