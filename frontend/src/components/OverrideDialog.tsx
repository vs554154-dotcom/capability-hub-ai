import React, { useEffect, useState } from "react";
import { AlertTriangle, X } from "lucide-react";
import { Tag } from "./ui/Page";

/* When the orchestrator says "not yet" (an answer of 409 with canOverride), a manager
   may still go ahead by giving a reason. The reason is kept with the case. */

export interface OverrideAsk {
  title: string;
  message: string;
  action: string;
}

export const MIN_REASON = 10;

export const OverrideDialog: React.FC<{
  ask: OverrideAsk | null;
  onConfirm: (reason: string) => Promise<string | null>;
  onCancel: () => void;
}> = ({ ask, onConfirm, onCancel }) => {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!ask) return;
    setReason(""); setError(""); setBusy(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onCancel();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [ask]);
  if (!ask) return null;
  const confirm = async () => {
    setBusy(true); setError("");
    const failed = await onConfirm(reason.trim());
    setBusy(false);
    if (failed) setError(failed);
  };
  return (
    <div className="modal-backdrop fixed inset-0 z-[60] bg-black/60 flex items-start sm:items-center justify-center p-3 sm:p-6 overflow-y-auto" onClick={onCancel}>
      <div
        role="dialog" aria-modal="true" aria-label={ask.title} onClick={e => e.stopPropagation()}
        className="modal-panel rounded-2xl w-full max-w-lg p-5 sm:p-6 shadow-2xl space-y-4 my-4"
        style={{ background: "var(--surface)", border: "1px solid var(--line)", color: "var(--text)" }}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-extrabold flex items-center gap-2">
            <AlertTriangle className="h-5 w-5" style={{ color: "var(--warn)" }} aria-hidden="true" /> {ask.title}
          </h2>
          <button type="button" onClick={onCancel} className="header-btn" aria-label="Close"><X className="h-4 w-4" aria-hidden="true" /></button>
        </div>
        <p className="text-[13px]" style={{ color: "var(--text-dim)" }}>{ask.message}</p>
        <label htmlFor="override-reason" className="block text-[12.5px] font-semibold" style={{ color: "var(--text-dim)" }}>
          Why go ahead now? (kept with the case, {MIN_REASON} or more characters)
        </label>
        <textarea
          id="override-reason" rows={3} value={reason} onChange={e => setReason(e.target.value)}
          placeholder="For example: the client interview is in three days."
          className="w-full rounded-lg px-3 py-2 text-[13px] focus:outline-none"
          style={{ background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" }}
        />
        {error && <p role="alert"><Tag tone="risk">{error}</Tag></p>}
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" onClick={onCancel} className="header-btn">Cancel</button>
          <button
            type="button" id="override-confirm" onClick={confirm} disabled={busy || reason.trim().length < MIN_REASON}
            className="header-btn header-btn-primary disabled:opacity-50"
          >
            {busy ? "Working…" : ask.action}
          </button>
        </div>
      </div>
    </div>
  );
};
