import React, { useEffect, useState } from "react";
import { ArrowRight, ListTodo } from "lucide-react";
import { SectionCard, Tag } from "./ui/Page";

/* A manager's next steps: the cases of their team that wait on them, read from the
   orchestrator. Nothing here is a separate to-do list that could fall out of step. */

interface WaitingCase {
  userId: string; demandId: string; name: string; projectName: string;
  stageLabel: string; nextAction: string; daysInStage: number | null; waitingFor: string;
}

const days = (n: number | null) => (n === null ? "" : n === 0 ? "today" : `${n} day${n === 1 ? "" : "s"}`);

export const WaitingOnYou: React.FC<{ onOpenWorkflow?: () => void; limit?: number }> = ({ onOpenWorkflow, limit = 5 }) => {
  const [cases, setCases] = useState<WaitingCase[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/workflow/cases")
      .then(res => (res.ok ? res.json() : Promise.reject(res.status)))
      .then(data => !cancelled && setCases((data.cases as WaitingCase[]).filter(c => c.waitingFor === "manager")))
      .catch(() => !cancelled && setFailed(true));
    return () => { cancelled = true; };
  }, []);

  return (
    <SectionCard
      title="Waiting on you"
      subtitle="Your team's cases where the next step is yours, longest waiting first. The orchestrator drafts what it can; the decisions are yours."
      icon={ListTodo}
      aside={onOpenWorkflow ? (
        <button type="button" onClick={onOpenWorkflow} className="header-btn" id="open-workflow-btn">
          Workflow <ArrowRight className="h-4 w-4" aria-hidden="true" />
        </button>
      ) : undefined}
    >
      {failed ? (
        <p className="text-sm" style={{ color: "var(--text-dim)" }}>Your next steps could not be loaded. Refresh to try again.</p>
      ) : cases === null ? (
        <div className="skeleton h-16" />
      ) : cases.length === 0 ? (
        <p className="text-sm" style={{ color: "var(--text-dim)" }}>Nothing waits on you. Cases appear here when a step is yours.</p>
      ) : (
        <ul className="space-y-2" id="waiting-on-you">
          {[...cases].sort((a, b) => (b.daysInStage ?? 0) - (a.daysInStage ?? 0)).slice(0, limit).map(c => (
            <li key={`${c.userId}-${c.demandId}`} className="stat-tile flex flex-wrap items-center justify-between gap-2" style={{ padding: "10px 12px" }}>
              <span className="min-w-0">
                <strong className="text-[13px]" style={{ color: "var(--text)" }}>{c.name}</strong>
                <span className="text-[12px]" style={{ color: "var(--text-mute)" }}> · {c.projectName}</span>
                <span className="block text-[12.5px]" style={{ color: "var(--text-dim)" }}>{c.nextAction}</span>
              </span>
              <span className="flex items-center gap-2 shrink-0">
                <Tag>{c.stageLabel}</Tag>
                <span className="text-[11.5px]" style={{ color: "var(--text-mute)" }}>{days(c.daysInStage)}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
      {cases && cases.length > limit && (
        <p className="text-[12px] mt-2" style={{ color: "var(--text-mute)" }}>And {cases.length - limit} more on the Workflow page.</p>
      )}
    </SectionCard>
  );
};
