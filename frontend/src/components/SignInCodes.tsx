import React, { useEffect, useMemo, useState } from "react";
import { Check, Copy, KeyRound, RefreshCw, Search, X } from "lucide-react";
import { User } from "../types";
import { SectionCard, Tag } from "./ui/Page";

/* One-time sign-in codes. An account opens only with one, and the same code replaces a
   forgotten password. The server decides who may make a code for whom: a manager for
   their own team, L&D for employees and managers, a leader for anyone. */

interface AccountState {
  userId: string;
  name: string;
  hasPassword: boolean;
  lastSignIn?: string | null;
  codeWaiting?: { createdAt: string; expiresAt: string; createdByName?: string | null } | null;
}

interface MadeCode {
  code: string;
  expiresAt: string;
  replacesPassword: boolean;
}

const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

const errorOf = async (res: Response) => {
  const data = await res.json().catch(() => ({}));
  return data.error || `The server answered ${res.status}.`;
};

export const SignInCodePanel: React.FC<{ userId: string; name: string }> = ({ userId, name }) => {
  const [state, setState] = useState<AccountState | null>(null);
  const [made, setMade] = useState<MadeCode | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");

  const load = async () => {
    setError("");
    const res = await fetch(`/api/auth/account/${encodeURIComponent(userId)}`);
    if (res.ok) setState(await res.json());
    else { setState(null); setError(await errorOf(res)); }
  };

  useEffect(() => { setMade(null); setCopied(false); load(); }, [userId]);

  const create = async () => {
    setBusy(true); setError(""); setCopied(false);
    try {
      const res = await fetch(`/api/auth/account/${encodeURIComponent(userId)}/sign-in-code`, { method: "POST" });
      if (!res.ok) { setError(await errorOf(res)); return; }
      setMade(await res.json());
      await load();
    } catch {
      setError("The server could not be reached.");
    } finally {
      setBusy(false);
    }
  };

  const copy = async () => {
    if (!made) return;
    try { await navigator.clipboard.writeText(made.code); setCopied(true); } catch { setCopied(false); }
  };

  const dim = { color: "var(--text-dim)" };
  const mute = { color: "var(--text-mute)" };

  return (
    <div className="space-y-3 text-[12.5px]" style={dim}>
      {state && (
        <ul className="space-y-1.5">
          <li className="flex flex-wrap items-center gap-2">
            {state.hasPassword
              ? <><Tag tone="ok">Account open</Tag>{state.lastSignIn && <span style={mute}>last signed in {when(state.lastSignIn)}</span>}</>
              : <><Tag tone="warn">Not opened yet</Tag><span style={mute}>{name} cannot sign in until they use a code.</span></>}
          </li>
          {state.codeWaiting && !made && (
            <li>
              A code is waiting, made {state.codeWaiting.createdByName ? `by ${state.codeWaiting.createdByName} ` : "on the server "}
              on {when(state.codeWaiting.createdAt)}. It works until {when(state.codeWaiting.expiresAt)}. A new code replaces it.
            </li>
          )}
        </ul>
      )}

      {made ? (
        <div className="rounded-xl p-4 space-y-3" style={{ background: "var(--surface-2)", border: "1px solid var(--line)" }}>
          <p className="text-[12px]" style={mute}>Sign-in code for {name}</p>
          <div className="flex flex-wrap items-center gap-3">
            <code id="sign-in-code-value" className="text-2xl font-bold tracking-[0.12em]" style={{ color: "var(--text)" }}>
              {made.code}
            </code>
            <button type="button" onClick={copy} className="header-btn">
              {copied ? <Check className="h-4 w-4" aria-hidden="true" /> : <Copy className="h-4 w-4" aria-hidden="true" />}
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
          <p>
            Shown only now. Give it to {name} in person or over a company chat. It works once, until {when(made.expiresAt)}:
            they sign in with their id or email, this code, and a new password.
            {made.replacesPassword && " Their current password keeps working until the code is used; using it signs them out everywhere else."}
          </p>
        </div>
      ) : (
        <div className="space-y-2">
          {state?.hasPassword && (
            <p style={mute}>
              {name} already has a password. A code lets them choose a new one, for example when they have forgotten it.
            </p>
          )}
          <button
            type="button" id="create-sign-in-code" onClick={create} disabled={busy || !state}
            className="header-btn header-btn-primary disabled:opacity-50"
          >
            {busy ? <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" /> : <KeyRound className="h-4 w-4" aria-hidden="true" />}
            {state?.hasPassword ? "Create a code for a new password" : "Create a sign-in code"}
          </button>
        </div>
      )}
      {error && <p role="alert"><Tag tone="risk">{error}</Tag></p>}
    </div>
  );
};

/** The panel in a dialog, for a row of a table. */
export const SignInCodeDialog: React.FC<{ person: { id: string; name: string } | null; onClose: () => void }> = ({ person, onClose }) => {
  useEffect(() => {
    if (!person) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [person]);
  if (!person) return null;
  return (
    <div className="modal-backdrop fixed inset-0 z-50 bg-black/60 flex items-start sm:items-center justify-center p-3 sm:p-6 overflow-y-auto" onClick={onClose}>
      <div
        role="dialog" aria-modal="true" aria-label={`Sign-in code for ${person.name}`} onClick={e => e.stopPropagation()}
        className="modal-panel rounded-2xl w-full max-w-lg p-5 sm:p-6 shadow-2xl space-y-4 my-4"
        style={{ background: "var(--surface)", border: "1px solid var(--line)", color: "var(--text)" }}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-extrabold flex items-center gap-2">
            <KeyRound className="h-5 w-5" style={{ color: "var(--accent)" }} aria-hidden="true" /> Sign-in code for {person.name}
          </h2>
          <button type="button" onClick={onClose} className="header-btn" aria-label="Close">
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
        <SignInCodePanel userId={person.id} name={person.name} />
      </div>
    </div>
  );
};

/** For L&D and leaders: find anyone, see whether their account is open, give a code. */
export const AccountsCard: React.FC = () => {
  const [people, setPeople] = useState<User[] | null>(null);
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState<User | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/users").then(r => (r.ok ? r.json() : [])).then(list => { if (!cancelled) setPeople(list); }).catch(() => setPeople([]));
    return () => { cancelled = true; };
  }, []);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q || !people) return [];
    return people
      .filter(p => [p.name, p.email, p.id].some(v => (v || "").toLowerCase().includes(q)))
      .slice(0, 8);
  }, [query, people]);

  return (
    <SectionCard
      title="Accounts and sign-in codes"
      subtitle="An account opens only with a one-time code. Find the person, create a code and give it to them directly; the same code replaces a forgotten password."
      icon={KeyRound}
    >
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-2">
          <label htmlFor="account-search" className="text-[12px] font-semibold" style={{ color: "var(--text-dim)" }}>Find a person</label>
          <div className="relative">
            <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2" style={{ color: "var(--text-mute)" }} aria-hidden="true" />
            <input
              id="account-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Name, email or id"
              className="w-full rounded-lg pl-9 pr-3 py-2 text-[13px] focus:outline-none"
              style={{ background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" }}
            />
          </div>
          {query.trim() && (
            <ul className="space-y-1" aria-label="People found">
              {matches.length === 0 && <li className="text-[12px]" style={{ color: "var(--text-mute)" }}>Nobody matches.</li>}
              {matches.map(p => (
                <li key={p.id}>
                  <button
                    type="button" onClick={() => setChosen(p)} aria-pressed={chosen?.id === p.id}
                    className="w-full text-left rounded-lg px-3 py-2 text-[12.5px]"
                    style={{
                      background: chosen?.id === p.id ? "rgb(var(--accent-rgb) / 12%)" : "var(--surface-2)",
                      border: "1px solid var(--line)", color: "var(--text)",
                    }}
                  >
                    <span className="font-semibold">{p.name}</span>
                    <span className="block text-[11.5px]" style={{ color: "var(--text-mute)" }}>{p.id} · {p.email} · {p.title}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="rounded-xl p-4" style={{ border: "1px solid var(--line)" }}>
          {chosen
            ? <><p className="text-[13.5px] font-bold mb-2" style={{ color: "var(--text)" }}>{chosen.name}</p><SignInCodePanel userId={chosen.id} name={chosen.name} /></>
            : <p className="text-[12.5px]" style={{ color: "var(--text-mute)" }}>Choose a person to see whether their account is open and to create a code.</p>}
        </div>
      </div>
    </SectionCard>
  );
};
