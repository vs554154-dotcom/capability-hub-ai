# CyBridge demo script

About 20 minutes, one story: from a client's demand to a person who is ready.

This is the printed version of the **Script** tab in the app's Demo panel
(`frontend/src/components/demoScript.ts`). A test keeps the two in step.

## Before you start

1. Put `DEMO_TOOLS="true"` in `.env` and start the app on your own computer. The Demo
   button does not exist anywhere else.
2. Open `http://localhost:8000` and sign in as David Vance
   (`david.vance@capabilityhub.ai`). If that account has no password yet, make a code
   with `python backend/scripts/sign_in_code.py david.vance@capabilityhub.ai` and press
   **I have a sign-in code**.
3. Press **Demo** at the top, then **Reset demo**, so the demo starts from its starting point.
4. If interview dates have passed, the reset has already moved them ahead.

To check the whole demo before you give it, run
`backend/.venv/Scripts/python backend/scripts/walk_demo.py` (it needs `pip install
playwright` once, and Chrome or Edge). It does every step below in a real browser, on a
copy of the app of its own, and says which step, if any, does not show what you will point
at. Your own database is not touched.

To change person at any time: **Demo** → **People** → **Switch**.

## The story

### 1. The whole company on one page (about 2 min)

As **David Vance (leader)**

- You land on Readiness. Point at Enterprise Readiness Index, then at Deployment pipeline.
- Scroll to Certifications: certification health, and who has one expiring within 90 days.
- Scroll to Capability supply against open demand.

> Say: “Every number comes from a stored record. A certification counts only once a manager has verified it, and only until it expires.”

### 2. From a job description to the right people (about 4 min)

As **Olivia Grant (manager)**

- Open Demand to deploy. In the search box type Claims and pick Claims Knowledge Assistant.
- Point at the bands: Strong, Partial, Low. Click Partial and read one Fit Rationale.
- Press Upload a JD file and pick any file from sample-data/job-descriptions, or paste one from the audience.
- Press AI Competency Extraction, fill any box that is still empty, then press Publish Requisition to Agent Hub.
- On the new requisition's ranking, tick Select for handoff on the top two and press Hand off 2 to the SkillGap agent: one result says who was handed off and which skills they are missing between them.

> Say: “Everyone is ranked with a reason. If nobody has a skill, it says so instead of inventing a match.”

### 3. The employee takes the test (about 3 min)

As **Nadia Gill (employee)**

- On My readiness, show the project and what is still missing. Press Take the Level-1 assessment.
- Press Generate Project Hiring Assessment. While the AI writes the questions, the line under the button says what it is doing, and Stop would end it with nothing kept. Answer two questions with Check Answer.
- Open Part 2: Video. Type a short answer to each spoken question, pressing Next Question in between, then press Grade all 3 at once: they are graded side by side, with one combined result.
- Open Part 4: Will Survey, choose the answers, then press Finish and save my result. Show the score and the gaps.

> Say: “The server marks it. The right answers never reach the browser before you answer.”

### 4. Learning with proof (about 1 min)

As **Ajay Agarwal (employee)**

- On My readiness, scroll to Flexible Agentic Learning Journey and press Take Knowledge Check Quiz.
- Answer and press Submit answers. If it does not pass, try again. Close it and scroll down to the proof that is waiting for the manager.

> Say: “Finishing a course is not enough. A manager must see real work.”

### 5. The manager decides (about 3 min)

As **Olivia Grant (manager)**

- On Team board, scroll to Pending Workplace Evidence Verification Queue. Write a comment and press Approve Evidence.
- Just above it, in Certifications to verify, write what you checked with the issuer and press Verify.
- In the table above it, find Ritu Chatterjee. Press Post-Training GROW Assessment, then Clear for Deployment, then Close Brief.

> Say: “The manager sees readiness at handoff against readiness now, and signs it off.”

### 6. The client resume unlocks (about 2 min)

As **Olivia Grant (manager)**

- Open Demand to deploy, search for Visual Quality Inspection and find Ritu Chatterjee in the ranking.
- On that card press Client Resume Readiness. All three checks are green: press Generate Client Resume.
- Point at the note above the resume: the verifier checked every claim in it against the records.

> Say: “It is written only from verified facts, and only after these three checks. A resume that claims more is replaced by one built from the facts alone.”

### 7. The client's answer (about 2 min)

As **Olivia Grant (manager)**

- Press Close Window, open Workflow, search for Ritu Chatterjee and press Open.
- Under The client interview, paste this reply from the client: “Ritu did well in the interview and we are happy to go ahead. She was a little light on Docker.” Press Fill in from the e-mail.
- Point at the note under the button: the result, the words it rests on and the weak skill were each checked against the e-mail. Set The day of the interview to today and press Record the interview.
- Under The client's decision choose Started on the project, keep today's date and press Record the decision: her time to readiness and time to deployment appear.
- Scroll down to Steps the orchestrator took by itself: Docker is now one of her gaps, so it drafted a track on it for her manager and told her.

> Say: “The client never signs in. We paste their reply, the agent reads it, and what it fills in is checked against the e-mail before a person saves it.”

### 8. Back to the top (about 3 min)

As **David Vance (leader)**

- On Readiness, show that Cleared, Resume ready and On the project have each gone up by one, then point at Time to readiness and deployment, and at Client interview pass rate beside them.
- Open Workflow, search for Ritu Chatterjee and press Open: every step of the case, and every agent run, with who started it.
- Press Awaiting sign-off: the orchestrator drafted these checks by itself when training finished, and told each person.
- Scroll to For a person to check: anything the verifier marks holds its case until someone presses Mark as checked and writes what they checked. Search for Nakul Tiwari and press Open: the run list shows the flagged test, who checked it and their note.

> Say: “One flow, from a client's demand to a person who is ready, with proof at each step.”

## If something does not go as planned

- **The AI is busy or out of its daily quota.** The app still answers, and says that the
  text was computed from records. Nothing else changes.
- **An AI action takes long.** The line under the button says what it is doing. Press
  **Stop** to end it: nothing of it is kept, and you can press the button again.
- **A wrong click.** Press **Demo**, then **Reset demo**. It takes a few seconds and keeps
  a backup in `backups/`.
- **You want your own starting point.** Prepare the demo as you like, then press **Save as
  the starting point**. Reset goes back to that from then on.
