import React, { useCallback, useEffect, useState } from "react";
import { BadgeCheck, CalendarClock, ExternalLink, Plus, ShieldCheck, X } from "lucide-react";
import { Certification, Skill } from "../types";
import { SectionCard, StatTile, Tag, Tone, scoreTone } from "./ui/Page";

/* Certifications: a person records what they hold, their manager verifies it against the
   issuer's record, and only verified ones that have not expired count - in the readiness
   index and on a client resume. Every figure here is counted from the records shown. */

const FIELD = "w-full rounded-lg px-3 py-2 text-[13px] focus:outline-none";
const FIELD_STYLE: React.CSSProperties = { background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text)" };
const LABEL = "block text-[12px] font-semibold mb-1";
const dim: React.CSSProperties = { color: "var(--text-dim)" };
const mute: React.CSSProperties = { color: "var(--text-mute)" };

/** Today where the viewer is, as YYYY-MM-DD (toISOString would give the day in UTC). */
export const localDay = (moment: Date = new Date()) =>
  new Date(moment.getTime() - moment.getTimezoneOffset() * 60000).toISOString().slice(0, 10);

const shortDate = (d?: string) => {
  if (!d) return "";
  const parsed = new Date(d.length === 10 ? `${d}T00:00:00` : d);
  return Number.isNaN(parsed.getTime()) ? d : parsed.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
};

export const STATUS: Record<Certification["status"], { label: string; tone: Tone }> = {
  pending: { label: "Waiting for a manager", tone: "warn" },
  verified: { label: "Verified", tone: "ok" },
  rejected: { label: "Turned down", tone: "risk" },
};

export const validityText = (c: Certification): { text: string; tone?: Tone } => {
  switch (c.validity) {
    case "no_expiry": return { text: "Does not expire" };
    case "expired": return { text: `Expired ${shortDate(c.expiresOn)}`, tone: "risk" };
    case "expiring": return {
      text: c.daysLeft === 0 ? "Expires today" : `Expires in ${c.daysLeft} day${c.daysLeft === 1 ? "" : "s"}`, tone: "warn",
    };
    default: return { text: `Valid until ${shortDate(c.expiresOn)}` };
  }
};

async function errorOf(res: Response): Promise<string> {
  try {
    const body = await res.json();
    return body.error || `The server answered ${res.status}.`;
  } catch {
    return `The server answered ${res.status}.`;
  }
}

/** One certification as a row: what, from whom, its state and how long it is valid. */
const CertRow: React.FC<{ c: Certification; skillName?: string; showHolder?: boolean; children?: React.ReactNode }> = ({
  c, skillName, showHolder, children,
}) => {
  const valid = validityText(c);
  return (
    <li className="stat-tile space-y-1.5" style={{ padding: "10px 12px" }} id={`cert-${c.id}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <span className="min-w-0">
          {showHolder && c.userName && <strong className="block text-[12.5px]" style={{ color: "var(--text)" }}>{c.userName}</strong>}
          <span className="block text-[13px] font-semibold" style={{ color: "var(--text)" }}>{c.name}</span>
          <span className="block text-[12px]" style={mute}>
            {c.issuer}{skillName ? ` · ${skillName}` : ""} · issued {shortDate(c.issuedOn)}
            {c.credentialId ? ` · ID ${c.credentialId}` : ""}
          </span>
        </span>
        <span className="flex flex-wrap items-center gap-1.5 min-w-0">
          <Tag tone={STATUS[c.status].tone}>{STATUS[c.status].label}</Tag>
          <Tag tone={valid.tone}>{valid.text}</Tag>
        </span>
      </div>
      {c.credentialUrl && (
        <a href={c.credentialUrl} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-[12px] hover:underline"
           style={{ color: "var(--accent)" }}>
          <ExternalLink className="h-3 w-3" aria-hidden="true" /> Check with the issuer
        </a>
      )}
      {c.reviewComment && (
        <p className="text-[12px]" style={dim}><strong>Manager's note:</strong> {c.reviewComment}</p>
      )}
      {children}
    </li>
  );
};

const EMPTY = { name: "", issuer: "", skillId: "", issuedOn: "", expiresOn: "", credentialId: "", credentialUrl: "" };

/** The signed-in person's certifications, and a form to record one. */
export const MyCertifications: React.FC<{ userId: string; skills: Skill[] }> = ({ userId, skills }) => {
  const [items, setItems] = useState<Certification[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [saved, setSaved] = useState("");
  const skillName = (id?: string) => skills.find(s => s.id === id)?.name;
  const today = localDay();

  const load = useCallback(() => {
    fetch(`/api/certifications?userId=${encodeURIComponent(userId)}`)
      .then(res => (res.ok ? res.json() : Promise.reject(res.status)))
      .then((data: Certification[]) => { setItems(data); setFailed(false); })
      .catch(() => setFailed(true));
  }, [userId]);
  useEffect(load, [load]);

  const set = (key: keyof typeof EMPTY) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setForm(f => ({ ...f, [key]: e.target.value }));

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(""); setSaved("");
    try {
      const res = await fetch("/api/certifications", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...form, userId, skillId: form.skillId || null, expiresOn: form.expiresOn || null }),
      });
      if (!res.ok) { setErr(await errorOf(res)); return; }
      setForm(EMPTY); setOpen(false);
      setSaved("Recorded. Your manager checks it with the issuer; once verified, it counts.");
      load();
    } catch {
      setErr("The server could not be reached.");
    } finally {
      setBusy(false);
    }
  };

  const verified = (items || []).filter(c => c.status === "verified");
  const current = verified.filter(c => c.validity !== "expired");

  return (
    <SectionCard
      title="My certifications"
      subtitle="Record the certifications you hold. Your manager verifies each one against the issuer's record; a verified one that has not expired counts toward your readiness and may appear on a client resume."
      icon={BadgeCheck}
    >
      {!open && (
        <button type="button" className="header-btn header-btn-primary mb-3" id="add-certification-btn" onClick={() => { setOpen(true); setSaved(""); }}>
          <Plus className="h-4 w-4" aria-hidden="true" /> Add a certification
        </button>
      )}
      {saved && <p role="status" className="text-[12.5px] mb-3" style={{ color: "var(--ok)" }}>{saved}</p>}
      {open && (
        <form onSubmit={submit} className="stat-tile mb-4 space-y-3" style={{ padding: 14 }} id="certification-form">
          <div className="flex items-center justify-between">
            <strong className="text-[13px]" style={{ color: "var(--text)" }}>Add a certification</strong>
            <button type="button" className="header-btn" aria-label="Close the form" onClick={() => { setOpen(false); setErr(""); }}>
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="sm:col-span-2">
              <label htmlFor="cert-name" className={LABEL} style={dim}>Certification name *</label>
              <input id="cert-name" required maxLength={160} value={form.name} onChange={set("name")}
                     placeholder="As it is written on the certificate" className={FIELD} style={FIELD_STYLE} />
            </div>
            <div>
              <label htmlFor="cert-issuer" className={LABEL} style={dim}>Issuer *</label>
              <input id="cert-issuer" required maxLength={120} value={form.issuer} onChange={set("issuer")}
                     placeholder="Who awarded it" className={FIELD} style={FIELD_STYLE} />
            </div>
            <div>
              <label htmlFor="cert-skill" className={LABEL} style={dim}>Skill it proves</label>
              <select id="cert-skill" value={form.skillId} onChange={set("skillId")} className={FIELD} style={FIELD_STYLE}>
                <option value="">None in particular</option>
                {[...skills].sort((a, b) => a.name.localeCompare(b.name)).map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor="cert-issued" className={LABEL} style={dim}>Date issued *</label>
              <input id="cert-issued" type="date" required max={today} value={form.issuedOn} onChange={set("issuedOn")}
                     className={FIELD} style={FIELD_STYLE} />
            </div>
            <div>
              <label htmlFor="cert-expires" className={LABEL} style={dim}>Expiry date</label>
              <input id="cert-expires" type="date" min={form.issuedOn || undefined} value={form.expiresOn} onChange={set("expiresOn")}
                     className={FIELD} style={FIELD_STYLE} aria-describedby="cert-expires-hint" />
              <span id="cert-expires-hint" className="block text-[11.5px] mt-1" style={mute}>Leave empty if it does not expire.</span>
            </div>
            <div>
              <label htmlFor="cert-id" className={LABEL} style={dim}>Credential ID</label>
              <input id="cert-id" maxLength={120} value={form.credentialId} onChange={set("credentialId")}
                     placeholder="From the certificate" className={FIELD} style={FIELD_STYLE} />
            </div>
            <div>
              <label htmlFor="cert-url" className={LABEL} style={dim}>Verification link</label>
              <input id="cert-url" type="url" maxLength={500} value={form.credentialUrl} onChange={set("credentialUrl")}
                     placeholder="https://..." className={FIELD} style={FIELD_STYLE} />
            </div>
          </div>
          <p className="text-[12px]" style={mute}>A credential ID or link lets your manager check it with the issuer.</p>
          {err && <p role="alert" className="text-[12.5px]" style={{ color: "var(--risk)" }}>{err}</p>}
          <button type="submit" className="header-btn header-btn-primary" id="save-certification-btn" disabled={busy}>
            {busy ? "Saving..." : "Send for verification"}
          </button>
        </form>
      )}
      {failed ? (
        <p className="text-sm" style={dim}>Your certifications could not be loaded. Refresh to try again.</p>
      ) : items === null ? (
        <div className="skeleton h-16" />
      ) : items.length === 0 ? (
        <p className="text-sm" style={dim}>None recorded yet.</p>
      ) : (
        <>
          <p className="text-[12.5px] mb-2" style={dim}>
            {current.length} of {verified.length} verified {verified.length === 1 ? "certification is" : "certifications are"} current
            {items.length > verified.length ? `; ${items.length - verified.length} not verified` : ""}.
          </p>
          <ul className="space-y-2" id="my-certifications">
            {items.map(c => <CertRow key={c.id} c={c} skillName={skillName(c.skillId)} />)}
          </ul>
        </>
      )}
    </SectionCard>
  );
};

/** A manager's queue: their team's certifications waiting to be verified, and the verified
    ones that expire soon. A verdict needs a note of what was checked. */
export const CertificationQueue: React.FC<{ managerId: string }> = ({ managerId }) => {
  const [items, setItems] = useState<Certification[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});

  const load = useCallback(() => {
    fetch("/api/certifications")
      .then(res => (res.ok ? res.json() : Promise.reject(res.status)))
      .then((data: Certification[]) => { setItems(data.filter(c => c.userId !== managerId)); setFailed(false); })
      .catch(() => setFailed(true));
  }, [managerId]);
  useEffect(load, [load]);

  const decide = async (c: Certification, status: "verified" | "rejected") => {
    setBusy(c.id); setErrors(e => ({ ...e, [c.id]: "" }));
    try {
      const res = await fetch(`/api/certifications/${encodeURIComponent(c.id)}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status, comment: notes[c.id] || "" }),
      });
      if (!res.ok) {
        const message = await errorOf(res);
        setErrors(e => ({ ...e, [c.id]: message }));
        return;
      }
      load();
    } catch {
      setErrors(e => ({ ...e, [c.id]: "The server could not be reached." }));
    } finally {
      setBusy("");
    }
  };

  const waiting = (items || []).filter(c => c.status === "pending");
  const soon = (items || []).filter(c => c.status === "verified" && c.validity === "expiring")
    .sort((a, b) => (a.daysLeft ?? 0) - (b.daysLeft ?? 0));

  return (
    <SectionCard
      title="Certifications to verify"
      subtitle="Check each one with the issuer (its credential ID or link), then verify it or turn it down with a note. Only verified certifications that have not expired count toward readiness."
      icon={ShieldCheck}
      aside={items ? <Tag tone={waiting.length ? "warn" : "ok"}>{waiting.length} waiting</Tag> : undefined}
    >
      {failed ? (
        <p className="text-sm" style={dim}>Your team's certifications could not be loaded. Refresh to try again.</p>
      ) : items === null ? (
        <div className="skeleton h-16" />
      ) : (
        <div className="space-y-4">
          {waiting.length === 0 ? (
            <p className="text-sm" style={dim}>Nothing waits for you. A certification your team records appears here.</p>
          ) : (
            <ul className="space-y-2" id="certifications-to-verify">
              {waiting.map(c => (
                <CertRow key={c.id} c={c} showHolder>
                  <label htmlFor={`cert-note-${c.id}`} className="sr-only">What you checked</label>
                  <textarea
                    id={`cert-note-${c.id}`} rows={2} value={notes[c.id] || ""}
                    onChange={e => setNotes(n => ({ ...n, [c.id]: e.target.value }))}
                    placeholder="What did you check? For example: the credential ID on the issuer's site."
                    className="w-full rounded-lg px-2 py-1.5 text-[12.5px] focus:outline-none" style={FIELD_STYLE}
                  />
                  <span className="flex flex-wrap gap-2">
                    <button type="button" className="header-btn header-btn-primary" id={`verify-${c.id}`}
                            disabled={busy === c.id || !(notes[c.id] || "").trim()} onClick={() => decide(c, "verified")}>
                      Verify
                    </button>
                    <button type="button" className="header-btn" id={`reject-${c.id}`}
                            disabled={busy === c.id || !(notes[c.id] || "").trim()} onClick={() => decide(c, "rejected")}>
                      Turn down
                    </button>
                  </span>
                  {errors[c.id] && <p role="alert" className="text-[12px]" style={{ color: "var(--risk)" }}>{errors[c.id]}</p>}
                </CertRow>
              ))}
            </ul>
          )}
          {soon.length > 0 && (
            <div>
              <h4 className="text-[12.5px] font-semibold mb-2 flex items-center gap-1.5" style={dim}>
                <CalendarClock className="h-4 w-4" aria-hidden="true" /> Expiring within 90 days
              </h4>
              <ul className="space-y-2" id="team-certifications-expiring">
                {soon.map(c => <CertRow key={c.id} c={c} showHolder />)}
              </ul>
            </div>
          )}
        </div>
      )}
    </SectionCard>
  );
};

/** For leaders: certification health over everyone they may see, and what expires soon. */
export const CertificationOverview: React.FC = () => {
  const [items, setItems] = useState<Certification[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let cancelled = false;
    fetch("/api/certifications")
      .then(res => (res.ok ? res.json() : Promise.reject(res.status)))
      .then((data: Certification[]) => !cancelled && setItems(data))
      .catch(() => !cancelled && setFailed(true));
    return () => { cancelled = true; };
  }, []);

  const verified = (items || []).filter(c => c.status === "verified");
  const current = verified.filter(c => c.validity !== "expired");
  const soon = verified.filter(c => c.validity === "expiring").sort((a, b) => (a.daysLeft ?? 0) - (b.daysLeft ?? 0));
  const health = verified.length ? Math.round((current.length / verified.length) * 100) : null;

  return (
    <SectionCard
      title="Certifications"
      subtitle="Verified certifications that have not expired, out of all verified ones: the certification health in the index. Renew what expires soon before it falls out."
      icon={BadgeCheck}
    >
      {failed ? (
        <p className="text-sm" style={dim}>Certifications could not be loaded. Refresh to try again.</p>
      ) : items === null ? (
        <div className="skeleton h-16" />
      ) : verified.length === 0 ? (
        <p className="text-sm" style={dim}>Not measured: no certification has been verified yet.</p>
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 grid-cols-2 lg:grid-cols-4">
            <StatTile label="Certification health" value={`${health}%`} tone={scoreTone(health ?? 0)}
                      hint={`${current.length} of ${verified.length} verified are current`} />
            <StatTile label="Expired" value={verified.length - current.length} hint="verified, past their expiry date" />
            <StatTile label="Expiring in 90 days" value={soon.length} tone={soon.length ? "warn" : undefined} hint="to renew" />
            <StatTile label="Waiting for a manager" value={items.filter(c => c.status === "pending").length} hint="count once verified" />
          </div>
          {soon.length > 0 && (
            <ul className="space-y-2" id="certifications-expiring">
              {soon.slice(0, 6).map(c => <CertRow key={c.id} c={c} showHolder />)}
            </ul>
          )}
          {soon.length > 6 && <p className="text-[12px]" style={mute}>And {soon.length - 6} more expiring within 90 days.</p>}
        </div>
      )}
    </SectionCard>
  );
};
