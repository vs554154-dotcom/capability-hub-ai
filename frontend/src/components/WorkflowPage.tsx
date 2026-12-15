import React, { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle, Bot, CheckCircle2, ChevronRight, Circle, Cpu, RefreshCw, Search, UserCheck, Workflow, X,
} from "lucide-react";
import { PageHeader, SectionCard, StatTile, Tag, Tone } from "./ui/Page";
import { Verification, VerdictTag, VerificationNote } from "./VerificationNote";
import { localDay } from "./Certifications";
import { AiProgress, usePickUp } from "./AiProgress";
import { AiJob, fetchInBackground } from "../lib/background";

/* The orchestrator's view: every case (one person handed off to one client project),
   the stage the agents' records put it at, who it waits for, and every agent run. */

interface Case {
  userId: string; name: string; title: string; avatar: string; managerName: string | null;
  demandId: string; projectName: string; customerName: string; interviewDate: string | null;
  stage: string; stageLabel: string; since: string | null; daysInStage: number | null;
  waitingFor: "employee" | "manager" | "nobody"; waitingName: string | null; nextAction: string;
  notes: string[]; runs: number; problems: number; lastRunAt: string | null; toReview: number;
  /** Outputs marked Needs review that hold this case's next step until someone checks them. */
  held?: string[];
  /** Days from the handoff to the sign-off as cleared, and to starting on the project, once reached. */
  timeToReadinessDays: number | null; timeToDeploymentDays: number | null;
  interview?: Interview | null;
  decision?: Decision | null;
}

/** The client interview, as the client told someone on our side. */
interface Interview {
  outcome: "passed" | "not_passed"; heldOn: string; feedback?: string; weakSkills: string[];
  readRunId?: string; recordedBy?: string; recordedAt: string;
}

/** What the reader found in the client's e-mail, after the verifier took off what it does not say. */
interface Reading {
  outcome: "passed" | "not_passed" | "unclear"; outcomeQuote: string; heldOn: string; weakSkills: string[];
  summary: string; _fallback?: boolean; verification?: Verification | null; runId?: string | null;
}

interface Decision {
  outcome: "started" | "not_selected"; startedOn?: string; note?: string; recordedBy?: string; recordedAt: string;
}

interface Run {
  id: string; agent: string; label: string; group: string | null; status: "succeeded" | "refused" | "failed" | "cancelled";
  startedAt: string; by: string | null; aiCalls: number; aiAnswered: number; usedFallback: boolean;
  overrideReason: string | null; output: Record<string, unknown>; message: string | null; about?: string | null;
  verdict: Verification["verdict"] | null; checks: Verification["checks"];
  /** Who checked an output marked Needs review, when, and what they found. */
  reviewedAt?: string | null; reviewedBy?: string | null; reviewNote?: string | null;
  /** The run in Langfuse, when tracing is on and was on for this run. */
  traceUrl?: string | null;
}

interface CaseDetail {
  steps: Step[];
  case: Case;
  timeline: { label: string; at: string | null; reached: boolean }[];
  times: { timeToReadinessDays: number | null; timeToDeploymentDays: number | null };
  interview: Interview | null;
  decision: Decision | null;
  reasons: string[];
  overrides: { agent: string; reason: string; by: string | null; at: string }[];
  runs: Run[];
}

interface AgentRow {
  key: string; label: string; group: string; kind: "ai" | "rules" | "decision"; does: string;
  runs: number; refused: number; failed: number; fellBack: number; lastRunAt: string | null;
  checks: string | null; verified: number; fixed: number; toReview: number; secondOpinion: string | null;
}

interface Step {
  id: string; step: string; label: string; status: "running" | "done" | "failed"; attempts: number;
  startedAt: string; finishedAt: string | null; message: string | null; name?: string | null;
  /** "step": one the orchestrator takes by itself; "action": an AI action a person started. */
  kind: "step" | "action";
  /** For an action: what it is doing now, for how long, and who started it. */
  stage?: string | null; seconds?: number; by?: string | null;
}

interface Overview {
  days: number; agents: AgentRow[]; problems: Run[]; toReview: Run[]; working: Step[]; groups: string[];
  secondOpinion: { on: boolean; model: string };
  /** Langfuse: whether runs are traced, where to, and whether it has accepted the keys. */
  tracing?: { on: boolean; where: string | null; connected: boolean };
}

/** What the verifier found, when something did not simply pass. */
const Findings: React.FC<{ run: Run }> = ({ run }) => {
  const found = (run.checks || []).filter(c => c.result !== "pass");
  return (
    <span className="block space-y-1">
      {run.status === "succeeded" ? <VerdictTag verdict={run.verdict} /> : <span>–</span>}
      {found.map(c => (
        <span key={c.name} className="block text-[11.5px]" style={{ color: "var(--warn)" }}>{c.name}: {c.detail}</span>
      ))}
      {run.reviewedAt && (
        <span className="block text-[11.5px]" style={{ color: "var(--ok)" }}>
          Checked by {run.reviewedBy ?? "someone"}, {moment(run.reviewedAt)}: {run.reviewNote}
        </span>
      )}
    </span>
  );
};

/* The hard stop's way forward: a person says what they checked, and the case moves on.
   The output itself is not changed. */
const MarkChecked: React.FC<{ run: Run; onDone: () => void }> = ({ run, onDone }) => {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const send = async () => {
    setBusy(true);
    setErr("");
    try {
      const res = await fetch(`/api/workflow/runs/${run.id}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ note }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setErr(data.error || `The server answered ${res.status}.`);
        return;
      }
      setOpen(false);
      onDone();
    } catch {
      setErr("The server could not be reached.");
    } finally {
      setBusy(false);
    }
  };
  if (!open) {
    return <button type="button" className="header-btn" id={`check-${run.id}`} onClick={() => setOpen(true)}>Mark as checked</button>;
  }
  return (
    <span className="block space-y-1.5 min-w-[220px]">
      <textarea
        id={`check-note-${run.id}`} value={note} onChange={e => setNote(e.target.value)} rows={2}
        placeholder="What did you check? At least 10 characters."
        className="w-full rounded-lg px-2 py-1.5 text-[12.5px] focus:outline-none"
        style={{ background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" }}
      />
      <span className="flex flex-wrap gap-2">
        <button type="button" id={`check-send-${run.id}`} className="header-btn header-btn-primary"
                disabled={busy || note.trim().length < 10} onClick={send}>
          {busy ? "Saving..." : "Checked: let the case move on"}
        </button>
        <button type="button" className="header-btn" onClick={() => setOpen(false)}>Cancel</button>
      </span>
      {err && <span role="alert" className="block text-[11.5px]" style={{ color: "var(--risk)" }}>{err}</span>}
    </span>
  );
};

const STAGE_TONE: Record<string, Tone | undefined> = {
  handed_off: undefined, assessed: undefined, learning: "accent", trained: "accent",
  awaiting_signoff: "warn", not_ready: "risk", cleared: "ok", resume_ready: "ok", started: "ok", not_selected: "warn",
};

// A bare day (a start date) is read as that day where the viewer is, not as midnight UTC.
const date = (iso: string | null) =>
  iso ? new Date(iso.length === 10 ? `${iso}T12:00:00` : iso)
    .toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "Not recorded";
const moment = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const days = (n: number | null) => (n === null ? "–" : n === 0 ? "today" : `${n} day${n === 1 ? "" : "s"}`);
const words = (key: string) => key.replace(/([A-Z])/g, " $1").toLowerCase();

/** What a run produced, in a few words. */
const summary = (output: Record<string, unknown>) =>
  Object.entries(output)
    .filter(([, v]) => v !== null && v !== "" && v !== undefined)
    .map(([k, v]) => `${words(k)}: ${typeof v === "boolean" ? (v ? "yes" : "no") : String(v)}`)
    .join(" · ");

const RunResult: React.FC<{ run: Run }> = ({ run }) => (
  <span className="flex flex-wrap gap-1.5">
    <Tag tone={run.status === "succeeded" ? "ok" : run.status === "refused" ? "warn" : run.status === "cancelled" ? undefined : "risk"}>
      {run.status === "cancelled" ? "stopped" : run.status}
    </Tag>
    {run.aiCalls > 0 && (
      <Tag tone={run.usedFallback ? "warn" : undefined}>{run.usedFallback ? "fell back to records" : "model answered"}</Tag>
    )}
    {run.overrideReason && <Tag tone="warn">rule set aside</Tag>}
    {run.traceUrl && (
      <a href={run.traceUrl} target="_blank" rel="noopener noreferrer" id={`trace-${run.id}`}
         className="text-[11.5px] font-semibold underline self-center" style={{ color: "var(--accent)" }}>
        Open in Langfuse
      </a>
    )}
  </span>
);

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `The server answered ${res.status}`);
  return data as T;
}

const daysText = (n: number | null) => (n === null ? "Not reached yet" : `${n} day${n === 1 ? "" : "s"}`);

/** Time to readiness and time to deployment for one case, counted from its records. */
const CaseTimes: React.FC<{ times: CaseDetail["times"]; decision: Decision | null }> = ({ times, decision }) => (
  <div className="grid gap-3 sm:grid-cols-2" id="case-times">
    <StatTile label="Time to readiness" value={daysText(times.timeToReadinessDays)} hint="from the handoff to the sign-off as cleared" />
    <StatTile
      label="Time to deployment" value={daysText(times.timeToDeploymentDays)}
      hint={decision?.outcome === "not_selected" ? "the client did not select them" : "from the handoff to starting on the project"}
    />
  </div>
);

/** The client's decision once it has the resume: started on the project (on which day), or not selected. */
const DecisionForm: React.FC<{
  userId: string; demandId: string; earliest: string | null; interview: Interview | null; onDone: () => void;
}> = ({ userId, demandId, earliest, interview, onDone }) => {
  const today = localDay();
  // Nobody starts after an interview they did not pass, or before the interview.
  const failed = interview?.outcome === "not_passed";
  const from = [earliest, interview?.heldOn].filter((d): d is string => !!d).sort().pop() ?? null;
  const [outcome, setOutcome] = useState<"started" | "not_selected" | "">(failed ? "not_selected" : "");
  const [startedOn, setStartedOn] = useState(today);
  // After an interview not passed, the reason starts as what the client said there.
  const [note, setNote] = useState(failed ? interview?.feedback ?? "" : "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const ready = outcome === "started" ? !!startedOn : outcome === "not_selected" ? note.trim().length > 0 : false;
  const send = async () => {
    setBusy(true); setErr("");
    try {
      const res = await fetch(`/api/workflow/cases/${encodeURIComponent(userId)}/${encodeURIComponent(demandId)}/decision`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ outcome, startedOn: outcome === "started" ? startedOn : undefined, note }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { setErr(data.error || `The server answered ${res.status}.`); return; }
      onDone();
    } catch {
      setErr("The server could not be reached.");
    } finally {
      setBusy(false);
    }
  };
  const field = { background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" };
  return (
    <section className="stat-tile space-y-3" style={{ padding: 14 }} id="decision-form">
      <fieldset className="space-y-2">
        <legend className="stat-label mb-1">The client's decision</legend>
        {([["started", "Started on the project"], ["not_selected", "Not selected"]] as const).map(([value, label]) => (
          <label key={value} className="flex items-center gap-2 text-[13px]"
                 style={{ color: failed && value === "started" ? "var(--text-mute)" : "var(--text)" }}>
            <input type="radio" name="decision-outcome" value={value} checked={outcome === value}
                   disabled={failed && value === "started"}
                   onChange={() => setOutcome(value)} id={`decision-${value}`} />
            {label}
          </label>
        ))}
        {failed && (
          <p className="text-[12px]" style={{ color: "var(--text-mute)" }}>
            The client interview was not passed, so the decision can only be Not selected.
          </p>
        )}
      </fieldset>
      {outcome === "started" && (
        <label className="block text-[12.5px]" style={{ color: "var(--text-dim)" }}>
          The day they started
          <input type="date" id="decision-started-on" value={startedOn} max={today} min={from ?? undefined}
                 onChange={e => setStartedOn(e.target.value)}
                 className="mt-1 block w-full sm:w-56 rounded-lg px-3 py-2 text-[13px] focus:outline-none" style={field} />
        </label>
      )}
      {outcome && (
        <label className="block text-[12.5px]" style={{ color: "var(--text-dim)" }}>
          {outcome === "not_selected" ? "What the client said *" : "Note (optional)"}
          <textarea id="decision-note" rows={2} value={note} onChange={e => setNote(e.target.value)}
                    className="mt-1 w-full rounded-lg px-3 py-2 text-[13px] focus:outline-none" style={field} />
        </label>
      )}
      {err && <p role="alert" className="text-[12.5px]" style={{ color: "var(--risk)" }}>{err}</p>}
      <button type="button" className="header-btn header-btn-primary" id="decision-send" disabled={busy || !ready} onClick={send}>
        {busy ? "Saving..." : "Record the decision"}
      </button>
    </section>
  );
};

const OUTCOME_LABEL: Record<Interview["outcome"], string> = { passed: "Passed", not_passed: "Not passed" };

/** The client interview, as the client told someone on our side: passed or not, on which day,
    what they said and the skills they found weak. The client's e-mail can be pasted and read
    first; it only fills in the form, and nothing is kept until "Record the interview". */
const InterviewForm: React.FC<{ userId: string; demandId: string; earliest: string | null; onDone: () => void }> = ({
  userId, demandId, earliest, onDone,
}) => {
  const today = localDay();
  const base = `/api/workflow/cases/${encodeURIComponent(userId)}/${encodeURIComponent(demandId)}/interview`;
  const where = `read_interview:${userId}`;
  const [email, setEmail] = useState("");
  const [reading, setReading] = useState<Reading | null>(null);
  const [readJob, setReadJob] = useState<AiJob | null>(null);
  const [isReading, setIsReading] = useState(false);
  const [outcome, setOutcome] = useState<Interview["outcome"] | "">("");
  const [heldOn, setHeldOn] = useState("");
  const [feedback, setFeedback] = useState("");
  const [weak, setWeak] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  // The reading, from the request or from one that carried on while the case was closed.
  const receive = async (res: Response) => {
    try {
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (!data.cancelled) setErr(data.error || `The server answered ${res.status}.`);
        return;
      }
      const found: Reading = data.reading;
      setReading(found);
      // Fill in only what was found; what the person has typed is kept otherwise.
      if (found.outcome !== "unclear") setOutcome(found.outcome);
      if (found.heldOn) setHeldOn(found.heldOn);
      if (found.summary) setFeedback(found.summary);
      if (found.weakSkills.length) setWeak(found.weakSkills.join(", "));
    } finally {
      setIsReading(false);
      setReadJob(null);
    }
  };
  usePickUp([where], (_, job) => { setIsReading(true); setReadJob(job); }, (_, res) => { receive(res); });

  const readEmail = async () => {
    setIsReading(true); setErr(""); setReading(null);
    try {
      const res = await fetchInBackground(`${base}/read`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: email }),
      }, { where, onProgress: setReadJob });
      await receive(res);
    } catch {
      setErr("The server could not be reached.");
      setIsReading(false);
      setReadJob(null);
    }
  };

  const ready = !!outcome && !!heldOn && (outcome === "passed" || feedback.trim().length > 0);
  const send = async () => {
    setBusy(true); setErr("");
    try {
      const res = await fetch(base, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          outcome, heldOn, feedback,
          weakSkills: weak.split(",").map(w => w.trim()).filter(Boolean),
          readRunId: reading?.runId ?? undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { setErr(data.error || `The server answered ${res.status}.`); return; }
      onDone();
    } catch {
      setErr("The server could not be reached.");
    } finally {
      setBusy(false);
    }
  };
  const field = { background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" };
  const dim = { color: "var(--text-dim)" };
  return (
    <section className="stat-tile space-y-3" style={{ padding: 14 }} id="interview-form">
      <div>
        <h3 className="stat-label mb-1">The client interview</h3>
        <p className="text-[12.5px]" style={dim}>
          The client does not use CyBridge: record what they told you. Paste their e-mail to fill this in, then check
          every field before you save. If there was no interview, record the client's decision below.
        </p>
      </div>
      <label className="block text-[12.5px]" style={dim}>
        The client's e-mail (optional)
        <textarea id="interview-email" rows={4} value={email} onChange={e => setEmail(e.target.value)}
                  placeholder="Paste the client's reply about the interview"
                  className="mt-1 w-full rounded-lg px-3 py-2 text-[13px] focus:outline-none" style={field} />
      </label>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="header-btn" id="interview-read" disabled={isReading || !email.trim()} onClick={readEmail}>
          {isReading ? "Reading..." : "Fill in from the e-mail"}
        </button>
        {isReading && <AiProgress job={readJob} id="interview-progress" />}
      </div>
      {reading && (
        <div className="space-y-2" id="interview-reading">
          <p className="text-[12.5px]" style={dim}>
            {reading._fallback
              ? "Read without the AI, by rules: check every field."
              : "Read by the AI: check every field before you save."}
            {reading.outcome === "unclear" && " The e-mail does not say whether they passed: choose it below."}
            {reading.outcomeQuote && <> The e-mail says: <em>"{reading.outcomeQuote}"</em></>}
          </p>
          <VerificationNote verification={reading.verification} what="The reading" against="the e-mail" id="interview-verification" />
        </div>
      )}
      <fieldset className="space-y-2">
        <legend className="text-[12.5px] mb-1" style={dim}>The result *</legend>
        {(["passed", "not_passed"] as const).map(value => (
          <label key={value} className="flex items-center gap-2 text-[13px]" style={{ color: "var(--text)" }}>
            <input type="radio" name="interview-outcome" value={value} checked={outcome === value}
                   onChange={() => setOutcome(value)} id={`interview-${value}`} />
            {OUTCOME_LABEL[value]}
          </label>
        ))}
      </fieldset>
      <label className="block text-[12.5px]" style={dim}>
        The day of the interview *
        <input type="date" id="interview-held-on" value={heldOn} max={today} min={earliest ?? undefined}
               onChange={e => setHeldOn(e.target.value)}
               className="mt-1 block w-full sm:w-56 rounded-lg px-3 py-2 text-[13px] focus:outline-none" style={field} />
      </label>
      <label className="block text-[12.5px]" style={dim}>
        {outcome === "not_passed" ? "What the client said *" : "What the client said (optional)"}
        <textarea id="interview-feedback" rows={2} value={feedback} onChange={e => setFeedback(e.target.value)}
                  className="mt-1 w-full rounded-lg px-3 py-2 text-[13px] focus:outline-none" style={field} />
      </label>
      <label className="block text-[12.5px]" style={dim}>
        Skills the client found weak (a comma between each, optional)
        <input type="text" id="interview-weak" value={weak} onChange={e => setWeak(e.target.value)}
               className="mt-1 w-full rounded-lg px-3 py-2 text-[13px] focus:outline-none" style={field} />
      </label>
      {err && <p role="alert" className="text-[12.5px]" style={{ color: "var(--risk)" }}>{err}</p>}
      <button type="button" className="header-btn header-btn-primary" id="interview-send" disabled={busy || isReading || !ready} onClick={send}>
        {busy ? "Saving..." : "Record the interview"}
      </button>
    </section>
  );
};

/** The client interview once recorded. */
const InterviewNote: React.FC<{ interview: Interview }> = ({ interview }) => (
  <section className="stat-tile space-y-1.5" style={{ padding: 14 }} id="case-interview">
    <p className="flex flex-wrap items-center gap-2 text-[13px]">
      <strong>Client interview</strong>
      <Tag tone={interview.outcome === "passed" ? "ok" : "risk"}>{OUTCOME_LABEL[interview.outcome]}</Tag>
      <span style={{ color: "var(--text-mute)" }}>on {date(interview.heldOn)}</span>
    </p>
    {interview.feedback && (
      <p className="text-[12.5px]" style={{ color: "var(--text-dim)" }}>
        <strong style={{ color: "var(--text)" }}>The client:</strong> {interview.feedback}
      </p>
    )}
    {interview.weakSkills.length > 0 && (
      <p className="flex flex-wrap items-center gap-1.5 text-[12.5px]" style={{ color: "var(--text-dim)" }}>
        Found weak: {interview.weakSkills.map(s => <Tag key={s} tone="warn">{s}</Tag>)}
      </p>
    )}
    {interview.readRunId && (
      <p className="text-[11.5px]" style={{ color: "var(--text-mute)" }}>Filled in from the client's e-mail, checked and saved by a person.</p>
    )}
  </section>
);

interface FlowMap {
  stages: { key: string; label: string }[];
  paths: [string, string][];
  steps: { step: string; label: string }[];
}

/** The case graph the orchestrator runs (LangGraph), drawn from the graph itself: each stage
    in the column of its place in the flow, with how many cases are there now. */
const CaseGraph: React.FC<{
  map: FlowMap; counts: Record<string, number>; selected: string | null; onSelect: (stage: string | null) => void;
}> = ({ map, counts, selected, onSelect }) => {
  // A stage's column: the longest path to it from the first stage.
  const depth: Record<string, number> = {};
  const first = map.stages[0]?.key;
  if (first) depth[first] = 0;
  for (let round = 0; round < map.stages.length; round++) {
    for (const [from, to] of map.paths) {
      if (depth[from] !== undefined && (depth[to] ?? -1) < depth[from] + 1) depth[to] = depth[from] + 1;
    }
  }
  const columns: { key: string; label: string }[][] = [];
  for (const s of map.stages) (columns[depth[s.key] ?? 0] ??= []).push(s);
  return (
    <div className="flex flex-wrap items-center gap-2" id="case-graph" aria-label="The case graph">
      {columns.map((column, i) => (
        <React.Fragment key={i}>
          {i > 0 && <ChevronRight className="h-4 w-4 shrink-0" style={{ color: "var(--text-mute)" }} aria-hidden="true" />}
          <div className="flex flex-col gap-1.5">
            {column.map(s => (
              <button key={s.key} type="button" id={`graph-${s.key}`} aria-pressed={selected === s.key}
                      onClick={() => onSelect(selected === s.key ? null : s.key)}
                      className={`header-btn justify-between gap-3 ${selected === s.key ? "header-btn-primary" : ""}`}>
                <span>{s.label}</span>
                <strong>{counts[s.key] ?? 0}</strong>
              </button>
            ))}
          </div>
        </React.Fragment>
      ))}
    </div>
  );
};

const CaseDialog: React.FC<{ target: Case | null; onClose: () => void; onChanged?: () => void }> = ({ target, onClose, onChanged }) => {
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [error, setError] = useState("");
  const load = () => {
    if (!target) return;
    getJson<CaseDetail>(`/api/workflow/cases/${encodeURIComponent(target.userId)}/${encodeURIComponent(target.demandId)}`)
      .then(setDetail).catch(err => setError(err.message));
  };
  useEffect(() => {
    if (!target) return;
    setDetail(null); setError("");
    load();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [target]);
  if (!target) return null;
  const current = detail?.case ?? target;
  const signedOff = detail?.timeline.find(t => t.label.startsWith("Signed off"))?.at?.slice(0, 10) ?? null;
  const resumeMade = detail?.timeline.find(t => t.label === "Client resume made")?.at?.slice(0, 10) ?? null;
  const resumeReady = detail?.timeline.find(t => t.label === "Client resume ready")?.reached ?? false;
  const dim = { color: "var(--text-dim)" };
  return (
    <div className="modal-backdrop fixed inset-0 z-50 bg-black/60 flex items-start justify-center p-3 sm:p-6 overflow-y-auto" onClick={onClose}>
      <div
        role="dialog" aria-modal="true" aria-label={`Case: ${target.name}, ${target.projectName}`} onClick={e => e.stopPropagation()}
        className="modal-panel rounded-2xl w-full max-w-3xl p-5 sm:p-6 shadow-2xl space-y-5 my-4"
        style={{ background: "var(--surface)", border: "1px solid var(--line)", color: "var(--text)" }}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-lg font-extrabold">{target.name} · {target.projectName}</h2>
            <p className="text-[12.5px] mt-0.5" style={dim}>
              {target.customerName} · interview {date(target.interviewDate)} · <Tag tone={STAGE_TONE[current.stage]}>{current.stageLabel}</Tag>
            </p>
          </div>
          <button type="button" onClick={onClose} className="header-btn" aria-label="Close"><X className="h-4 w-4" aria-hidden="true" /></button>
        </div>
        <p className="text-[13px]" style={dim} id="case-next">
          <strong style={{ color: "var(--text)" }}>Next:</strong> {current.nextAction}
          {current.waitingName && <> (waiting on {current.waitingName}, {current.waitingFor})</>}
        </p>
        {error && <p role="alert"><Tag tone="risk">{error}</Tag></p>}
        {!detail && !error && <div className="skeleton h-40" aria-busy="true" />}
        {detail && (
          <>
            <CaseTimes times={detail.times} decision={detail.decision} />
            {detail.decision?.note && (
              <p className="text-[12.5px]" style={dim}><strong style={{ color: "var(--text)" }}>The client:</strong> {detail.decision.note}</p>
            )}
            {detail.interview && <InterviewNote interview={detail.interview} />}
            {current.stage === "resume_ready" && !(current.held && current.held.length) && !detail.interview && (
              <InterviewForm userId={target.userId} demandId={target.demandId} earliest={resumeMade ?? signedOff}
                             onDone={() => { load(); onChanged?.(); }} />
            )}
            {current.stage === "resume_ready" && !(current.held && current.held.length) && (
              <DecisionForm key={detail.interview?.outcome ?? "no-interview"} userId={target.userId} demandId={target.demandId}
                            earliest={signedOff} interview={detail.interview} onDone={() => { load(); onChanged?.(); }} />
            )}
            <section>
              <h3 className="stat-label mb-2">Timeline</h3>
              <ol className="space-y-1.5" id="case-timeline">
                {detail.timeline.map(t => (
                  <li key={t.label} className="flex items-center gap-2 text-[13px]" style={{ color: t.reached ? "var(--text)" : "var(--text-mute)" }}>
                    {t.reached
                      ? <CheckCircle2 className="h-4 w-4 shrink-0" style={{ color: "var(--ok)" }} aria-label="Done" />
                      : <Circle className="h-4 w-4 shrink-0" aria-label="Not yet" />}
                    <span className="flex-1">{t.label}</span>
                    <span className="text-[12px]" style={{ color: "var(--text-mute)" }}>{t.reached ? date(t.at) : ""}</span>
                  </li>
                ))}
              </ol>
            </section>
            {detail.steps.length > 0 && (
              <section>
                <h3 className="stat-label mb-2">Steps the orchestrator took by itself</h3>
                <ul className="space-y-1.5 text-[12.5px]" id="case-steps" style={dim}>
                  {detail.steps.map(st => (
                    <li key={st.id} className="flex flex-wrap items-center gap-2">
                      <Tag tone={st.status === "done" ? "ok" : st.status === "failed" ? "risk" : "accent"}>{st.status}</Tag>
                      <span style={{ color: "var(--text)" }}>{st.label}</span>
                      <span style={{ color: "var(--text-mute)" }}>{moment(st.finishedAt || st.startedAt)}</span>
                      {st.message && <span style={{ color: "var(--warn)" }}>{st.message}</span>}
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {detail.overrides.length > 0 && (
              <section>
                <h3 className="stat-label mb-2">Rules set aside</h3>
                <ul className="space-y-1.5 text-[12.5px]" style={dim}>
                  {detail.overrides.map(o => (
                    <li key={o.at}><strong style={{ color: "var(--text)" }}>{o.agent}</strong> early, by {o.by ?? "the server"} on {date(o.at)}: “{o.reason}”</li>
                  ))}
                </ul>
              </section>
            )}
            {!resumeReady && detail.reasons.length > 0 && (
              <section>
                <h3 className="stat-label mb-2">What still blocks the client resume</h3>
                <ul className="list-disc pl-5 space-y-1 text-[12.5px]" style={dim}>{detail.reasons.map(r => <li key={r}>{r}</li>)}</ul>
              </section>
            )}
            <section>
              <h3 className="stat-label mb-2">Agent runs ({detail.runs.length})</h3>
              {detail.runs.length === 0 ? (
                <p className="text-[12.5px]" style={dim}>No agent run is recorded for this case: it was set up before runs were recorded.</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="data-table min-w-[760px]" id="case-runs">
                    <thead><tr><th>When</th><th>Agent</th><th>By</th><th>Result</th><th>Checked</th><th>Produced</th></tr></thead>
                    <tbody>
                      {detail.runs.map(r => (
                        <tr key={r.id}>
                          <td className="whitespace-nowrap">{moment(r.startedAt)}</td>
                          <td style={{ color: "var(--text)", fontWeight: 600 }}>{r.label}</td>
                          <td>{r.by ?? "the orchestrator"}</td>
                          <td><RunResult run={r} /></td>
                          <td className="max-w-[240px]"><Findings run={r} /></td>
                          <td className="text-[12px]">{r.message || summary(r.output) || "–"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </div>
  );
};

export const WorkflowPage: React.FC = () => {
  const [data, setData] = useState<{ stages: { key: string; label: string; count: number }[]; cases: Case[] } | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [stage, setStage] = useState<string | null>(null);
  const [waiting, setWaiting] = useState<"all" | "employee" | "manager">("all");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<Case | null>(null);
  const [loading, setLoading] = useState(false);
  const [graph, setGraph] = useState<FlowMap | null>(null);

  const load = () => {
    setLoading(true); setError("");
    Promise.all([getJson<typeof data>("/api/workflow/cases"), getJson<Overview>("/api/workflow/agents")])
      .then(([c, o]) => { setData(c); setOverview(o); })
      .catch(err => setError(err.message))
      .finally(() => setLoading(false));
    getJson<FlowMap>("/api/workflow/flow").then(setGraph).catch(() => setGraph(null));
  };
  useEffect(load, []);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.cases ?? []).filter(c =>
      (!stage || c.stage === stage)
      && (waiting === "all" || c.waitingFor === waiting)
      && (!q || [c.name, c.projectName, c.customerName, c.userId].some(v => v.toLowerCase().includes(q))));
  }, [data, stage, waiting, query]);

  const cases = data?.cases ?? [];
  const problems = overview ? overview.agents.reduce((n, a) => n + a.refused + a.failed, 0) : null;
  const toReview = overview ? overview.agents.reduce((n, a) => n + a.toReview, 0) : null;

  return (
    <div className="space-y-6 py-6">
      <PageHeader
        eyebrow="Orchestrator · Workflow"
        icon={Workflow}
        title="Every case, and what it waits for"
        lede={
          <>
            A case is one person handed off to one client project. The orchestrator works out where each case
            stands from what the agents stored, decides what may happen next, takes the steps that need no
            decision by itself, and records every agent run. Nothing here is typed in by hand.
          </>
        }
        steps={[
          <><strong>Find what waits on you.</strong> Filter by stage or by who must act.</>,
          <><strong>Open a case</strong> for its timeline, any rule set aside, and every agent run.</>,
          <><strong>Check the agents</strong>: what the orchestrator did by itself, what the verifier found, and what failed.</>,
        ]}
        actions={
          <button type="button" onClick={load} disabled={loading} className="header-btn disabled:opacity-60">
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" /> Refresh
          </button>
        }
      />

      {error && (
        <SectionCard title="The workflow could not be loaded" icon={AlertTriangle}>
          <p className="text-sm" style={{ color: "var(--text-dim)" }}>{error}. Refresh to try again.</p>
        </SectionCard>
      )}

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 stagger-children">
        <StatTile label="Open cases" value={data ? cases.length : "–"} hint="People handed off to a project" />
        <StatTile label="Waiting on employees" value={data ? cases.filter(c => c.waitingFor === "employee").length : "–"} hint="A test or learning to do" />
        <StatTile label="Waiting on managers" value={data ? cases.filter(c => c.waitingFor === "manager").length : "–"} hint="A track, a check, a sign-off or a resume" />
        <StatTile
          label={`For a person to check (${overview?.days ?? 30} days)`} value={toReview ?? "–"}
          tone={toReview ? "warn" : undefined} hint="Outputs the verifier marked; each holds its case until someone checks it"
        />
      </div>

      {graph && data && (
        <SectionCard
          title="How a case moves"
          subtitle={<>The orchestrator runs each case through this graph (LangGraph): it reads the case from the records,
            carries it as far as they show, then takes by itself the steps that need no decision
            ({graph.steps.map(s => s.label.toLowerCase()).join("; ")}) and stops where a person must act.
            Select a stage to show its cases.</>}
          icon={Workflow}
        >
          <CaseGraph map={graph} counts={Object.fromEntries(data.stages.map(s => [s.key, s.count]))}
                     selected={stage} onSelect={setStage} />
        </SectionCard>
      )}

      <SectionCard title="Cases" subtitle="Longest waiting first within each stage. Select a stage to show only its cases." icon={UserCheck}>
        {!data ? <div className="skeleton h-48" aria-busy="true" /> : (
          <div className="space-y-4">
            <div className="flex flex-wrap gap-2" id="workflow-stages" aria-label="Stages">
              <button type="button" onClick={() => setStage(null)} aria-pressed={stage === null}
                      className={`header-btn ${stage === null ? "header-btn-primary" : ""}`}>All {cases.length}</button>
              {data.stages.map(s => (
                <button key={s.key} type="button" onClick={() => setStage(stage === s.key ? null : s.key)} aria-pressed={stage === s.key}
                        className={`header-btn ${stage === s.key ? "header-btn-primary" : ""}`} disabled={!s.count}>
                  {s.label} {s.count}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap gap-3 items-center">
              <div className="relative flex-1 min-w-[200px]">
                <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2" style={{ color: "var(--text-mute)" }} aria-hidden="true" />
                <input
                  id="workflow-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Person, project or client"
                  className="w-full rounded-lg pl-9 pr-3 py-2 text-[13px] focus:outline-none"
                  style={{ background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" }}
                />
              </div>
              <label className="text-[12.5px] flex items-center gap-2" style={{ color: "var(--text-dim)" }}>
                Waiting on
                <select
                  id="workflow-waiting" value={waiting} onChange={e => setWaiting(e.target.value as typeof waiting)}
                  className="rounded-lg px-2 py-1.5 text-[13px]"
                  style={{ background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" }}
                >
                  <option value="all">anyone</option>
                  <option value="employee">the employee</option>
                  <option value="manager">the manager</option>
                </select>
              </label>
            </div>
            {cases.length === 0 ? (
              <p className="text-[13px]" style={{ color: "var(--text-dim)" }}>
                No cases yet. A case opens when someone is handed off to a project on Demand to deploy.
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="data-table min-w-[860px]" id="workflow-cases">
                  <thead>
                    <tr><th>Person</th><th>Project</th><th>Stage</th><th>Waiting on</th><th>Next step</th><th className="num">In stage</th><th /></tr>
                  </thead>
                  <tbody>
                    {shown.map(c => (
                      <tr key={`${c.userId}-${c.demandId}`}>
                        <td>
                          <span className="flex items-center gap-2.5">
                            <img src={c.avatar} alt="" className="h-7 w-7 rounded-full object-cover shrink-0" />
                            <span className="min-w-0">
                              <span className="block font-semibold" style={{ color: "var(--text)" }}>{c.name}</span>
                              <span className="block text-[11.5px]">{c.title}</span>
                            </span>
                          </span>
                        </td>
                        <td>
                          <span className="block" style={{ color: "var(--text)" }}>{c.projectName}</span>
                          <span className="block text-[11.5px]">{c.customerName} · interview {date(c.interviewDate)}</span>
                        </td>
                        <td><Tag tone={STAGE_TONE[c.stage]}>{c.stageLabel}</Tag></td>
                        <td>{c.waitingName ?? "–"}<span className="block text-[11.5px]">{c.waitingFor === "nobody" ? "nothing left to do" : c.waitingFor}</span></td>
                        <td className="max-w-[280px]">
                          {c.nextAction}
                          {c.notes.map(n => <span key={n} className="block text-[11.5px]" style={{ color: "var(--warn)" }}>{n}</span>)}
                        </td>
                        <td className="num whitespace-nowrap">{days(c.daysInStage)}</td>
                        <td>
                          <button type="button" className="header-btn" onClick={() => setOpen(c)} id={`case-${c.userId}-${c.demandId}`}>Open</button>
                        </td>
                      </tr>
                    ))}
                    {shown.length === 0 && (
                      <tr><td colSpan={7}>No case matches these filters.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </SectionCard>

      <SectionCard
        title="Agents"
        subtitle={`What each agent did in the last ${overview?.days ?? 30} days${cases.length ? ", for the people you can see" : ""}, and what the verifier checks on its output. Rules agents never ask the AI model; AI agents fall back to an answer from records when the model is unavailable. ${overview ? (overview.secondOpinion.on ? `A second model (${overview.secondOpinion.model}) also checks what rules cannot judge.` : "The second model's opinion is off: SECOND_OPINION turns it on, one more AI request per check.") : ""}${overview?.tracing?.on ? ` Every run also goes to Langfuse (${overview.tracing.where}) with names and e-mail addresses hidden${overview.tracing.connected ? "" : "; Langfuse has not accepted the keys yet"}.` : ""}`}
        icon={Bot}
      >
        {!overview ? <div className="skeleton h-40" aria-busy="true" /> : (
          <div className="grid gap-4 md:grid-cols-2" id="workflow-agents">
            {overview.groups.map(group => (
              <div key={group} className="rounded-xl p-4 space-y-2" style={{ border: "1px solid var(--line)" }}>
                <h4 className="text-[13.5px] font-bold" style={{ color: "var(--text)" }}>{group}</h4>
                <ul className="space-y-2">
                  {overview.agents.filter(a => a.group === group).map(a => (
                    <li key={a.key} className="text-[12.5px]" style={{ color: "var(--text-dim)" }}>
                      <span className="flex flex-wrap items-center gap-2">
                        <strong style={{ color: "var(--text)" }}>{a.label}</strong>
                        <Tag>{a.kind === "ai" ? "AI" : a.kind === "rules" ? "rules" : "decision"}</Tag>
                        <span>{a.runs} run{a.runs === 1 ? "" : "s"}</span>
                        {a.refused > 0 && <Tag tone="warn">{a.refused} refused</Tag>}
                        {a.failed > 0 && <Tag tone="risk">{a.failed} failed</Tag>}
                        {a.fellBack > 0 && <Tag tone="warn">{a.fellBack} fell back</Tag>}
                        {a.verified > 0 && <Tag tone="ok">{a.verified} verified</Tag>}
                        {a.fixed > 0 && <Tag tone="warn">{a.fixed} fixed</Tag>}
                        {a.toReview > 0 && <Tag tone="warn">{a.toReview} to check</Tag>}
                      </span>
                      <span className="block text-[12px]" style={{ color: "var(--text-mute)" }}>{a.does}</span>
                      <span className="block text-[12px]" style={{ color: "var(--text-mute)" }}>
                        <strong>Verifier:</strong> {a.checks ?? (a.kind === "decision" ? "not checked: a person's decision." : a.secondOpinion ? "no rule check." : "not checked yet.")}
                      </span>
                      {a.secondOpinion && (
                        <span className="block text-[12px]" style={{ color: "var(--text-mute)" }}>
                          <strong>Second opinion{overview.secondOpinion.on ? "" : " (off)"}:</strong> {a.secondOpinion}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </SectionCard>

      {overview && overview.working.length > 0 && (
        <SectionCard
          title="The orchestrator at work"
          subtitle="Steps it is taking now, or that failed and will be tried again in a few minutes (up to three times); and AI actions people started, under way in the background."
          icon={Workflow}
        >
          <ul className="space-y-1.5 text-[12.5px]" id="workflow-working" style={{ color: "var(--text-dim)" }}>
            {overview.working.map(st => st.kind === "action" ? (
              <li key={st.id} className="flex flex-wrap items-center gap-2">
                <Tag tone="accent">AI action</Tag>
                <span style={{ color: "var(--text)" }}>{st.label}</span>
                <span>
                  {st.name ? `about ${st.name}, ` : ""}started by {st.by ?? "someone"} at {moment(st.startedAt)}
                  {typeof st.seconds === "number" ? ` (${st.seconds} s)` : ""}
                </span>
                {st.stage && <span style={{ color: "var(--text-mute)" }}>{st.stage}</span>}
              </li>
            ) : (
              <li key={st.id} className="flex flex-wrap items-center gap-2">
                <Tag tone={st.status === "failed" ? "risk" : "accent"}>{st.status === "failed" ? `failed (try ${st.attempts})` : "working"}</Tag>
                <span style={{ color: "var(--text)" }}>{st.label}</span>
                <span>for {st.name ?? "someone"}, since {moment(st.startedAt)}</span>
                {st.message && <span style={{ color: "var(--warn)" }}>{st.message}</span>}
              </li>
            ))}
          </ul>
        </SectionCard>
      )}

      <SectionCard
        title="For a person to check"
        subtitle="Outputs the verifier marked because something would change a score or a decision. Nothing was changed. Until someone marks one as checked, saying what they checked, its case waits: the next step will not run."
        icon={AlertTriangle}
      >
        {!overview ? <div className="skeleton h-24" aria-busy="true" /> : overview.toReview.length === 0 ? (
          <p className="text-[13px]" style={{ color: "var(--text-dim)" }}>Nothing in the last {overview.days} days.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="data-table min-w-[820px]" id="workflow-review">
              <thead><tr><th>When</th><th>Agent</th><th>About</th><th>What the verifier found</th><th>Check</th></tr></thead>
              <tbody>
                {overview.toReview.map(r => (
                  <tr key={r.id}>
                    <td className="whitespace-nowrap">{moment(r.startedAt)}</td>
                    <td style={{ color: "var(--text)", fontWeight: 600 }}>{r.label}</td>
                    <td>{r.about ?? "–"}</td>
                    <td><Findings run={r} /></td>
                    <td><MarkChecked run={r} onDone={load} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>

      <SectionCard
        title={`Runs that did not succeed${problems ? ` (${problems})` : ""}`}
        subtitle="Refused: a rule or a check said no, and nothing changed. Failed: something broke; the person saw an error."
        icon={Cpu}
      >
        {!overview ? <div className="skeleton h-24" aria-busy="true" /> : overview.problems.length === 0 ? (
          <p className="text-[13px]" style={{ color: "var(--text-dim)" }}>None in the last {overview.days} days.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="data-table min-w-[640px]" id="workflow-problems">
              <thead><tr><th>When</th><th>Agent</th><th>About</th><th>By</th><th>Result</th><th>Why</th></tr></thead>
              <tbody>
                {overview.problems.map(r => (
                  <tr key={r.id}>
                    <td className="whitespace-nowrap">{moment(r.startedAt)}</td>
                    <td style={{ color: "var(--text)", fontWeight: 600 }}>{r.label}</td>
                    <td>{r.about ?? "–"}</td>
                    <td>{r.by ?? "the orchestrator"}</td>
                    <td><RunResult run={r} /></td>
                    <td className="text-[12px]">{r.message ?? "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>

      <CaseDialog target={open} onClose={() => setOpen(null)} onChanged={load} />
    </div>
  );
};
