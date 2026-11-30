import React, { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Bot, Check, Loader2, Square, X } from "lucide-react";
import { AiJob, attach, cancel, dismiss, elapsed, release, snapshot, subscribe } from "../lib/background";

/* What an AI action in the background is doing now, as the server reports it: the
   action, the model being asked (and that the first was busy, when it was), the checks.
   The seconds are counted here; there is no percentage, because nothing knows how far
   through its answer a model is. */

const useTick = (on: boolean) => {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!on) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [on]);
  return now;
};

const waiting = (job: AiJob) => job.status === "queued" || job.status === "running";

/** Stops the action: nothing of it is kept, and the screen stops waiting at once. */
const StopButton: React.FC<{ job: AiJob; id?: string }> = ({ job, id }) => {
  const [stopping, setStopping] = useState(false);
  return (
    <button
      type="button" id={id} disabled={stopping}
      onClick={() => { setStopping(true); cancel(job.id); }}
      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-semibold shrink-0 disabled:opacity-50"
      style={{ border: "1px solid var(--line)", color: "var(--text)" }}
      title="Stop it: nothing of it is kept"
    >
      <Square className="h-2.5 w-2.5" aria-hidden="true" /> {stopping ? "Stopping" : "Stop"}
    </button>
  );
};

/** One line: what it is doing, and for how long. */
export const AiProgress: React.FC<{ job: AiJob | null; className?: string; id?: string }> = ({ job, className = "", id }) => {
  const now = useTick(!!job && waiting(job));
  if (!job || !waiting(job)) return null;
  const seconds = elapsed(job, now);
  return (
    <div id={id} role="status" aria-live="polite" className={`text-[12px] leading-snug ${className}`} style={{ color: "var(--text-dim)" }}>
      <span className="flex items-start gap-2">
        <Loader2 className="h-3.5 w-3.5 mt-0.5 shrink-0 animate-spin" style={{ color: "var(--accent)" }} aria-hidden="true" />
        <span>
          <span style={{ color: "var(--text)" }}>{job.stage ?? job.label}</span>
          <span className="font-mono"> · {seconds} s </span>
          <StopButton job={job} id={id ? `${id}-stop` : undefined} />
          <span className="block text-[11px]" style={{ color: "var(--text-mute)" }}>
            {job.status === "queued"
              ? "It starts as soon as a worker is free."
              : `The AI gets up to ${job.limitSeconds} s; after that the answer comes from the records. You can leave this page: it carries on.`}
          </span>
        </span>
      </span>
    </div>
  );
};

/** The header's list of this person's AI actions: those under way, and those just done. */
export const AiTray: React.FC = () => {
  const all = useSyncExternalStore(subscribe, snapshot);
  const shown = all.filter(t => !t.hidden);
  const busy = shown.filter(t => waiting(t.job));
  const [open, setOpen] = useState(false);
  const now = useTick(busy.length > 0);
  if (!shown.length) return null;
  return (
    <div className="relative">
      <button
        type="button" id="header-ai-btn" className="header-btn" onClick={() => setOpen(o => !o)}
        aria-expanded={open} title="AI actions you started"
        aria-label={busy.length ? `AI at work: ${busy.length}` : "AI actions done"}
      >
        {busy.length
          ? <Loader2 className="h-4 w-4 animate-spin" style={{ color: "var(--accent)" }} aria-hidden="true" />
          : <Bot className="h-4 w-4" aria-hidden="true" />}
        {/* On a phone, the icon and the count: the header has little room. */}
        <span className="text-[12px]">
          {busy.length
            ? <><span className="hidden sm:inline">AI at work: </span>{busy.length}</>
            : <span className="hidden sm:inline">AI done</span>}
        </span>
      </button>
      {open && (
        <div
          id="header-ai-list" role="dialog" aria-label="AI actions"
          className="absolute right-0 mt-2 w-[min(22rem,calc(100vw-2rem))] rounded-lg p-3 space-y-2 shadow-xl z-50"
          style={{ background: "var(--surface)", border: "1px solid var(--line)" }}
        >
          <p className="text-[11px]" style={{ color: "var(--text-mute)" }}>
            AI actions you started on this page. They carry on while you work elsewhere; open the page again to see the answer.
          </p>
          <ul className="space-y-2">
            {shown.map(({ job }) => (
              <li key={job.id} className="flex items-start gap-2 text-[12px]" style={{ color: "var(--text-dim)" }}>
                {waiting(job)
                  ? <Loader2 className="h-3.5 w-3.5 mt-0.5 shrink-0 animate-spin" style={{ color: "var(--accent)" }} aria-hidden="true" />
                  : job.status === "succeeded"
                    ? <Check className="h-3.5 w-3.5 mt-0.5 shrink-0" style={{ color: "var(--ok)" }} aria-hidden="true" />
                    : job.status === "cancelled"
                      ? <Square className="h-3 w-3 mt-0.5 shrink-0" style={{ color: "var(--text-mute)" }} aria-hidden="true" />
                      : <X className="h-3.5 w-3.5 mt-0.5 shrink-0" style={{ color: "var(--risk)" }} aria-hidden="true" />}
                <span className="min-w-0 flex-1">
                  <span className="block" style={{ color: "var(--text)" }}>
                    {job.label}{job.about ? ` · ${job.about}` : ""}
                  </span>
                  <span className="block">
                    {waiting(job)
                      ? `${job.stage ?? "Waiting for a free worker"} · ${elapsed(job, now)} s`
                      : job.status === "succeeded" ? `Done in ${job.seconds} s`
                        : job.status === "cancelled" ? "Stopped: nothing was kept" : "Did not finish"}
                  </span>
                </span>
                {waiting(job) && <StopButton job={job} />}
                {!waiting(job) && (
                  <button type="button" onClick={() => dismiss(job.id)} className="text-[11px] underline shrink-0" style={{ color: "var(--text-mute)" }}>
                    Clear
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};

/** When a screen opens, pick up the AI actions it started and has not shown yet - still
    under way, or done while it was closed; when it closes, let them carry on. */
export function usePickUp(
  wheres: string[],
  progress: (where: string, job: AiJob) => void,
  answer: (where: string, response: Response) => void,
) {
  const handlers = useRef({ progress, answer });
  handlers.current = { progress, answer };
  const picked = useRef(new Set<string>());
  const listed = useRef<string[]>(wheres);
  listed.current = wheres;
  const key = wheres.join("|");
  // Looked at again whenever the list changes: an action found after a reload arrives late.
  const all = useSyncExternalStore(subscribe, snapshot);
  useEffect(() => {
    for (const where of listed.current) {
      if (picked.current.has(where)) continue;
      const found = attach(where, job => handlers.current.progress(where, job));
      if (!found) continue;
      picked.current.add(where);
      handlers.current.progress(where, found.job);
      found.response.then(r => handlers.current.answer(where, r)).finally(() => picked.current.delete(where));
    }
  }, [key, all]);
  useEffect(() => () => {
    listed.current.forEach(release);
    picked.current.forEach(release);
    picked.current.clear();
  }, []);
}
