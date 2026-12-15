import React from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { Tag } from "./ui/Page";

/* What the verifier found on an agent's output: every check it made, against the
   records. "Fixed" means something unsupported was taken off; "Needs review" means a
   person should look, and nothing was changed. */

export interface Verification {
  verdict: "passed" | "fixed" | "needs_review";
  checks: { name: string; result: "pass" | "fixed" | "review"; detail: string }[];
}

export const VERDICT_LABEL: Record<Verification["verdict"], string> = {
  passed: "Verified", fixed: "Verified, with a fix", needs_review: "Needs review",
};

export const VerdictTag: React.FC<{ verdict: Verification["verdict"] | null | undefined }> = ({ verdict }) =>
  verdict ? <Tag tone={verdict === "passed" ? "ok" : "warn"}>{VERDICT_LABEL[verdict]}</Tag> : <Tag>Not checked</Tag>;

/** The verdict and, unless everything passed, what was found. */
export const VerificationNote: React.FC<{ verification?: Verification | null; what?: string; against?: string; id?: string }> = ({
  verification, what = "This", against = "the records", id,
}) => {
  if (!verification) return null;
  const found = verification.checks.filter(c => c.result !== "pass");
  const ok = verification.verdict === "passed";
  return (
    <div
      id={id} role="status"
      className="rounded-lg px-3 py-2 text-[12px] space-y-1"
      style={{ background: "var(--surface-2)", border: `1px solid ${ok ? "var(--line)" : "rgb(var(--warn-rgb, 245 158 11) / 45%)"}`, color: "var(--text-dim)" }}
    >
      <span className="flex flex-wrap items-center gap-2">
        {ok
          ? <ShieldCheck className="h-4 w-4 shrink-0" style={{ color: "var(--ok)" }} aria-hidden="true" />
          : <ShieldAlert className="h-4 w-4 shrink-0" style={{ color: "var(--warn)" }} aria-hidden="true" />}
        <VerdictTag verdict={verification.verdict} />
        <span>
          {ok
            ? `${what} was checked against ${against}: ${verification.checks.length} check${verification.checks.length === 1 ? "" : "s"} passed.`
            : verification.verdict === "fixed"
              ? `${what} was checked against ${against}, and something unsupported was taken off:`
              : `${what} was checked against ${against}. A person should look at:`}
        </span>
      </span>
      {found.length > 0 && (
        <ul className="list-disc pl-6 space-y-0.5">
          {found.map(c => <li key={c.name}><strong style={{ color: "var(--text)" }}>{c.name}.</strong> {c.detail}</li>)}
        </ul>
      )}
    </div>
  );
};
