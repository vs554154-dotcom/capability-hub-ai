/* AI actions in the background.

   An AI action (a Level-1 test, a grade, a chat answer, a briefing, a post-training
   check, a job description read, a client resume) can wait on the model for a couple of
   minutes. `fetchInBackground` asks the server to answer at once (Prefer:
   respond-async): it answers 202 with a job, does the action on a worker, and this asks
   for the job every second or so until it is done. The caller gets back a Response, the
   same one the request would have given - an answer, or a refusal with its status - so
   its own handling stays as it was.

   Every job is kept here while this page is open, for the header's "AI at work" list. A
   screen that is left while its job runs can pick the job up again when it is opened
   (`attach`), so leaving does not lose the answer. */

export interface AiJob {
  id: string;
  action: string;
  label: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  stage: string | null;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  seconds: number;
  waitedSeconds: number;
  limitSeconds: number;
  userId: string | null;
  about: string | null;
  result?: unknown;
  error?: { status: number; body: unknown };
}

interface Final { status: number; body: unknown }

export interface Tracked {
  job: AiJob;
  /** Which screen started it, e.g. "assessment" or "insight:E1005". */
  where?: string;
  /** A screen showing it is open; when none is, its answer waits for the next one. */
  live: boolean;
  /** Its answer has reached an open screen. */
  claimed: boolean;
  /** Dismissed from the "AI at work" list. */
  hidden: boolean;
  onProgress?: (job: AiJob) => void;
  done: Promise<Final>;
  /** Ends the wait before the next look, when the person stops it. */
  wake?: () => void;
}

const listeners = new Set<() => void>();
let tracked: Tracked[] = [];

const emit = () => {
  tracked = [...tracked];          // a new list, so React sees the change
  listeners.forEach(l => l());
};

export const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};

export const snapshot = () => tracked;

const toResponse = (final: Final) =>
  new Response(JSON.stringify(final.body), { status: final.status, headers: { "Content-Type": "application/json" } });

const unfinished = (job: AiJob) => job.status === "queued" || job.status === "running";

/** Seconds since it started (or was asked for), counted here between answers. */
export const elapsed = (job: AiJob, now = Date.now()) => {
  if (!unfinished(job)) return job.seconds;
  const since = Date.parse(job.startedAt ?? job.createdAt);
  return Number.isNaN(since) ? job.seconds : Math.max(job.seconds, Math.round((now - since) / 1000));
};

async function follow(entry: Tracked): Promise<Final> {
  let wait = 600;
  let failing = 0;
  while (unfinished(entry.job)) {
    await new Promise<void>(resolve => {
      const timer = setTimeout(resolve, wait);
      entry.wake = () => { clearTimeout(timer); resolve(); };
    });
    entry.wake = undefined;
    if (!unfinished(entry.job)) break;               // stopped meanwhile
    wait = Math.min(wait + 200, 2000);
    let res: Response;
    try {
      res = await fetch(`/api/jobs/${entry.job.id}`);
    } catch {
      // The server could not be reached: ask again, for a minute.
      if (++failing * wait > 60_000) return { status: 503, body: { error: "The server could not be reached." } };
      continue;
    }
    failing = 0;
    if (!res.ok) {
      // Signed out, or no longer this person's: there is nothing more to follow.
      const body = await res.json().catch(() => ({}));
      entry.job = { ...entry.job, status: "failed", stage: null };
      emit();
      return { status: res.status, body };
    }
    entry.job = (await res.json()).job as AiJob;
    entry.onProgress?.(entry.job);
    emit();
  }
  if (entry.live) entry.claimed = true;
  emit();
  return entry.job.status === "succeeded"
    ? { status: 200, body: entry.job.result }
    : { status: entry.job.error?.status ?? 500, body: entry.job.error?.body ?? { error: "It did not finish." } };
}

/** `fetch`, with the work done in the background and its progress reported. */
export async function fetchInBackground(
  url: string,
  init: RequestInit,
  options: { onProgress?: (job: AiJob) => void; where?: string } = {},
): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Prefer", "respond-async");
  const first = await fetch(url, { ...init, headers });
  if (first.status !== 202) return first;          // answered at once: bad input, no right, too many
  const job = (await first.json()).job as AiJob;
  const entry: Tracked = {
    job, where: options.where, live: true, claimed: false, hidden: false, onProgress: options.onProgress,
    done: Promise.resolve({ status: 0, body: null }),
  };
  entry.done = follow(entry);
  tracked = [entry, ...tracked.filter(t => !(options.where && t.where === options.where && !unfinished(t.job)))];
  emit();
  options.onProgress?.(job);
  return toResponse(await entry.done);
}

/** The screen `where` was left: its job, if any, carries on and keeps its answer. */
export const release = (where: string) => {
  tracked.forEach(t => {
    if (t.where === where) { t.live = false; t.onProgress = undefined; }
  });
};

/** A job the screen `where` started and has not shown yet: still under way, or done
    while the screen was closed. Its answer comes back as the request's would have. */
export const attach = (
  where: string, onProgress?: (job: AiJob) => void,
): { job: AiJob; response: Promise<Response> } | null => {
  const entry = tracked.find(t => t.where === where && !t.claimed && !t.live);
  if (!entry) return null;
  entry.live = true;
  entry.onProgress = onProgress;
  if (!unfinished(entry.job)) entry.claimed = true;
  emit();
  return { job: entry.job, response: entry.done.then(toResponse) };
};

// The screen an action's answer belongs to, for an action this page did not start: one
// still under way when the page was loaded again.
const WHERE: Record<string, (job: AiJob) => string | undefined> = {
  build_assessment: () => "assessment",
  read_jd: () => "read_jd",
  read_interview: job => (job.userId ? `read_interview:${job.userId}` : undefined),
  insight: job => (job.userId ? `insight:${job.userId}` : undefined),
  post_check: job => (job.userId ? `post_check:${job.userId}` : undefined),
};

/** After a sign-in or a reload: the person's actions still under way, followed again, so
    the list shows them and their screen picks up the answer. */
export async function restore() {
  let jobs: AiJob[] = [];
  try {
    const res = await fetch("/api/jobs");
    if (!res.ok) return;
    jobs = (await res.json()).jobs as AiJob[];
  } catch {
    return;
  }
  for (const job of jobs) {
    if (!unfinished(job) || tracked.some(t => t.job.id === job.id)) continue;
    const entry: Tracked = {
      job, where: WHERE[job.action]?.(job), live: false, claimed: false, hidden: false,
      done: Promise.resolve({ status: 0, body: null }),
    };
    entry.done = follow(entry);
    tracked = [...tracked, entry];
  }
  emit();
}

/** Stop an action. The server stops it before the AI's answer is used, so nothing of it
    is kept, and the screen waiting for it gets "Stopped before it finished." now. One
    that has just finished comes back with its answer instead. */
export async function cancel(id: string) {
  try {
    const res = await fetch(`/api/jobs/${id}/cancel`, { method: "POST" });
    if (!res.ok) return;
    const job = (await res.json()).job as AiJob;
    const entry = tracked.find(t => t.job.id === id);
    if (entry) {
      entry.job = job;
      entry.onProgress?.(job);
      entry.wake?.();
      emit();
    }
  } catch {
    // Not reached: the next look at the job says how it stands.
  }
}

/** Off the "AI at work" list. */
export const dismiss = (id: string) => {
  tracked.forEach(t => { if (t.job.id === id) t.hidden = true; });
  emit();
};

/** Signed out, or another person signed in: nothing of theirs is shown. */
export const forgetAll = () => {
  tracked = [];
  listeners.forEach(l => l());
};
