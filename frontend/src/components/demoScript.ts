// The presenter's script, shown in the Demo panel. docs/DEMO_SCRIPT.md is the printed
// version, and a test keeps the two, and the people named here, in step with the sample
// data. `as` is who to switch to, by their label and stage.

export interface DemoStep {
  as: "Leadership" | "Manager" | "handed_off" | "training" | null;
  title: string;
  minutes: number;
  clicks: string[];
  say: string;
}

export const DEMO_SCRIPT: DemoStep[] = [
  {
    as: "Leadership", title: "The whole company on one page", minutes: 2,
    clicks: [
      "You land on Readiness. Point at Enterprise Readiness Index, then at Deployment pipeline.",
      "Scroll to Certifications: certification health, and who has one expiring within 90 days.",
      "Scroll to Capability supply against open demand.",
    ],
    say: "Every number comes from a stored record. A certification counts only once a manager has verified it, and only until it expires.",
  },
  {
    as: "Manager", title: "From a job description to the right people", minutes: 4,
    clicks: [
      "Open Demand to deploy. In the search box type Claims and pick Claims Knowledge Assistant.",
      "Point at the bands: Strong, Partial, Low. Click Partial and read one Fit Rationale.",
      "Press Upload a JD file and pick any file from sample-data/job-descriptions, or paste one from the audience.",
      "Press AI Competency Extraction, fill any box that is still empty, then press Publish Requisition to Agent Hub.",
      "On the new requisition's ranking, tick Select for handoff on the top two and press Hand off 2 to the SkillGap agent: one result says who was handed off and which skills they are missing between them.",
    ],
    say: "Everyone is ranked with a reason. If nobody has a skill, it says so instead of inventing a match.",
  },
  {
    as: "handed_off", title: "The employee takes the test", minutes: 3,
    clicks: [
      "On My readiness, show the project and what is still missing. Press Take the Level-1 assessment.",
      "Press Generate Project Hiring Assessment. While the AI writes the questions, the line under the button says what it is doing, and Stop would end it with nothing kept. Answer two questions with Check Answer.",
      "Open Part 2: Video. Type a short answer to each spoken question, pressing Next Question in between, then press Grade all 3 at once: they are graded side by side, with one combined result.",
      "Open Part 4: Will Survey, choose the answers, then press Finish and save my result. Show the score and the gaps.",
    ],
    say: "The server marks it. The right answers never reach the browser before you answer.",
  },
  {
    as: "training", title: "Learning with proof", minutes: 1,
    clicks: [
      "On My readiness, scroll to Flexible Agentic Learning Journey and press Take Knowledge Check Quiz.",
      "Answer and press Submit answers. If it does not pass, try again. Close it and scroll down to the proof that is waiting for the manager.",
    ],
    say: "Finishing a course is not enough. A manager must see real work.",
  },
  {
    as: "Manager", title: "The manager decides", minutes: 3,
    clicks: [
      "On Team board, scroll to Pending Workplace Evidence Verification Queue. Write a comment and press Approve Evidence.",
      "Just above it, in Certifications to verify, write what you checked with the issuer and press Verify.",
      "In the table above it, find Ritu Chatterjee. Press Post-Training GROW Assessment, then Clear for Deployment, then Close Brief.",
    ],
    say: "The manager sees readiness at handoff against readiness now, and signs it off.",
  },
  {
    as: "Manager", title: "The client resume unlocks", minutes: 2,
    clicks: [
      "Open Demand to deploy, search for Visual Quality Inspection and find Ritu Chatterjee in the ranking.",
      "On that card press Client Resume Readiness. All three checks are green: press Generate Client Resume.",
      "Point at the note above the resume: the verifier checked every claim in it against the records.",
    ],
    say: "It is written only from verified facts, and only after these three checks. A resume that claims more is replaced by one built from the facts alone.",
  },
  {
    as: "Manager", title: "The client's answer", minutes: 2,
    clicks: [
      "Press Close Window, open Workflow, search for Ritu Chatterjee and press Open.",
      "Under The client interview, paste this reply from the client: “Ritu did well in the interview and we are happy to go ahead. She was a little light on Docker.” Press Fill in from the e-mail.",
      "Point at the note under the button: the result, the words it rests on and the weak skill were each checked against the e-mail. Set The day of the interview to today and press Record the interview.",
      "Under The client's decision choose Started on the project, keep today's date and press Record the decision: her time to readiness and time to deployment appear.",
      "Scroll down to Steps the orchestrator took by itself: Docker is now one of her gaps, so it drafted a track on it for her manager and told her.",
    ],
    say: "The client never signs in. We paste their reply, the agent reads it, and what it fills in is checked against the e-mail before a person saves it.",
  },
  {
    as: "Leadership", title: "Back to the top", minutes: 3,
    clicks: [
      "On Readiness, show that Cleared, Resume ready and On the project have each gone up by one, then point at Time to readiness and deployment, and at Client interview pass rate beside them.",
      "Open Workflow, search for Ritu Chatterjee and press Open: every step of the case, and every agent run, with who started it.",
      "Press Awaiting sign-off: the orchestrator drafted these checks by itself when training finished, and told each person.",
      "Scroll to For a person to check: anything the verifier marks holds its case until someone presses Mark as checked and writes what they checked. Search for Nakul Tiwari and press Open: the run list shows the flagged test, who checked it and their note.",
    ],
    say: "One flow, from a client's demand to a person who is ready, with proof at each step.",
  },
];
