"""Walk the demo script, click by click, in a real browser, before you give it.

    backend/.venv/Scripts/python backend/scripts/walk_demo.py

It starts the app on a new database in a temporary folder, filled from the seed the way
Reset demo fills it, with the Demo panel on and no AI key, so every AI step answers from
stored records. It signs in as the leader with a sign-in code made for that copy, does
what each of the eight parts of docs/DEMO_SCRIPT.md says, and checks that the screen shows
what the presenter will point at. It ends by pressing Reset demo. Your own database is
never opened.

The people, projects and the client's e-mail are read from the script
(frontend/src/components/demoScript.ts) and the demo's cast, so a script that no longer
fits the app fails here first.

Needs Playwright in the same Python (pip install playwright), Chrome or Edge, and a built
frontend (npm run build in frontend/). Options:
  --real-ai   use the Gemini key in .env: real answers, about fifteen model requests
  --headed    show the browser while it walks
  --keep      keep the temporary folder: the database, the server's log and screenshots
Exits 0 when every check passes.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parents[2]
SCRIPT = (REPO / "frontend/src/components/demoScript.ts").read_text(encoding="utf-8")
CAST = json.loads((REPO / "backend/seed/demo_journeys.json").read_text(encoding="utf-8"))["cast"]
BANK = json.loads((REPO / "backend/seed/question_bank.json").read_text(encoding="utf-8"))
JD_FOLDER = REPO / "sample-data/job-descriptions"
STAGES = ["Handed off", "Assessed", "Track assigned", "Trained", "Cleared", "Resume ready", "On the project"]


def said(pattern: str) -> tuple[str, ...]:
    """What the script names, read from its own words."""
    found = re.search(pattern, SCRIPT)
    if not found:
        sys.exit(f"The demo script no longer says {pattern!r}; update this walk to the script.")
    return found.groups()


CLAIMS_SEARCH, CLAIMS_PROJECT = said(r"In the search box type (\w+) and pick ([^.]+)\.")
RESUME_PROJECT, CLEARED_NAME = said(r"search for ([^,]+?) and find ([^.]+?) in the ranking")
(CLIENT_EMAIL,) = said(r"paste this reply from the client: “([^”]+)”")
(FLAGGED_NAME,) = said(r"Search for ([A-Z][a-z]+ [A-Z][a-z]+) and press Open: the run list")
PARTS = len(re.findall(r"^\s+as: ", SCRIPT.split("export const DEMO_SCRIPT", 1)[1], re.M))


# --------------------------------------------------------------------------- #
# The app, on a copy of its own
# --------------------------------------------------------------------------- #

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_env(folder: Path, real_ai: bool) -> dict[str, str]:
    env = {
        **os.environ,
        "DATABASE_PATH": str(folder / "walk.db"),
        "PRIVATE_DIR": str(folder / "private"),
        "DEMO_TOOLS": "true",
        "DEMO_MODE": "false",
        "SESSION_SECRET": secrets.token_hex(24),
        "SECOND_OPINION": "off",
        "LANGFUSE_PUBLIC_KEY": "",            # nothing of a walk is traced
        "LANGFUSE_SECRET_KEY": "",
        "PYTHONIOENCODING": "utf-8",
    }
    if not real_ai:
        env["GEMINI_API_KEY"] = ""            # set and empty, so .env does not fill it in
    return env


def start_server(folder: Path, port: int, env: dict[str, str]) -> subprocess.Popen:
    log = open(folder / "server.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    started = time.time()
    while time.time() - started < 300:
        if proc.poll() is not None:
            sys.exit(f"The app stopped while starting; see {folder / 'server.log'}.")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2):
                return proc
        except OSError:
            time.sleep(1)
    proc.kill()
    sys.exit("The app did not start within five minutes.")


def sign_in_code(env: dict[str, str], user_id: str) -> str:
    """A one-time code for the copy's database, made as an administrator would. Never printed."""
    made = subprocess.run([sys.executable, str(REPO / "backend/scripts/sign_in_code.py"), user_id],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    code = re.search(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", made.stdout)
    if not code:
        sys.exit("No sign-in code could be made for the leader on the copy.")
    return code.group(0)


# --------------------------------------------------------------------------- #
# The walk
# --------------------------------------------------------------------------- #

class Walk:
    def __init__(self, page, base: str, db_path: Path, shots: Path):
        self.page, self.base, self.db_path, self.shots = page, base, db_path, shots
        self.results: list[tuple[str, bool, str]] = []
        self.part = ""

    # What it found ------------------------------------------------------- #
    def check(self, name: str, ok: Any, detail: Any = "") -> bool:
        ok = bool(ok)
        line = f"{self.part} {name}"
        self.results.append((line, ok, str(detail)))
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  | {str(detail)[:160]}" if detail != "" else ""))
        return ok

    def db(self, sql: str, *args) -> list[dict[str, Any]]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def until(self, test: Callable[[], Any], seconds: float = 15) -> Any:
        """Wait for something the app does in the background, such as a step the orchestrator takes."""
        end = time.time() + seconds
        while True:
            value = test()
            if value or time.time() > end:
                return value
            time.sleep(0.5)

    def snap(self, name: str) -> None:
        self.page.screenshot(path=str(self.shots / f"{name}.png"))

    # Moving about ------------------------------------------------------- #
    def switch(self, user_id: str) -> None:
        page = self.page
        self.close_window()
        page.locator("#header-demo-btn").click()
        page.get_by_role("tab", name="People").click()          # the panel opens on the tab used last
        page.locator("#demo-people").wait_for()
        with page.expect_navigation(timeout=60000):
            page.locator(f"#demo-switch-{user_id}").click()
        page.locator("#header-demo-btn").wait_for(timeout=30000)
        page.wait_for_load_state("networkidle")

    def open_tab(self, name: str) -> None:
        self.page.locator("nav:visible").get_by_role("button", name=name).first.click()
        self.page.wait_for_load_state("networkidle")

    def section(self, title: str):
        """A section of the page, by its own title (not by text anywhere in it)."""
        return self.page.locator("section.section-card").filter(
            has=self.page.locator("h3.section-title", has_text=re.compile(f"^{re.escape(title)}$"))).first

    def tiles(self, title: str) -> dict[str, str]:
        card = self.section(title)
        tiles = card.locator(".stat-tile:has(> .stat-label):has(> .stat-value)")
        tiles.first.wait_for(timeout=20000)
        # text_content, not inner_text: the labels are shown in capitals by CSS alone.
        return {(t.locator("> .stat-label").text_content() or "").strip(): (t.locator("> .stat-value").text_content() or "").strip()
                for t in tiles.all()}

    def close_window(self) -> None:
        """Close an open case window, as the presenter would, before using the header."""
        if self.page.locator(".modal-backdrop").count():
            self.page.keyboard.press("Escape")
            self.page.locator(".modal-backdrop").wait_for(state="detached", timeout=5000)

    def pipeline(self) -> list[int]:
        found = self.tiles("Deployment pipeline")
        return [int(found.get(s, "-1")) for s in STAGES]


def run(walk: Walk, people: dict[str, dict[str, Any]], today: str) -> None:
    page = walk.page
    leader, manager = people["Leadership"], people["Manager"]
    newcomer, learner, trained, _ = people["employees"]
    before: list[int] = []
    demand_count = len(walk.db("SELECT 1 FROM project_demands"))

    def part(number: int, title: str, work: Callable[[], None]) -> None:
        walk.part = f"{number}."
        print(f"\n{number}. {title}")
        try:
            work()
        except Exception as err:                        # a part that breaks is a failure, not the end
            walk.check("finished without an error", False, f"{type(err).__name__}: {str(err).splitlines()[0]}")
            walk.snap(f"{number}-error")
            page.goto(walk.base)
            page.locator("#header-demo-btn").wait_for(timeout=30000)

    # ------------------------------------------------------------------ #
    def leader_first() -> None:
        nonlocal before
        before = walk.pipeline()
        walk.check("Deployment pipeline: every stage has people", min(before) >= 1, dict(zip(STAGES, before)))
        index = walk.section("Enterprise Readiness Index").text_content() or ""
        walk.check("Enterprise Readiness Index: a percentage, and how much of it is measured",
                   re.search(r"\d+% of weight measured", index) and len(re.findall(r"\d+%", index)) >= 2,
                   re.findall(r"\d+%[^0-9%]{0,24}", index)[:3])
        certs = walk.tiles("Certifications")
        walk.check("Certifications: health and expiring within 90 days are shown",
                   re.fullmatch(r"\d+%", certs.get("Certification health", "")) and certs.get("Expiring in 90 days", "").isdigit(), certs)
        supply = walk.section("Capability supply against open demand")
        supply.scroll_into_view_if_needed()
        walk.check("Capability supply against open demand has rows", supply.locator("tr, li").count() >= 3)
        walk.snap("1-readiness")

        page.locator("#header-demo-btn").click()
        page.locator("#demo-people li").first.wait_for()
        walk.check("Demo panel: the cast, with the leader marked as you",
                   page.locator("#demo-people li").count() == len(CAST) and page.get_by_text("You are here").count() == 1)
        page.get_by_role("tab", name="Script").click()
        page.locator("#demo-script > li").first.wait_for()
        walk.check(f"Demo panel: the script's {PARTS} parts", page.locator("#demo-script > li").count() == PARTS)
        page.keyboard.press("Escape")
        walk.check("Demo panel closes with Escape", walk.until(lambda: page.get_by_role("dialog").count() == 0, 3))

    # ------------------------------------------------------------------ #
    def match() -> None:
        walk.switch(manager["userId"])
        walk.check(f"Switched to {manager['name']}", manager["name"] in page.inner_text("header"))
        walk.open_tab("Demand to deploy")
        page.fill("#demand-search", CLAIMS_SEARCH)
        page.get_by_text(CLAIMS_PROJECT).first.click()
        page.locator("#fitment-bands button").first.wait_for(timeout=20000)
        bands = {}
        for b in page.locator("#fitment-bands button").all():
            count, name = re.match(r"\s*(\d+)\s*(\w+)", b.text_content() or "").groups()
            bands[name] = int(count)
        walk.check("Bands: Strong, Partial and Low each have people",
                   all(bands.get(k, 0) >= 1 for k in ("Strong", "Partial", "Low")), bands)
        page.locator("#fitment-bands button", has_text="Partial").click()
        walk.check("Partial: a Fit Rationale is shown", page.get_by_text("Fit Rationale").first.is_visible())
        walk.snap("2-ranking")

        page.fill("#demand-search", "")
        jd = JD_FOLDER / "site-reliability-engineer.txt"
        jd = jd if jd.exists() else sorted(JD_FOLDER.glob("*.txt"))[0]
        page.set_input_files("#demand-jd-file", str(jd))
        page.get_by_role("button", name="AI Competency Extraction").click()
        page.locator("#demand-skills").wait_for(timeout=60000)
        walk.until(lambda: page.locator("#demand-skills").input_value().strip(), 60)
        walk.check("The job description's skills are read into the form", page.locator("#demand-skills").input_value().strip(),
                   page.locator("#demand-skills").input_value()[:120])
        for box, value in ((page.get_by_placeholder("e.g. Wealth Mgmt Advisory AI"), "Walk-through JD"),
                           (page.get_by_placeholder("e.g. Apex Global Financials"), "Audience Client"),
                           (page.locator("#demand-unit"), "Cloud"), (page.locator("#demand-people"), "2")):
            if not box.input_value().strip():
                box.fill(value)
        page.get_by_role("button", name="Publish Requisition").click()
        page.get_by_text("Published").first.wait_for(timeout=30000)
        walk.check("Published: a new requisition", len(walk.db("SELECT 1 FROM project_demands")) == demand_count + 1)
        demand = walk.db("SELECT id, projectName FROM project_demands ORDER BY rowid DESC LIMIT 1")[0]

        page.locator("[id^=pick-]").nth(1).wait_for(timeout=30000)
        for i in (0, 1):
            page.locator("[id^=pick-]").nth(i).check()
        page.locator("#bulk-handoff-btn").click()
        page.locator("#bulk-handoff-result").wait_for(timeout=60000)
        result = page.locator("#bulk-handoff-result").inner_text()
        walk.check("Hand off 2: one result names who was handed off", "Handed off 2 of 2" in result, result.replace("\n", " "))
        walk.check("...and what they miss between them", "missing" in result.lower())
        told = walk.until(lambda: len(walk.db(
            "SELECT 1 FROM agent_runs WHERE demandId = ? AND agent = 'next_step' AND status = 'succeeded'", demand["id"])) >= 2)
        walk.check("The orchestrator told both people", told)
        walk.snap("2-handoff")

    # ------------------------------------------------------------------ #
    def assessment() -> None:
        walk.switch(newcomer["userId"])
        project = walk.db("SELECT d.projectName FROM skill_baselines b JOIN project_demands d ON d.id = b.demandId "
                          "WHERE b.userId = ? ORDER BY b.rowid DESC LIMIT 1", newcomer["userId"])[0]["projectName"]
        page.get_by_text("Still missing for this project").wait_for(timeout=20000)
        walk.check(f"{newcomer['name']} sees {project} and what is missing", page.get_by_text(project).first.is_visible())
        page.locator("#open-skillgap").click()
        page.locator("#assess-for-project").wait_for(timeout=20000)

        sent: list[str] = []
        listen = lambda r: sent.append(r.text()) if ("/api/agent/generate-jd-assessment" in r.url or "/api/jobs/" in r.url) and r.ok else None
        page.on("response", listen)
        page.get_by_role("button", name=re.compile("Generate Project Hiring Assessment")).click()
        saw_progress = walk.until(lambda: page.locator("#assessment-progress").count() > 0
                                  or page.get_by_text("Part 1 — Core Concept").count() > 0, 30)
        page.get_by_text("Part 1 — Core Concept").wait_for(timeout=180000)
        page.remove_listener("response", listen)
        walk.check("The questions are written", saw_progress)
        walk.check("No answer key reached the browser", sent and not any("correctIndex" in s for s in sent),
                   f"{len(sent)} responses read")

        stored = walk.db("SELECT content FROM skillgap_assessments WHERE userId = ? ORDER BY rowid DESC LIMIT 1", newcomer["userId"])
        mcqs = json.loads(stored[0]["content"])["mcqs"]
        cards = page.locator("div.space-y-5 > div")
        for i, wrong in ((0, True), (1, False)):            # one wrong, one right, as an audience would
            pick = (mcqs[i]["correctIndex"] + 1) % len(mcqs[i]["options"]) if wrong else mcqs[i]["correctIndex"]
            cards.nth(i).locator("button").nth(pick).click()
            cards.nth(i).get_by_role("button", name="Check Answer").click()
            cards.nth(i).get_by_text("Explanation:").wait_for(timeout=15000)
        marks = [cards.nth(i).get_by_text("Correct", exact=True).count() for i in (0, 1)]
        walk.check("Check Answer marks the wrong one wrong and the right one right", marks == [0, 1], marks)
        walk.snap("3-questions")

        page.get_by_role("button", name=re.compile(r"^Part 2: Video \(")).click()
        videos = json.loads(stored[0]["content"]).get("videoQuestions", [])
        box = page.get_by_placeholder(re.compile("Start Recording & Speak Answer"))
        for i, _ in enumerate(videos):
            box.fill("I would start from the logs and the metrics, find what changed, roll it back safely, "
                     "and then write down the cause so the team can prevent it next time.")
            if i < len(videos) - 1:
                page.get_by_role("button", name="Next Question").click()
        page.locator("#grade-all-btn").click()
        page.locator("#grade-all-summary").wait_for(timeout=180000)
        summary = page.locator("#grade-all-summary").inner_text()
        walk.check(f"Grade all {len(videos)} at once: one combined result", f"Graded {len(videos)} answers at once" in summary,
                   summary.replace("\n", " ")[:150])

        page.get_by_role("button", name=re.compile(r"^Part 4: Will Survey$")).click()
        for label in ("Very High Interest", "Proactively learn independently on a regular basis",
                      "Moderately Adaptable", "3–5 Hours / Week", "Yes, if scheduled"):
            page.get_by_role("button", name=label).click()
        page.locator("#finish-assessment").click()
        page.locator("#assessment-overall").wait_for(timeout=60000)
        overall = page.locator("#assessment-overall").inner_text()
        walk.check("Finish and save: the score and the gaps", "%" in overall, overall.replace("\n", " ")[:120])
        kept = walk.db("SELECT result FROM skillgap_assessments WHERE userId = ? ORDER BY rowid DESC LIMIT 1", newcomer["userId"])
        walk.check("The result is kept on the server", kept and kept[0]["result"])
        walk.snap("3-result")

    # ------------------------------------------------------------------ #
    def learning() -> None:
        walk.switch(learner["userId"])
        quiz = page.get_by_role("button", name="Take Knowledge Check Quiz")
        quiz.first.wait_for(timeout=20000)
        walk.check(f"{learner['name']}: one knowledge check left", quiz.count() == 1)
        quiz.first.click()
        dialog = page.get_by_role("dialog", name="Knowledge check")
        dialog.locator("fieldset").first.wait_for(timeout=20000)
        right = {q: options[0] for items in BANK.values() for q, options, _ in items}
        for fs in dialog.locator("fieldset").all():
            asked = fs.locator("legend").inner_text()
            answer = next(a for q, a in right.items() if q in asked)
            next(l for l in fs.locator("label").all() if l.inner_text().strip() == answer).click()
        dialog.locator("#submit-knowledge-check").click()
        walk.check("Submit answers: passed, the step is complete",
                   dialog.get_by_text("passed. The step is complete").wait_for(timeout=15000) is None)
        walk.snap("4-quiz")
        dialog.get_by_role("button", name="Close").last.click()
        waiting = walk.db("SELECT title FROM evidences WHERE userId = ? AND status = 'pending' ORDER BY submittedAt DESC LIMIT 1",
                          learner["userId"])
        walk.check("Proof is waiting for the manager", waiting and page.get_by_text(waiting[0]["title"]).first.is_visible(),
                   waiting[0]["title"] if waiting else "none")

    # ------------------------------------------------------------------ #
    def decide() -> None:
        walk.switch(manager["userId"])
        card = page.locator("[id^=evidence-card-]").first
        card.wait_for(timeout=20000)
        evidence = card.get_attribute("id").removeprefix("evidence-card-")
        whose = walk.db("SELECT u.name FROM evidences e JOIN users u ON u.id = e.userId WHERE e.id = ?", evidence)[0]["name"]
        page.locator(f"#comments-input-{evidence}").fill("Checked the work itself. Good.")
        page.locator(f"#approve-btn-{evidence}").click()
        page.locator(f"#evidence-card-{evidence}").wait_for(state="detached", timeout=20000)
        walk.check(f"Approve Evidence: the first proof in the queue ({whose})",
                   walk.db("SELECT status FROM evidences WHERE id = ?", evidence)[0]["status"] == "approved")

        note = page.locator("[id^=cert-note-]").first
        note.wait_for(timeout=20000)
        cert = note.get_attribute("id").removeprefix("cert-note-")
        note.fill("Checked the credential ID on the issuer's site.")
        page.locator(f"#verify-{cert}").click()
        walk.check("Certifications to verify: Verify", walk.until(
            lambda: walk.db("SELECT status FROM certifications WHERE id = ?", cert)[0]["status"] == "verified"))

        row = page.locator("tr", has_text=trained["name"]).first
        row.scroll_into_view_if_needed()
        row.get_by_role("button", name="Post-Training GROW Assessment").click()
        page.get_by_text("Manager GROW Coach Post-Training Assessment").wait_for(timeout=120000)
        walk.snap("5-check")
        page.get_by_role("button", name="Clear for Deployment").click()
        page.get_by_text("Cleared for Deployment").first.wait_for(timeout=30000)
        signed = walk.db("SELECT status, signedOffBy FROM post_assessments WHERE employeeId = ? ORDER BY rowid DESC LIMIT 1",
                         trained["userId"])
        walk.check(f"{trained['name']} is cleared, signed off by {manager['name']}",
                   signed == [{"status": "cleared", "signedOffBy": manager["userId"]}], signed)
        page.get_by_role("button", name="Close Brief").click()

    # ------------------------------------------------------------------ #
    def resume() -> None:
        walk.open_tab("Demand to deploy")
        page.fill("#demand-search", RESUME_PROJECT)
        page.get_by_text(RESUME_PROJECT).first.click()
        card = page.locator("div.p-4.rounded-xl", has_text=f"ID: {trained['userId']}").first
        card.wait_for(timeout=30000)
        walk.check(f"{CLEARED_NAME} is in the ranking", CLEARED_NAME in card.inner_text())
        card.get_by_role("button", name="Client Resume Readiness").click()
        make = page.get_by_role("button", name="Generate Client Resume")
        walk.check("All three checks are green", walk.until(lambda: make.is_enabled(), 20))
        walk.snap("6-checks")
        make.click()
        page.locator(".markdown-body h2").first.wait_for(timeout=180000)
        walk.check("The resume is written", CLEARED_NAME in page.locator(".markdown-body").last.inner_text())
        note = page.locator("#resume-verification")
        walk.check("The verifier's note is above it", note.count() and note.first.is_visible(),
                   note.first.inner_text().replace("\n", " ")[:120] if note.count() else "none")
        walk.snap("6-resume")

    # ------------------------------------------------------------------ #
    def client() -> None:
        page.get_by_role("button", name="Close Window").first.click()
        walk.open_tab("Workflow")
        page.fill("#workflow-search", CLEARED_NAME)
        page.locator(f"[id^=case-{trained['userId']}-]").first.click()
        page.locator("#interview-email").wait_for(timeout=20000)
        page.fill("#interview-email", CLIENT_EMAIL)
        page.locator("#interview-read").click()
        page.locator("#interview-reading").wait_for(timeout=180000)
        walk.check("Fill in from the e-mail: the result is Passed", page.locator("#interview-passed").is_checked())
        weak = page.locator("#interview-weak").input_value()
        walk.check("...and the weak skill is Docker", "Docker" in weak, weak)
        note = page.locator("#interview-verification")
        walk.check("...each checked against the e-mail", note.count() and note.first.is_visible(),
                   note.first.inner_text().replace("\n", " ")[:120] if note.count() else "none")
        walk.snap("7-reading")
        page.fill("#interview-held-on", today)
        page.locator("#interview-send").click()
        page.locator("#case-interview").wait_for(timeout=30000)
        kept = walk.db("SELECT outcome, heldOn, weakSkills, recordedBy, recordedAt FROM client_interviews WHERE userId = ?",
                       trained["userId"])
        walk.check("Record the interview: kept as the manager recorded it",
                   kept and kept[-1]["outcome"] == "passed" and kept[-1]["heldOn"] == today
                   and "Docker" in kept[-1]["weakSkills"] and kept[-1]["recordedBy"] == manager["userId"],
                   {k: v for k, v in (kept[-1] if kept else {}).items() if k != "recordedAt"})
        message = walk.until(lambda: walk.db(
            "SELECT title FROM reminders WHERE userId = ? AND title LIKE 'The client''s feedback%'", trained["userId"]), 30)
        walk.check(f"The orchestrator told {CLEARED_NAME} what the client found weak", message, message)
        draft = walk.until(lambda: walk.db(
            "SELECT 1 FROM agent_runs WHERE userId = ? AND agent = 'track_builder' AND status = 'succeeded' AND startedAt >= ?",
            trained["userId"], kept[-1]["recordedAt"] if kept else today), 30)
        walk.check("...and drafted a track on it", draft)

        page.locator("#decision-started").check()
        walk.check("The day they started is today by default", page.locator("#decision-started-on").input_value() == today)
        page.locator("#decision-send").click()
        times = page.locator("#case-times")
        walk.until(lambda: len(re.findall(r"\d+ days?", times.inner_text())) >= 2, 20)
        walk.check("Record the decision: time to readiness and deployment appear",
                   len(re.findall(r"\d+ days?", times.inner_text())) >= 2, times.inner_text().replace("\n", " ")[:150])
        decided = walk.db("SELECT outcome, startedOn FROM client_decisions WHERE userId = ?", trained["userId"])
        walk.check("Kept: started on the project today", decided == [{"outcome": "started", "startedOn": today}], decided)
        steps = page.locator("#case-steps")
        walk.check("Steps the orchestrator took by itself: the track on what the client found weak",
                   steps.count() and "what the client found weak" in steps.inner_text(),
                   steps.inner_text().replace("\n", " ")[-160:] if steps.count() else "no steps list")
        walk.snap("7-decision")

    # ------------------------------------------------------------------ #
    def leader_again() -> None:
        walk.switch(leader["userId"])
        after = walk.pipeline()
        moved = [a - b for a, b in zip(after, before)]
        # Two handed off (part 2), one assessed (part 3), and the cleared person one stage on each.
        walk.check("Pipeline: Cleared, Resume ready and On the project each one higher",
                   moved == [2, 1, 0, 0, 1, 1, 1], dict(zip(STAGES, moved)))
        times = walk.tiles("Time to readiness and deployment")
        walk.check("Time to readiness and to deployment are measured",
                   all(re.fullmatch(r"\d+ days", times.get(k, "")) for k in ("Time to readiness", "Time to deployment")), times)
        walk.check("Client interview pass rate is shown", re.fullmatch(r"\d+%", times.get("Client interview pass rate", "")), times)
        walk.snap("8-readiness")

        walk.open_tab("Workflow")
        page.fill("#workflow-search", CLEARED_NAME)
        page.locator(f"[id^=case-{trained['userId']}-]").first.click()
        page.locator("#case-runs").wait_for(timeout=20000)
        runs = page.locator("#case-runs").inner_text()
        walk.check("The case: every step and every agent run, with who started it",
                   page.locator("#case-timeline li").count() >= 6 and manager["name"] in runs,
                   f"{page.locator('#case-timeline li').count()} steps")
        walk.close_window()
        page.fill("#workflow-search", "")
        stage = page.locator("#workflow-stages button", has_text="Awaiting sign-off")
        stage.click()
        shown = [t.strip() for t in page.locator("#workflow-cases tbody tr td:nth-child(3)").all_inner_texts()]
        walk.check("Awaiting sign-off: only those cases", shown and set(shown) == {"Awaiting sign-off"}, f"{len(shown)} cases")
        stage.click()
        walk.check("For a person to check is there", walk.section("For a person to check").count() == 1)
        page.fill("#workflow-search", FLAGGED_NAME)
        page.locator("#workflow-cases tbody tr button", has_text="Open").first.click()
        page.locator("#case-runs").wait_for(timeout=20000)
        runs = page.locator("#case-runs").inner_text()
        walk.check(f"{FLAGGED_NAME}: the flagged test, who checked it and their note", "Checked by" in runs,
                   next((l for l in runs.splitlines() if "Checked by" in l), "none")[:140])
        walk.snap("8-flagged")
        walk.close_window()

    # ------------------------------------------------------------------ #
    def reset() -> None:
        page.goto(walk.base)
        page.locator("#header-demo-btn").wait_for(timeout=30000)
        page.locator("#header-demo-btn").click()
        page.locator("#demo-reset").click()
        walk.check("Reset demo asks first", page.get_by_role("alertdialog").count() == 1)
        started = time.time()
        with page.expect_navigation(timeout=120000):
            page.locator("#demo-confirm").click()
        page.locator("#header-demo-btn").wait_for(timeout=60000)
        walk.check("Still signed in as the leader", leader["name"] in page.inner_text("header"), f"{time.time() - started:.0f} s")
        walk.check("The pipeline is back where it started", walk.pipeline() == before, walk.pipeline())
        walk.check("The audience's requisition is gone", len(walk.db("SELECT 1 FROM project_demands")) == demand_count)
        walk.check("The test is there to take again", not walk.db("SELECT 1 FROM skillgap_assessments WHERE userId = ?", newcomer["userId"]))

    part(1, "The whole company on one page", leader_first)
    part(2, "From a job description to the right people", match)
    part(3, "The employee takes the test", assessment)
    part(4, "Learning with proof", learning)
    part(5, "The manager decides", decide)
    part(6, "The client resume unlocks", resume)
    part(7, "The client's answer", client)
    part(8, "Back to the top", leader_again)
    part(9, "Reset demo", reset)


def main() -> int:
    options = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    options.add_argument("--real-ai", action="store_true", help="use the Gemini key in .env")
    options.add_argument("--headed", action="store_true", help="show the browser")
    options.add_argument("--keep", action="store_true", help="keep the temporary folder")
    args = options.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is needed: pip install playwright")
        return 2
    if not (REPO / "frontend/dist/index.html").exists():
        print("Build the frontend first: npm run build in frontend/")
        return 2

    folder = Path(tempfile.mkdtemp(prefix="cybridge-walk-"))
    (folder / "shots").mkdir()
    port, env = free_port(), server_env(folder, args.real_ai)
    print(f"Starting the app on a new database ({'real AI' if args.real_ai else 'no AI key'}), port {port}...")
    server = start_server(folder, port, env)
    base = f"http://127.0.0.1:{port}"
    roles = {p["label"]: p for p in CAST}
    try:
        conn = sqlite3.connect(folder / "walk.db")
        names = dict(conn.execute("SELECT id, name FROM users"))
        conn.close()
        for p in CAST:
            p["name"] = names[p["userId"]]
        people = {"Leadership": roles["Leadership"], "Manager": roles["Manager"],
                  "employees": [p for p in CAST if p["label"] == "Employee"]}
        if people["employees"][2]["name"] != CLEARED_NAME:
            print(f"The script clears {CLEARED_NAME}, but the cast's trained person is {people['employees'][2]['name']}.")
            return 1

        with sync_playwright() as pw:
            browser = None
            for channel in ("chrome", "msedge", None):
                try:
                    browser = pw.chromium.launch(channel=channel, headless=not args.headed) if channel else pw.chromium.launch(headless=not args.headed)
                    break
                except Exception:
                    continue
            if browser is None:
                print("No browser to drive: install Chrome or Edge, or run: playwright install chromium")
                return 2
            page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
            page.set_default_timeout(20000)
            problems: list[str] = []
            page.on("pageerror", lambda e: problems.append(f"page: {e}"))
            page.on("response", lambda r: problems.append(f"{r.status} {r.url}") if r.status >= 500 else None)

            walk = Walk(page, base, folder / "walk.db", folder / "shots")
            print("\n0. Before you start")
            page.goto(base)
            walk.check("The Demo button is hidden before signing in",
                       page.locator("#header-demo-btn").count() == 0)
            code, password = sign_in_code(env, people["Leadership"]["userId"]), secrets.token_urlsafe(18)
            status = page.evaluate(
                "async (b) => (await fetch('/api/auth/login', {method: 'POST', headers: {'Content-Type': 'application/json'},"
                " body: JSON.stringify(b)})).status",
                {"identifier": people["Leadership"]["userId"], "code": code, "password": password})
            walk.check(f"Signed in as {people['Leadership']['name']} with a sign-in code", status == 200, status)
            page.goto(base)
            page.locator("#header-demo-btn").wait_for(timeout=30000)

            run(walk, people, date.today().isoformat())

            walk.part = "10."
            print("\n10. On a phone")
            phone = browser.new_context(viewport={"width": 390, "height": 844}, storage_state=page.context.storage_state()).new_page()
            phone.goto(base)
            phone.locator("#header-demo-btn").wait_for(timeout=30000)
            phone.locator("#header-demo-btn").click()
            phone.locator(".modal-panel").wait_for()
            over = phone.evaluate("document.documentElement.scrollWidth - innerWidth")
            box = phone.locator(".modal-panel").bounding_box()
            walk.check("The Demo panel fits the screen", over <= 0 and box["x"] >= 0 and box["x"] + box["width"] <= 390, f"{over} {box}")
            phone.screenshot(path=str(folder / "shots" / "10-phone.png"))

            walk.check("No page errors and no server errors", not problems, problems[:3])
            browser.close()

        passed = sum(ok for _, ok, _ in walk.results)
        print(f"\n{passed} of {len(walk.results)} checks passed.")
        for line, ok, detail in walk.results:
            if not ok:
                print(f"  FAIL  {line}  {detail[:160]}")
        return 0 if passed == len(walk.results) else 1
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        if args.keep:
            print(f"Kept: {folder}")
        else:
            for _ in range(20):                     # Windows lets go of the database's files a moment later
                shutil.rmtree(folder, ignore_errors=True)
                if not folder.exists():
                    break
                time.sleep(0.5)


if __name__ == "__main__":
    sys.exit(main())
