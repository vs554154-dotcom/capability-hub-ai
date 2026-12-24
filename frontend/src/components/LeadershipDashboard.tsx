import React, { useEffect, useState } from "react";
import {
  AlertTriangle, CalendarClock, CheckCircle2, CircleDashed, Clock, Compass, Cpu, Gauge, Info, LineChart,
  ListChecks, Radar, Scale, ShieldAlert, Sparkles, Target, TrendingUp,
} from "lucide-react";
import { Meter, PageHeader, SectionCard, StatTile, Tag, scoreTone } from "./ui/Page";
import { Verification, VerificationNote } from "./VerificationNote";
import { Markdown } from "./ui/Markdown";
import { TrendChart } from "./ui/TrendChart";
import { CertificationOverview } from "./Certifications";

interface LeadershipDashboardProps {
  analyticsReport: string;
  /** The verifier's checks on the report, when the AI wrote it. */
  analyticsCheck?: Verification | null;
  isAnalyticsLoading: boolean;
  onGenerateAnalytics: () => void;
}

interface EriFactor {
  key: string;
  label: string;
  weight: number;
  score: number | null;
  measured: boolean;
  basis: string;
}

interface EriReport {
  enterpriseReadinessIndex: number | null;
  coverage: number;
  workforceCount: number;
  deployNowCount: number;
  factors: EriFactor[];
  trend: { day: string; eri: number; coverage: number }[];
}

interface Overview {
  riskRadar: { skillName: string; employeesTargeting: number; belowTarget: number; gapShare: number }[];
  supplyDemand: {
    skillName: string; openDemands: number; resourcesNeeded: number;
    ready: number; developing: number; balance: number; strategy: string;
  }[];
  pipeline: {
    handedOff: number; assessed: number; trackAssigned: number; trained: number; cleared: number; resumeReady: number;
    started: number;
  };
  /** Days per case, over the cases that reached the point: counts and days, never names. */
  times: {
    readiness: Spread; deployment: Spread;
    decisions: { started: number; notSelected: number };
  };
  /** Client interviews as managers recorded them: counts only, never names. */
  interviews: {
    recorded: number; passed: number; notPassed: number; passRatePct: number | null; notRecorded: number;
  };
  projection: {
    openGaps: number; employeesWithGaps: number;
    currentEri: number | null; projectedEri: number | null; coverage: number;
  };
  directives: string[];
  /** The eight workforce risks: counts, skills, teams' departments and projects, never a name. */
  risks: WorkforceRisk[];
  forecast: Forecast;
}

type RiskLevel = "act" | "watch" | "clear" | "not_measured";

interface WorkforceRisk {
  key: string;
  title: string;
  level: RiskLevel;
  figure: string | null;
  summary: string;
  items: string[];
  basis: string;
  action: string;
}

const RISK_LEVEL: Record<RiskLevel, { label: string; tone?: "risk" | "warn" | "ok" }> = {
  act: { label: "Act now", tone: "risk" },
  watch: { label: "Watch", tone: "warn" },
  clear: { label: "Clear", tone: "ok" },
  not_measured: { label: "Not measured" },
};

type ForecastStatus = "covered" | "on_track" | "at_risk" | "date_passed";

interface Forecast {
  forecast: boolean;
  history: number;
  minHistory: number;
  basis: string;
  medianDays?: number;
  underWay?: number;
  onPace?: number;
  behindPace?: number;
  nextReady?: string | null;
  lastReady?: string | null;
  demands?: {
    projectName: string; customerName: string; interviewDate: string | null; needed: number; handedOff: number;
    ready: number; expectedByInterview: number; behindPace: number; short: number; toHandOff: number;
    status: ForecastStatus;
  }[];
  demandsShown?: number;
  demandsWithCases?: number;
  atRisk?: number;
  demandsWithoutCases?: number;
}

const FORECAST_STATUS: Record<ForecastStatus, { label: string; tone: "risk" | "warn" | "ok" | "accent" }> = {
  at_risk: { label: "At risk", tone: "risk" },
  date_passed: { label: "Interview date passed", tone: "warn" },
  on_track: { label: "On track", tone: "accent" },
  covered: { label: "Covered", tone: "ok" },
};

/** Why a project is short: people still to hand off, and people handed off but not ready by the interview. */
const shortBecause = (short: number, toHandOff: number) => {
  const handOff = Math.min(short, toHandOff);
  return [handOff ? `${handOff} more to hand off` : "", short - handOff ? `${short - handOff} not ready by then` : ""]
    .filter(Boolean).join(", ");
};

/** "24 Dec 2026" from "2026-12-24", read as a calendar day wherever the browser is. */
const calendarDay = (d?: string | null) => {
  const m = d ? /^(\d{4})-(\d{2})-(\d{2})/.exec(d) : null;
  return m ? new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "not set";
};

/** "5 of 6 interviews passed; 2 client resumes with no interview recorded". */
const interviewHint = (i: Overview["interviews"]) => {
  const missing = i.notRecorded
    ? `${i.notRecorded} client resume${i.notRecorded === 1 ? "" : "s"} with no interview recorded` : "";
  if (!i.recorded) return missing ? `no interview recorded; ${missing}` : "no interview recorded yet";
  return `${i.passed} of ${i.recorded} interview${i.recorded === 1 ? "" : "s"} passed${missing ? `; ${missing}` : ""}`;
};

interface Spread { cases: number; medianDays: number | null; fastestDays: number | null; slowestDays: number | null }

const spreadHint = (s: Spread, counted: string, none: string) =>
  s.cases ? `median over ${s.cases} ${counted}; fastest ${s.fastestDays}, slowest ${s.slowestDays} days` : none;

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${url} answered ${res.status}`);
  return res.json();
}

export const LeadershipDashboard: React.FC<LeadershipDashboardProps> = ({
  analyticsReport,
  analyticsCheck,
  isAnalyticsLoading,
  onGenerateAnalytics,
}) => {
  const [eri, setEri] = useState<EriReport | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([getJson<EriReport>("/api/analytics/eri"), getJson<Overview>("/api/analytics/leadership")])
      .then(([e, o]) => { setEri(e); setOverview(o); })
      .catch(err => setError(err.message));
  }, []);

  const header = (
    <PageHeader
      eyebrow="Executive console · Capability Analytics AI"
      icon={TrendingUp}
      title="Enterprise capability readiness"
      lede={
        <>
          Bird's-eye intelligence computed live from workforce records: skill levels,
          manager-approved evidence, learning progress and open client demand. A component
          the platform does not record yet is shown as <strong>not measured</strong> and left
          out of the index, never estimated.
        </>
      }
      steps={[
        <><strong>Read the index.</strong> One score built from eight weighted components.</>,
        <><strong>Find the risk.</strong> Eight workforce risks, and who will be ready for each project in time.</>,
        <><strong>Check supply.</strong> Ready people against what open client demands need.</>,
        <><strong>Brief the board.</strong> The analytics copilot drafts it from these figures.</>,
      ]}
    />
  );

  if (error) {
    return (
      <div className="space-y-6 py-6">
        {header}
        <SectionCard title="Analytics unavailable" icon={AlertTriangle}>
          <p className="text-sm" style={{ color: "var(--text-dim)" }}>
            The readiness figures could not be loaded ({error}). Refresh the page to try again.
          </p>
        </SectionCard>
      </div>
    );
  }

  if (!eri || !overview) {
    return (
      <div className="space-y-6 py-6" aria-busy="true">
        {header}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="skeleton h-72 lg:col-span-5" />
          <div className="skeleton h-72 lg:col-span-7" />
        </div>
        <div className="skeleton h-64" />
      </div>
    );
  }

  const index = eri.enterpriseReadinessIndex;
  const unmeasuredWeight = 100 - eri.coverage;
  const trend = eri.trend.map(p => ({
    day: p.day, value: p.eri, note: `measured over ${p.coverage}% of the index`,
  }));
  const { projection } = overview;
  const projectionGain =
    projection.currentEri !== null && projection.projectedEri !== null
      ? projection.projectedEri - projection.currentEri : null;

  return (
    <div className="space-y-6 py-6">
      {header}

      {/* 1. The index and its history */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 stagger-children">
        <SectionCard
          className="lg:col-span-5"
          title="Enterprise Readiness Index"
          subtitle="Weighted average of the components measured today."
          icon={Gauge}
          aside={<Tag tone="accent">{eri.coverage}% of weight measured</Tag>}
        >
          {index === null ? (
            <p className="text-sm" style={{ color: "var(--text-dim)" }}>
              Not measurable yet: no component has data.
            </p>
          ) : (
            <>
              <div className="flex items-end gap-3">
                <span className="hero-figure">{index}%</span>
                <Tag tone={scoreTone(index)}>
                  {scoreTone(index) === "ok" ? "Strong" : scoreTone(index) === "warn" ? "Developing" : "At risk"}
                </Tag>
              </div>
              <div className="mt-4"><Meter value={index} tone={scoreTone(index)} label="Enterprise Readiness Index" /></div>
            </>
          )}
          <div className="grid grid-cols-3 gap-3 mt-5">
            <StatTile label="Workforce" value={eri.workforceCount} hint="employees scored" />
            <StatTile label="Deploy Now" value={eri.deployNowCount} hint="Skill and Will both 60+" />
            <StatTile label="Not measured" value={`${unmeasuredWeight}%`} hint="of the index's weight" />
          </div>
        </SectionCard>

        <SectionCard
          className="lg:col-span-7"
          title="Readiness over time"
          subtitle="One reading per day, taken when this page is opened. Nothing is back-filled."
          icon={LineChart}
        >
          {trend.length >= 2 ? (
            <TrendChart points={trend} label="Enterprise Readiness Index" />
          ) : (
            <div className="rounded-xl p-6 text-center" style={{ background: "var(--surface-2)", border: "1px dashed var(--line)" }}>
              <CircleDashed className="h-8 w-8 mx-auto mb-2" style={{ color: "var(--text-mute)" }} aria-hidden="true" />
              <p className="text-sm font-semibold" style={{ color: "var(--text)" }}>
                {trend.length === 1 ? `First reading recorded: ${trend[0].value}% on ${trend[0].day}` : "No readings yet"}
              </p>
              <p className="text-xs mt-1" style={{ color: "var(--text-mute)" }}>
                The line appears from the second day. It is built only from real daily readings.
              </p>
            </div>
          )}
        </SectionCard>
      </div>

      {/* What the demand-to-deployment agents have recorded so far */}
      <SectionCard
        title="Deployment pipeline"
        subtitle="People handed off to client projects, and how far each stage has got. Counted per person and project."
        icon={Target}
      >
        <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-7 gap-3">
          <StatTile label="Handed off" value={overview.pipeline.handedOff} hint="to a project" />
          <StatTile label="Assessed" value={overview.pipeline.assessed} hint="Level-1 taken for it" />
          <StatTile label="Track assigned" value={overview.pipeline.trackAssigned} hint="for the project" />
          <StatTile label="Trained" value={overview.pipeline.trained} hint="every step completed" />
          <StatTile label="Cleared" value={overview.pipeline.cleared} hint="by their manager" />
          <StatTile label="Resume ready" value={overview.pipeline.resumeReady} hint="all checks passed" />
          <StatTile label="On the project" value={overview.pipeline.started} hint="started with the client" />
        </div>
      </SectionCard>

      {/* How long the cases took, from what was recorded */}
      <SectionCard
        title="Time to readiness and deployment"
        subtitle="Calendar days from the handoff, over the cases that got that far: to the manager's sign-off as cleared, and to starting on the client's project. A case still under way is not counted. Interview results and decisions are what managers recorded from the client."
        icon={Clock}
      >
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3" id="deployment-times">
          <StatTile
            label="Time to readiness"
            value={overview.times.readiness.medianDays === null ? "Not measured" : `${overview.times.readiness.medianDays} days`}
            hint={spreadHint(overview.times.readiness, "cleared cases", "no case has been cleared yet")}
          />
          <StatTile
            label="Time to deployment"
            value={overview.times.deployment.medianDays === null ? "Not measured" : `${overview.times.deployment.medianDays} days`}
            hint={spreadHint(overview.times.deployment, "cases on the project", "nobody has started on a project yet")}
          />
          <StatTile
            label="Client decisions"
            value={`${overview.times.decisions.started} of ${overview.times.decisions.started + overview.times.decisions.notSelected}`}
            hint={overview.times.decisions.started + overview.times.decisions.notSelected
              ? "started on the project, of the decisions recorded" : "no decision recorded yet"}
          />
          <StatTile
            label="Client interview pass rate"
            value={overview.interviews.passRatePct === null ? "Not recorded" : `${overview.interviews.passRatePct}%`}
            hint={interviewHint(overview.interviews)}
          />
        </div>
      </SectionCard>

      {/* Who will be ready, and when: the pace of past cases set against each interview date */}
      <SectionCard
        title="Who will be ready, and when"
        subtitle="Each case still under way, dated by the pace of the cases already cleared, against its project's client interview."
        icon={CalendarClock}
      >
        {!overview.forecast.forecast ? (
          <p className="text-sm" style={{ color: "var(--text-dim)" }} id="readiness-forecast">{overview.forecast.basis}</p>
        ) : (<>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" id="readiness-forecast">
            <StatTile label="Under way" value={overview.forecast.underWay} hint="cases not cleared yet" />
            <StatTile
              label="On the usual pace"
              value={overview.forecast.onPace}
              hint={overview.forecast.onPace
                ? `expected ready ${calendarDay(overview.forecast.nextReady)} to ${calendarDay(overview.forecast.lastReady)}`
                : "none expected on pace"}
            />
            <StatTile label="Behind the usual pace" value={overview.forecast.behindPace}
                      hint="past their expected day, not cleared" tone={overview.forecast.behindPace ? "warn" : undefined} />
            <StatTile label="Projects at risk" value={`${overview.forecast.atRisk} of ${overview.forecast.demandsWithCases}`}
                      hint="open demands with people handed off" tone={overview.forecast.atRisk ? "risk" : "ok"} />
          </div>
          {!!overview.forecast.demands?.length && (
            <div className="overflow-x-auto mt-5">
              <table className="data-table min-w-[760px]" id="forecast-demands">
                <thead>
                  <tr>
                    <th>Project</th>
                    <th>Forecast</th>
                    <th>Client interview</th>
                    <th className="num">Needed</th>
                    <th className="num">Handed off</th>
                    <th className="num">Ready</th>
                    <th className="num">Expected by then</th>
                    <th className="num">Behind pace</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.forecast.demands.map(d => (
                    <tr key={`${d.projectName}-${d.customerName}`}>
                      <td>
                        <span style={{ color: "var(--text)", fontWeight: 600 }}>{d.projectName}</span>
                        <span className="block text-[11.5px]" style={{ color: "var(--text-mute)" }}>{d.customerName}</span>
                      </td>
                      <td>
                        <Tag tone={FORECAST_STATUS[d.status].tone}>{FORECAST_STATUS[d.status].label}</Tag>
                        {d.short > 0 && (
                          <span className="block text-[11.5px] mt-1" style={{ color: "var(--text-mute)" }}>
                            {d.short} short: {shortBecause(d.short, d.toHandOff)}
                          </span>
                        )}
                      </td>
                      <td>{calendarDay(d.interviewDate)}</td>
                      <td className="num">{d.needed}</td>
                      <td className="num">{d.handedOff}</td>
                      <td className="num">{d.ready}</td>
                      <td className="num">{d.expectedByInterview}</td>
                      <td className="num">{d.behindPace}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="note mt-3">
            <Info className="h-3.5 w-3.5 mt-0.5 flex-none" aria-hidden="true" />
            <span>
              {overview.forecast.basis} A case behind the usual pace is not counted as expected.
              Shown: {overview.forecast.demandsShown} of {overview.forecast.demandsWithCases} open demands with people handed
              off, those at risk first. {overview.forecast.demandsWithoutCases} open demands have nobody handed off yet.
            </span>
          </p>
        </>)}
      </SectionCard>

      {/* 2. What the index is made of */}
      <SectionCard
        title="How the index is built"
        subtitle="Eight weighted components. Unmeasured ones are excluded and the rest re-weighted, so the index never rests on a guess."
        icon={ListChecks}
      >
        <div className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-5">
          {eri.factors.map(f => (
            <div key={f.key}>
              <div className="flex items-center justify-between gap-3 mb-1.5">
                <span className="text-[13px] font-semibold" style={{ color: "var(--text)" }}>{f.label}</span>
                <span className="flex items-center gap-2">
                  <Tag>weight {f.weight}%</Tag>
                  {f.measured
                    ? <strong className="text-sm" style={{ color: "var(--text)" }}>{f.score}%</strong>
                    : <Tag tone="warn">Not measured</Tag>}
                </span>
              </div>
              {f.measured && f.score !== null
                ? <Meter value={f.score} tone={scoreTone(f.score)} label={f.label} />
                : <div className="meter" style={{ background: "var(--surface-3)" }} />}
              <p className="mt-1.5 text-[11.5px] leading-relaxed" style={{ color: "var(--text-mute)" }}>{f.basis}</p>
            </div>
          ))}
        </div>
      </SectionCard>

      {/* Certification health, and what expires soon */}
      <CertificationOverview />

      {/* The eight workforce risks */}
      <SectionCard
        title="Workforce risks"
        subtitle="The eight risks of the analytics specification, worked out from the records. One the records cannot show is marked not measured; each says how it is measured."
        icon={Radar}
        aside={<Tag tone={overview.risks.some(r => r.level === "act") ? "risk" : "ok"}>
          {overview.risks.filter(r => r.level === "act").length} to act on now
        </Tag>}
      >
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3" id="workforce-risks">
          {overview.risks.map(r => (
            <article key={r.key} className="rounded-xl p-4 flex flex-col gap-2" data-risk={r.key}
                     style={{ background: "var(--surface-2)", border: "1px solid var(--line)" }}>
              <div className="flex items-start justify-between gap-2">
                <h4 className="text-[13px] font-bold leading-snug" style={{ color: "var(--text)" }}>{r.title}</h4>
                <Tag tone={RISK_LEVEL[r.level].tone}>{RISK_LEVEL[r.level].label}</Tag>
              </div>
              {r.figure && <div className="text-lg font-bold" style={{ color: "var(--text)" }}>{r.figure}</div>}
              <p className="text-[12.5px] leading-relaxed" style={{ color: "var(--text-dim)" }}>{r.summary}</p>
              {r.items.length > 0 && (
                <ul className="space-y-1 text-[12px] leading-snug list-disc pl-4" style={{ color: "var(--text-dim)" }}>
                  {r.items.map(item => <li key={item}>{item}</li>)}
                </ul>
              )}
              <details className="mt-auto pt-1 text-[11.5px] leading-relaxed" style={{ color: "var(--text-mute)" }}>
                <summary className="cursor-pointer font-semibold" style={{ color: "var(--text-dim)" }}>How it is measured</summary>
                <p className="mt-1">{r.basis}</p>
                <p className="mt-1"><strong style={{ color: "var(--text-dim)" }}>{r.level === "not_measured" ? "To measure it: " : "What to do: "}</strong>
                  {r.action.replace(/^To measure it, /, "")}</p>
              </details>
            </article>
          ))}
        </div>
      </SectionCard>

      {/* 3. Where risk sits, and what to do */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <SectionCard
          title="Skill-gap risk"
          subtitle="Skills people are working toward, ranked by how many are still below their target level."
          icon={ShieldAlert}
        >
          {overview.riskRadar.length === 0 ? (
            <p className="text-sm" style={{ color: "var(--text-dim)" }}>Every targeted skill is at target.</p>
          ) : (
            <ul className="space-y-4">
              {overview.riskRadar.map(r => {
                const tone = r.gapShare >= 75 ? "risk" : r.gapShare >= 40 ? "warn" : "ok";
                return (
                  <li key={r.skillName}>
                    <div className="flex items-center justify-between gap-3 mb-1.5 text-[13px]">
                      <span className="font-semibold" style={{ color: "var(--text)" }}>{r.skillName}</span>
                      <span style={{ color: "var(--text-dim)" }}>
                        <strong style={{ color: "var(--text)" }}>{r.belowTarget}</strong> of {r.employeesTargeting} below target
                      </span>
                    </div>
                    <Meter value={r.gapShare} tone={tone} label={`${r.skillName}: ${r.gapShare}% below target`} />
                  </li>
                );
              })}
            </ul>
          )}
        </SectionCard>

        <SectionCard
          title="Directives"
          subtitle="Derived from the figures on this page. They change as the data does."
          icon={Compass}
        >
          <ol className="space-y-3">
            {overview.directives.map((d, i) => (
              <li key={i} className="flex gap-3 text-[13px] leading-relaxed" style={{ color: "var(--text-dim)" }}>
                <span className="flex-none grid place-items-center h-6 w-6 rounded-full text-[11px] font-bold font-mono"
                      style={{ background: "rgb(var(--accent-rgb) / 12%)", color: "var(--accent)" }}>{i + 1}</span>
                <span>{d}</span>
              </li>
            ))}
          </ol>
        </SectionCard>
      </div>

      {/* 4. Supply against demand */}
      <SectionCard
        title="Capability supply against open demand"
        subtitle="For each skill the open client demands require: people ready now (level 3+, the level matching treats as verified) and people working toward it."
        icon={Scale}
      >
        <div className="overflow-x-auto">
          <table className="data-table min-w-[720px]">
            <thead>
              <tr>
                <th>Skill</th>
                <th className="num">Open demands</th>
                <th className="num">People needed</th>
                <th className="num">Ready now</th>
                <th className="num">Developing</th>
                <th className="num">Balance</th>
                <th>Recommended action</th>
              </tr>
            </thead>
            <tbody>
              {overview.supplyDemand.map(r => (
                <tr key={r.skillName}>
                  <td style={{ color: "var(--text)", fontWeight: 600 }}>{r.skillName}</td>
                  <td className="num">{r.openDemands}</td>
                  <td className="num">{r.resourcesNeeded}</td>
                  <td className="num">{r.ready}</td>
                  <td className="num">{r.developing}</td>
                  <td className="num">
                    {r.balance >= 0
                      ? <Tag tone="ok"><CheckCircle2 className="h-3 w-3" aria-hidden="true" />+{r.balance}</Tag>
                      : <Tag tone="risk"><AlertTriangle className="h-3 w-3" aria-hidden="true" />short {-r.balance}</Tag>}
                  </td>
                  <td>{r.strategy}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="note mt-3">
          <Info className="h-3.5 w-3.5 mt-0.5 flex-none" aria-hidden="true" />
          Counted per skill, so one person can appear as ready for several skills. Shown: the
          eight skills with the largest shortfall.
        </p>
      </SectionCard>

      {/* 5. What closing the gaps would do, and the board briefing */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <SectionCard
          title="If every open gap closed"
          subtitle="Skill proficiency recomputed with each below-target skill at its target; other components held where they are."
          icon={Target}
        >
          <div className="grid grid-cols-2 gap-3">
            <StatTile label="Index today" value={projection.currentEri !== null ? `${projection.currentEri}%` : "–"} />
            <StatTile
              label="Projected"
              value={projection.projectedEri !== null ? `${projection.projectedEri}%` : "–"}
              hint={projectionGain !== null ? `${projectionGain >= 0 ? "+" : ""}${projectionGain} points` : undefined}
              tone="ok"
            />
          </div>
          <p className="note mt-4">
            <Info className="h-3.5 w-3.5 mt-0.5 flex-none" aria-hidden="true" />
            {projection.openGaps} open skill gaps across {projection.employeesWithGaps} employees.
          </p>
        </SectionCard>

        <SectionCard
          className="lg:col-span-2"
          title="Board briefing"
          subtitle="The Capability Analytics AI writes from the figures above, and says so where a component is not measured."
          icon={Sparkles}
          aside={
            <button
              id="exec-generate-analytics-btn"
              onClick={onGenerateAnalytics}
              disabled={isAnalyticsLoading}
              className="flex items-center gap-2 text-xs font-bold py-2 px-3.5 rounded-lg transition-all disabled:opacity-50 cursor-pointer"
              style={{ background: "var(--accent)", color: "var(--on-accent)" }}
            >
              {isAnalyticsLoading
                ? <><Compass className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> Drafting…</>
                : <><Cpu className="h-3.5 w-3.5" aria-hidden="true" /> Draft briefing</>}
            </button>
          }
        >
          {analyticsReport ? (<>
            <div className="rounded-xl p-4 text-[13px] leading-relaxed max-h-[320px] overflow-y-auto"
                 style={{ background: "var(--surface-2)", border: "1px solid var(--line)", color: "var(--text-dim)" }}>
              <Markdown>{analyticsReport}</Markdown>
            </div>
            <div className="mt-2"><VerificationNote verification={analyticsCheck} what="This report" id="analytics-verification" /></div></>
          ) : (
            <div className="rounded-xl p-8 text-center" style={{ background: "var(--surface-2)", border: "1px dashed var(--line)" }}>
              <Sparkles className="h-7 w-7 mx-auto mb-2" style={{ color: "var(--text-mute)" }} aria-hidden="true" />
              <p className="text-xs" style={{ color: "var(--text-mute)" }}>
                Select <strong>Draft briefing</strong> for a board-ready summary of readiness, risk and supply.
              </p>
            </div>
          )}
        </SectionCard>
      </div>
    </div>
  );
};
