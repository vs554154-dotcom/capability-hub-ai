"""Tools the chat copilots may call before they answer (LangChain tools, through
`ai.converse`).

Each set is made for one conversation and reads only what the person asking may see:
the person the chat is about, a manager's own team, or - for those who may see the
organisation's figures - counts across everyone, never names. The model chooses whether
to call one; what a tool returns joins the records the answer is checked against.
"""
from __future__ import annotations

from typing import Any

from langchain_core.tools import StructuredTool

from ..database import transaction
from ..repositories import catalog, demands, evidence, user_skills, users
from . import certifications
from .journey import gap_line, journey, journey_lines
from .matching import VERIFIED_LEVEL, courses_for, find_skill, mentioned_skills

COURSE_LIMIT = 8


def _course_line(course: dict[str, Any], names: dict[str, str]) -> str:
    return (f"- {course['title']} ({course['provider']}, {course['duration']}; "
            f"skill: {names.get(course['skillId'], 'general')})")


def _skill(name: str, skills: list[dict[str, Any]]) -> dict[str, Any] | None:
    found = find_skill(name, skills)
    if found:
        return found
    named = mentioned_skills(name, skills)
    return named[0] if named else None


def search_courses(topic: str) -> str:
    """Catalogue courses on a topic: those for the skill it names, else those whose title
    or description mentions it."""
    topic = (topic or "").strip()[:120]
    if not topic:
        return "Say what topic to search for."
    with transaction():
        courses, skills = catalog.get_courses(), catalog.get_skills()
    names = {s["id"]: s["name"] for s in skills}
    skill = _skill(topic, skills)
    found = courses_for(skill["id"], skill["name"], courses, skills) if skill else []
    if not found:
        words = [w for w in topic.lower().split() if len(w) > 2]
        found = [c for c in courses
                 if words and all(w in f"{c['title']} {c.get('description') or ''}".lower() for w in words)]
    if not found:
        return f"No course in the catalogue on \"{topic}\"."
    return f"Catalogue courses on \"{topic}\":\n" + "\n".join(_course_line(c, names) for c in found[:COURSE_LIMIT])


def for_person(user_id: str) -> list[Any]:
    """For a chat about one person (the SkillGap agent, the Concierge): the course
    catalogue, and that person's record of any one skill."""

    def skill_record(skill: str) -> str:
        """This person's current and target level in one skill, whether it is a gap,
        their certifications for it, and the catalogue courses that teach it."""
        with transaction():
            skills, courses = catalog.get_skills(), catalog.get_courses()
            found = _skill(skill or "", skills)
            if not found:
                return f"\"{skill}\" is not a skill in the catalogue."
            held = next((s for s in user_skills.get_user_skills(user_id) if s["skillId"] == found["id"]), None)
            certs = [c for c in certifications.for_user(user_id) if c.get("skillId") == found["id"]]
        names = {s["id"]: s["name"] for s in skills}
        lines = [f"{found['name']}: " + (
            f"level {held['currentLevel']} of 5, target {held['targetLevel']}"
            + (" (below target)" if held["currentLevel"] < held["targetLevel"] else "")
            if held else "no record yet (level 0)")]
        lines += [f"Certification: {c['name']} ({c['status']}, {c['validity'].replace('_', ' ')})" for c in certs]
        taught = courses_for(found["id"], found["name"], courses, skills)
        lines.append("Courses:\n" + "\n".join(_course_line(c, names) for c in taught[:4]) if taught
                     else "No course in the catalogue for it yet.")
        return "\n".join(lines)

    return [
        StructuredTool.from_function(search_courses, name="search_courses",
                                     description="Find courses in the company's course catalogue on a topic or skill."),
        StructuredTool.from_function(skill_record, name="skill_record",
                                     description="This person's level, target, certifications and courses for one named skill."),
    ]


def for_team(people: list[dict[str, Any]]) -> list[Any]:
    """For a manager's coaching chat: any one of their people in full, and who on the
    team holds a skill. Only the people given (the manager's team)."""
    team = {p["id"]: p for p in people}

    def _member(name: str) -> dict[str, Any] | None:
        wanted = (name or "").strip().lower()
        exact = [p for p in team.values() if p["name"].lower() == wanted]
        return (exact or [p for p in team.values()
                          if wanted and (wanted in p["name"].lower() or p["name"].lower().split()[0] == wanted)] or [None])[0]

    def team_member(name: str) -> str:
        """One person on the team in full: project, readiness, skills, gaps, evidence and
        certifications."""
        person = _member(name)
        if not person:
            return f"Nobody called \"{name}\" is on this team."
        with transaction():
            j = journey(person)
            skills = {s["id"]: s["name"] for s in catalog.get_skills()}
            levels = user_skills.get_user_skills(person["id"])
            proof = evidence.get_for_user(person["id"])
            certs = certifications.for_user(person["id"])
        return "\n".join([
            f"{person['name']} ({person['title']})",
            *journey_lines(j),
            "Skill levels: " + ("; ".join(f"{skills.get(s['skillId'], s['skillId'])} {s['currentLevel']}/{s['targetLevel']}"
                                         for s in levels) or "none recorded"),
            "Gaps, most urgent first: " + ("; ".join(gap_line(g) for g in j["gaps"]) or "none"),
            "Evidence: " + ("; ".join(f"{e['title']} ({e['status']})" for e in proof) or "none"),
            "Certifications: " + ("; ".join(f"{c['name']} ({c['status']}, {c['validity'].replace('_', ' ')})"
                                            for c in certs) or "none"),
        ])

    def who_has_skill(skill: str) -> str:
        """Each person on the team's level and target in one skill, highest first."""
        with transaction():
            skills = catalog.get_skills()
            found = _skill(skill or "", skills)
            if not found:
                return f"\"{skill}\" is not a skill in the catalogue."
            held = {p: next((s for s in user_skills.get_user_skills(p) if s["skillId"] == found["id"]), None)
                    for p in team}
        rows = sorted(team.values(), key=lambda p: -((held[p["id"]] or {}).get("currentLevel") or 0))
        return f"{found['name']} on the team:\n" + "\n".join(
            f"- {p['name']}: " + (f"level {held[p['id']]['currentLevel']} of 5, target {held[p['id']]['targetLevel']}"
                                  if held[p["id"]] else "no record")
            for p in rows)

    return [
        StructuredTool.from_function(team_member, name="team_member",
                                     description="Everything on record about one person on this manager's team, by name."),
        StructuredTool.from_function(who_has_skill, name="who_has_skill",
                                     description="Each team member's level and target in one named skill."),
        StructuredTool.from_function(search_courses, name="search_courses",
                                     description="Find courses in the company's course catalogue on a topic or skill."),
    ]


def for_organisation() -> list[Any]:
    """For the analytics chat of someone who may see the organisation's figures: counts
    for any one skill across all employees. Counts only, never names."""

    def skill_supply(skill: str) -> str:
        """Across all employees: how many hold a skill at the level matching treats as
        verified, how many are working toward it, how many are below their target, and
        how many people open client demands ask for with it."""
        with transaction():
            skills = catalog.get_skills()
            found = _skill(skill or "", skills)
            if not found:
                return f"\"{skill}\" is not a skill in the catalogue."
            employees = [u for u in users.get_users() if u["role"] == "employee"]
            held = [next((s for s in user_skills.get_user_skills(e["id"]) if s["skillId"] == found["id"]), None)
                    for e in employees]
            open_demands = [d for d in demands.get_project_demands() if d["status"] == "OPEN"]
        ready = sum(1 for h in held if h and h["currentLevel"] >= VERIFIED_LEVEL)
        targeting = [h for h in held if h and h["targetLevel"] > 0]
        below = sum(1 for h in targeting if h["currentLevel"] < h["targetLevel"])
        asking = [d for d in open_demands if any(find_skill(n, skills) == found for n in d["requiredSkills"])]
        return (f"{found['name']} across {len(employees)} employees: {ready} at level {VERIFIED_LEVEL} or more; "
                f"{len(targeting)} have a target for it, {below} of them below it. "
                f"Open client demands requiring it: {len(asking)}, for {sum(d['resourcesRequired'] for d in asking)} people.")

    return [
        StructuredTool.from_function(skill_supply, name="skill_supply",
                                     description="Organisation-wide counts for one named skill: ready, targeting, below target, demanded."),
        StructuredTool.from_function(search_courses, name="search_courses",
                                     description="Find courses in the company's course catalogue on a topic or skill."),
    ]
