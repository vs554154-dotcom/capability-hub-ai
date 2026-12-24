# CyBridge — Architecture

How the system is put together, and in particular how the Python backend handles a
request from the moment it arrives to the moment it answers. Everything here
describes the code as it is; where the code has a known weakness, the
[Known limitations](#15-known-limitations) section says so rather than this document
glossing over it.

---

## 1. System at a glance

CyBridge matches people to client project demand using evidence of what they can
actually do, then closes the gap with targeted learning. It runs as **one process**:
a Python/FastAPI server that answers the JSON API under `/api` and serves the built
React app for every other path, on a single origin.

```mermaid
flowchart LR
    B["Browser<br/>React 19 SPA"] -- "fetch /api/* + session cookie" --> P
    B -- "GET /, /assets/*" --> P
    subgraph P["Python process (Uvicorn)"]
        direction TB
        M["Middleware<br/>CORS → Session"] --> R["Routers<br/>HTTP only"]
        R --> G["Guards<br/>deps.py"]
        R --> S["Services<br/>business rules"]
        S --> RP["Repositories<br/>SQL + mapping"]
        RP --> D["database.py<br/>transactions"]
        S --> AI["ai.py"]
        M --> W["Static web root<br/>frontend/dist/"]
    end
    D --> DB[("SQLite<br/>capability-hub.db")]
    AI -- "HTTPS, server-side only" --> GEM["Gemini API"]
```

Three properties follow from that shape and are relied on throughout:

1. **The browser never holds a credential and never reaches the database or Gemini.**
   The Gemini key and the SQLite file live inside the process; the client only ever
   sees the JSON a route chose to return.
2. **Identity comes from the session cookie and nothing else.** A user id in a URL
   or request body names the *target* of an action, never the caller.
3. **No number on screen is invented.** Every metric is computed from stored records,
   or shown as not measured, or omitted. The landing page's product illustrations are
   labelled "Example" and use no real person's data.

---

## 2. Repository layout

| Path | What it is | Status |
|---|---|---|
| `frontend/src/` | React 19 + TypeScript single-page app | Live |
| `frontend/public/`, `frontend/index.html` | Static files and the page shell, copied into the build | Live |
| `frontend/assets/` | Source artwork for the brand images; not part of the build | Reference |
| `backend/app/` | Python/FastAPI backend — **the** backend | Live |
| `backend/seed/seed.json` | Seed data loaded into empty tables on first boot | Live |
| `backend/seed/demo_seed.json` | A larger, made-up company for demos, built from `backend/seed/source/` by `backend/scripts/build_demo_seed.py` | Live |
| `backend/seed/demo_journeys.json` | 41 demo people part-way from a client demand to a resume, built by `backend/scripts/build_demo_journeys.py` | Live |
| `backend/seed/skill_aliases.json` | Other names a job description may use for a skill; built by the same script | Live |
| `backend/seed/question_bank.json` | Three multiple-choice questions per catalogue skill, for assessments and knowledge checks | Live |
| `sample-data/job-descriptions/` | One job description per demo role, to paste or upload; built by the same script | Reference |
| `backend/tests/` | In-process test suite (pytest) | Live |
| `backend/scripts/` | Verification probes run against a live server | Live |
| `frontend/dist/` | Built frontend — the **public web root** | Build output |
| `private/` | Files served only through gated endpoints, never statically | Live |
| `scripts/dev-python.cmd`, `setup.sh` | Windows dev launcher for the backend; one-time local setup | Tooling |
| `frontend/vite.config.ts`, `frontend/package.json` | Frontend build, and the dev server that proxies `/api` to the backend | Tooling |
| `Dockerfile`, `DEPLOY.md` | Container image and deployment guide | Deployment |
| `docs/DEMO_SCRIPT.md` | The presenter's script, printed version of the one in the Demo panel | Docs |
| `AGENTS.md` | Rules for AI coding agents working in this repo | Docs |

There is one backend. A Node/Express server that once lived alongside it was
removed on 2026-10-21; `AGENTS.md` records the decision. Node now only builds the
frontend.

---

## 3. Backend layers

The backend is split into layers with a single direction of dependency. Each layer
may call the one below it and never the one above.

```
backend/app/
├── main.py            assembly: middleware, error handlers, routers, static serving
├── routers/           HTTP layer — one module per area
│   ├── auth.py          sign-in, session, password
│   ├── core.py          directory, catalogue, team, workforce metrics, source archive
│   ├── capability.py    capability score, evidence, certifications, learning plans, reminders
│   ├── demand.py        project demands, matching, handoff, client resume
│   ├── agents.py        AI copilots, SkillGap assessments, post-training assessment
│   ├── workflow.py      the Workflow page: cases, their stages, agent runs
│   └── demo.py          the presenter's tools (this computer only)
├── deps.py            request dependencies: JSON body + authorization guards
├── services/          business rules — no HTTP, no SQL
│   ├── capability.py    Skill/Will/CRS scoring, team roll-up, evidence workflow
│   ├── certifications.py  certifications: recorded, verified, valid until, certification health
│   ├── deployment.py    the client's decision, time to readiness and time to deployment
│   ├── interviews.py    the client interview: recorded as the client told it, an e-mail read into the form, the pass rate
│   ├── matching.py      which skill a name means, whether a person meets it, its courses
│   ├── talent.py        matching engine, handoff, shortlist, resume eligibility
│   ├── questions.py     the question bank
│   ├── skillgap.py      Level-1 assessments: built, answered, scored and stored
│   ├── journey.py       one person's project, assessment, gaps and plan, for every agent
│   ├── learning.py      tracks built from gaps, knowledge checks, deadlines, tracker
│   ├── copilot.py       the four AI personas and their deterministic fallbacks
│   ├── copilot_tools.py  the tools the chat copilots may call, each scoped to what the asker may see
│   ├── shapes.py        the shapes (Pydantic) the agents ask the model to answer in
│   ├── orchestrator.py  the order of the flow, every agent run recorded, the cases
│   ├── jobs.py          AI actions in the background: queued, under way, stopped, answered
│   ├── instances.py     this server process, and settling the work of one that stopped
│   ├── flow.py          the case flow as a LangGraph graph: stages, hard stop, steps taken by itself
│   ├── verifier.py      rule checks on each agent's output before it is kept or used
│   ├── access.py        sign-in codes
│   └── analytics.py     organisation-wide metrics and the deployment pipeline
├── repositories/      data access — SQL and row mapping only, one per aggregate
│   ├── users.py  catalog.py  user_skills.py  evidence.py  learning.py
│   ├── demands.py  reminders.py  assessments.py  skillgap.py  sessions.py
│   ├── sign_in_codes.py  agent_runs.py  certifications.py  client_decisions.py  client_interviews.py
│   ├── agent_jobs.py  case_steps.py  server_instances.py
│   └── _common.py       clock, id generation, JSON-shape helpers
├── database.py        connections, transactions, startup (migrate, then seed)
├── seed_data.py       the rows a database starts with, and loading the demo data
├── migrations.py      versioned schema migrations
├── schema_sql.py      the frozen version-1 baseline: DDL for all 12 tables
├── errors.py          domain errors (NotFound, Invalid)
├── ai.py              Gemini through LangChain: free text, fixed shapes, tools
├── tracing.py         Langfuse: each agent run as a trace, names hidden, the verdict as scores
├── security.py        bcrypt hashing
├── ratelimit.py       sign-in throttling
├── config.py          every environment variable, read once at import
└── numeric.py         js_round — half-up rounding
```

What each layer is allowed to do:

| Layer | Owns | Must not |
|---|---|---|
| **Routers** | Choosing the guard, validating input presence/shape, calling one service, choosing the status code | Run SQL, compute a score, call Gemini |
| **Guards** (`deps.py`) | Deciding whether the signed-in user may act on the request's target | Contain business rules |
| **Services** | Business rules, formulas, AI prompts, and the transaction boundary for any write that touches more than one row | Know about requests, sessions or status codes — they raise `DomainError` instead |
| **Repositories** | One SQL statement per function, and mapping rows to the JSON shape the client expects | Make decisions, or call each other |
| **database.py** | Opening connections, transactions, building the schema | Know what any table means |

The rule that keeps this honest is the transaction boundary: a repository function
writes one thing; a service decides which writes belong together and wraps them in
`transaction()` so they commit or roll back as one.

---

## 4. The life of a request

Here is what happens to `POST /api/validation` — a manager approving an employee's
evidence — from arrival to response. Every other route follows the same path.

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant C as CORSMiddleware
    participant S as SessionMiddleware
    participant D as Dependencies (deps.py)
    participant H as Handler (routers/capability.py)
    participant SV as Service (services/capability.py)
    participant RP as Repositories
    participant DB as SQLite

    B->>C: POST /api/validation + cookie chub_sid
    C->>S: origin checked
    S->>D: cookie verified → request.session = {"sid": "…"}
    D->>D: json_body: parse JSON once (on the event loop)
    D->>RP: session row live (not ended, not expired)? → user_2
    D->>RP: require_role: role in {manager, ld, leadership}?
    D->>H: guard returns the session user
    Note over H: threadpool from here on
    H->>H: required fields present? verdict ∈ {approved, revision_requested}?
    H->>RP: load the evidence → 404 if absent
    H->>D: ensure_may_access(user_2, evidence.userId) → 403 if not their report
    H->>SV: review_evidence(id, reviewer = session user, verdict, comment)
    SV->>DB: BEGIN (transaction)
    SV->>RP: record verdict
    SV->>RP: approved → skill level +1 (max 5), "validated"
    SV->>DB: COMMIT (or ROLLBACK if anything raised)
    SV-->>H: updated evidence
    H-->>B: 200 {"success": true, "evidence": {...}}
```

Step by step:

1. **CORS** is the outermost layer. Starlette wraps middleware in reverse order of
   registration, so `CORSMiddleware`, registered last, runs first. It only matters
   for a frontend served from a different origin in development; in production the
   app and API share one origin.
2. **Session.** `SessionMiddleware` reads the `chub_sid` cookie, verifies its
   signature against `SESSION_SECRET`, and exposes the payload as `request.session`.
   The only thing stored in it is `sid`, a random session id.
3. **Body.** `deps.json_body` parses the JSON body once and caches it on the request.
   An empty, malformed, or non-object body becomes `{}`, which the handler's field
   checks then reject with the same 400 as a missing field.
4. **Guard.** The route's guard looks the session id up in the `sessions` table,
   loads its user, and checks role or ownership (section 7). A missing, ended or
   expired session is 401; insufficient rights are 403.
5. **Handler.** Runs in FastAPI's threadpool (section 5). It validates what the
   guard cannot know about, such as a verdict value or a record's owner, then calls
   exactly one service.
6. **Service and transaction.** The service opens `transaction()`, calls
   repositories, and the whole unit commits at the end, or rolls back if anything
   raised.
7. **Response.** Whatever the handler returns is serialised to JSON. Errors from any
   layer leave as `{"error": message}` (section 10).

---

## 5. Concurrency model

**Every route handler is a plain `def`, never `async def`.** That choice is
load-bearing.

SQLite access and Gemini calls are blocking. FastAPI runs an `async def` handler
directly on the event loop, so a blocking call inside one freezes the entire server
for as long as the call takes. A 40-second Gemini response would stall every other
user, the health check included. A plain `def` handler runs on a worker thread from
FastAPI's threadpool instead, and the event loop keeps serving everyone else.

The one `async` dependency is `json_body`, because reading the request body is
itself asynchronous. It runs on the loop, finishes quickly, and hands the parsed
dict to synchronous code.

`backend/tests/test_concurrency.py` pins this down: it simulates a 1.5-second AI
call and requires a health check sent during it to return promptly. With the
handler changed back to `async def`, the test fails.

---

## 6. Data layer

### Transactions (`database.py`)

All database access goes through one context manager:

```python
with transaction() as conn:   # one connection, committed once at the end
    ...
```

- **Atomic.** It commits when the block exits normally and rolls back if anything
  inside raises.
- **Re-entrant.** The open connection is kept in a thread-local. A repository
  function called inside a service's `transaction()` block joins it rather than
  opening its own, so a service can compose several repository calls into one unit.
- **Thread-safe by construction.** One request runs on one worker thread, so its
  transaction can never leak into another request.
- **Connection settings.** WAL journal mode, foreign keys enforced, and a 10-second
  busy timeout so that concurrent writers wait for each other instead of failing.

Writes that must be atomic, and are:

| Operation | Rows written together |
|---|---|
| Submit evidence | evidence row + skill status → `practicing` |
| Review evidence | verdict + skill level/status |
| Change target role | user's role + one skill row per requirement |
| Assign a learning track | delete old plan + insert every new step |
| Handoff to SkillGap | skill baselines + escalation reminder |

### Schema and migrations

The backend owns its schema, and changes to it are **versioned migrations**
(`migrations.py`). The version is SQLite's built-in `PRAGMA user_version`. At startup,
`database.init_database()` applies every migration newer than the database, then
seeds empty tables. It runs from the application's lifespan hook, and lazily from the
first `transaction()` for code that runs without the app, such as tests and scripts.

How a migration runs:

- **All or nothing.** Each migration runs in its own `BEGIN IMMEDIATE` transaction
  that also records the new version, so a database can never claim a version whose
  changes it lacks. A migration that fails part-way leaves the database exactly as
  it was.
- **Safe under concurrent starts.** The version is re-read once the write lock is
  held, so two processes starting together cannot both apply the same migration.
- **Referentially safe.** A migration that would *introduce* a foreign-key violation
  is rolled back. Violations already present in the data do not block startup.
- **Never run backwards.** A database newer than the code (migrated by a later
  release, then rolled back) is refused at startup, with the reason, instead of being
  read with the wrong schema.

**Migration 1 is the baseline.** It brings any database to the schema in
`schema_sql.py`: it creates missing tables, then adds every missing column with the
type and default the baseline declares. That one rule covers every historical
shape: an empty file, a database this backend built, and a database built by any
version of the Node server, which added 20 columns over time with `ALTER TABLE`.
Existing rows are kept, and new columns take their defaults.

To change the schema, **append a migration with the next version number**. Never edit
`schema_sql.py`. It is the frozen baseline, and editing it would give new databases
a schema that existing ones never receive, because migration 1 never runs twice. A
test fingerprints the file and fails if it changes.

| Version | Change |
|---|---|
| 1 | Baseline: the 12 tables in `schema_sql.py`, and any column an older database lacks |
| 2 | `sessions` table, for sessions the server can end (section 7) |
| 3 | `rate_limits` table, so sign-in throttling is shared by every worker (section 7) |
| 4 | `eri_snapshots` table, one Enterprise Readiness Index reading per day (section 8) |
| 5 | Data: corrects one seeded job title ("Senior Senior Software Engineer"), only where it is still that exact value |
| 6 | `skillgap_assessments` table: Level-1 assessments and the scores the server gave them (section 8) |
| 7 | `sign_in_codes` table: one-time codes that open an account or replace a password (section 7) |
| 8 | `agent_runs` table: every agent run the orchestrator started (section 8) |
| 9 | `agent_runs.verdict` and `agent_runs.checks`: the verifier's verdict on each run and every check it made (section 8) |
| 10 | `case_steps` table: the steps the orchestrator takes by itself, each claimed once (section 8) |
| 11 | `agent_jobs` table: AI actions people started, done in the background (section 8) |
| 12 | `agent_runs.reviewedBy`, `reviewedAt`, `reviewNote`: who checked an output marked needs review (the hard stop, section 8) |
| 13 | `certifications` table: what people hold, until when, and who verified it (section 8) |
| 14 | `client_decisions` table: the client's decision on a case, once it has the resume (section 8) |
| 15 | `agent_runs.traceId`, `traceObservationId`: where a run is in Langfuse, when tracing is on (section 8) |
| 16 | `skill_baselines.firstCapturedAt`: the day of the first handoff, which the two times count from (section 7) |
| 17 | `client_interviews` table: the client interview on a case, as the client told it (section 8) |
| 18 | `server_instances` table, `agent_jobs.instanceId`, `case_steps.instanceId`: which server process took on background work, so a restart settles it (section 8) |

### Seed data

`seed/seed.json` holds 306 rows: the base people, skills and demands. `seed/demo_seed.json`
adds a made-up company for demos: 381 employees and 35 managers in 11 practices, 166
technologies, 75 job roles and 34 client demands with full job descriptions, and 257
certifications held by 185 people (real certification names, from `seed/source/certifications.txt`):
most verified, some expired or expiring within 90 days, some waiting for a manager, a few
turned down, and one waiting for every manager whose people hold any. Every opening
ranks at least six people who meet two in five of its skills, from close to ready down to
needing training (`tests/test_demo_data.py` checks each demand and job description). Dates in it
are relative to the day it is loaded, so its interviews are ahead. A database that starts
from nothing gets both, unless `SEED_DEMO_DATA=false`; one that already has people gets the
demo rows only from `backend/scripts/load_demo_data.py`, which backs the database up, adds
what is missing and never changes a row that is there.

`seed/demo_journeys.json` takes 41 of those people part-way from a demand to a resume, so
every stage of the pipeline has someone in it. Nothing in it is written by hand: the build
script walks each person through the application's own services (handoff, Level-1
assessment, track, knowledge checks, evidence, sign-off) on a throwaway database with a
moving clock and no model, and keeps the rows those services stored. A new database gets
them with the demo company, unless `SEED_DEMO_JOURNEYS=false`. An existing one gets them
from `load_demo_data.py --journeys`, which replaces the plan and levels only of demo people
nobody has worked with, and dates their projects from the same day.

On startup, each table that is **still empty** is
seeded, under the write lock so concurrent starts cannot both fill it; a table with
rows is never touched. A fresh deployment therefore builds itself, and a running one
keeps its data across restarts. Password hashes are
deliberately absent from the seed: an account opens with a one-time sign-in code
(section 7).

### The JSON contract

Repositories map rows to exactly the shape the React client was built against.
`_common.py` encodes those conventions:

- **Timestamps** are UTC with millisecond precision and a `Z` suffix:
  `2026-08-27T10:00:00.000Z`.
- **Optional fields** are omitted when empty, not sent as `null` (`compact`).
- **Whole-number REAL columns** are sent as integers: `8`, not `8.0` (`js_number`).
- **Percentages** round half-up via `numeric.js_round`. Python's built-in `round()`
  uses banker's rounding, which turns 62.5 into 62 instead of 63.

### Tables

```mermaid
erDiagram
    users ||--o{ user_skills : holds
    users ||--o{ evidences : submits
    users ||--o{ learning_plans : follows
    users ||--o{ reminders : receives
    users ||--o{ skill_baselines : "baselined at handoff"
    users ||--o{ post_assessments : "assessed in"
    users ||--o{ skillgap_assessments : "takes"
    users }o--|| target_roles : targets
    users }o--o| users : "managerId"
    users ||--o{ sessions : "signed in as"
    users ||--o{ sign_in_codes : "opened with"
    users ||--o{ agent_runs : "run about"
    users ||--o{ case_steps : "moved on"
    target_roles ||--o{ target_role_skills : requires
    skills ||--o{ target_role_skills : "required by"
    skills ||--o{ user_skills : "levelled in"
    skills ||--o{ courses : "taught by"
    project_demands ||--o{ skill_baselines : "measured against"
    project_demands ||--o{ post_assessments : "readiness for"
    project_demands ||--o{ learning_plans : "demandId"
```

| Table | Holds |
|---|---|
| `users` | Everyone: employees, managers, L&D, leadership. `managerId` is the reporting line that authorization relies on. `passwordHash` is never mapped into any response. |
| `skills`, `target_roles`, `target_role_skills` | The skills catalogue and what each target role requires (minimum level per skill). |
| `user_skills` | Each person's current and target level per skill, with a status (`not_started` → `learning` → `practicing` → `validated`). |
| `evidences` | Workplace proof a person submits for a skill, and a manager's verdict on it. |
| `learning_plans` | The ordered steps of a learning track, with progress, quiz score and time spent. `demandId` + `purpose = project_hiring` tie a track to a client demand. |
| `courses` | The course catalogue the copilots recommend from. |
| `reminders` | Nudges, check-ins, campaign notices, project-handoff escalations and escalations to L&D, shown in the employee's inbox on My readiness. The types `escalation`, `campaign` and `ld_escalation` are written only by the server; `POST /api/reminders` refuses them, so they cannot be forged. |
| `project_demands` | Open client requisitions: required skills, experience band, interview date. |
| `skill_baselines` | Levels captured at handoff, the "before" that growth is measured against. Covers every skill the demand requires, also ones the person has no record of yet (at the level a new record starts at). A repeat handoff, or a learning track for the project, moves `capturedAt` (the project captured last is the person's active one), never the level. `firstCapturedAt` is written with the row and never moves: the two signature times count from it. Added by migration 16, which filled it for existing rows from the case's first successful handoff or project-track run. |
| `sessions` | Sign-in sessions: who, when it expires, and whether it was ended (section 7). Added by migration 2. |
| `sign_in_codes` | One-time sign-in codes as SHA-256 digests: whose, who made it, when it runs out and when it was used (section 7). Added by migration 7. |
| `agent_runs` | Every agent run: which agent, about whom and which project, who started it, succeeded / refused / failed / cancelled (stopped by the person), model answers asked for and got, whether it fell back, a set-aside rule's reason, a short summary of input and output, and the verifier's verdict and checks; for an output marked needs review, who checked it, when and what they found; where it is in Langfuse, when tracing was on. Added by migrations 8, 9, 12 and 15. |
| `case_steps` | The steps the orchestrator took by itself on a case, one row per step and moment, so none is taken twice: running, done or failed, with attempts, and the server process taking it (`instanceId`, migration 18). Added by migration 10. |
| `agent_jobs` | AI actions people started in the background: which action, who started it, about whom, queued / running / succeeded / failed, what it is doing now, and its answer or refusal (with the status the request would have had). Read only by the person who started it; deleted after a day. The server process that took it on (`instanceId`, migration 18). Added by migration 11. |
| `server_instances` | Each server process running on the database, and when it last said it was alive (`beatAt`, every `INSTANCE_BEAT_SECONDS`), so the work of one that stopped is settled (section 8). A row goes when its process stops cleanly, or a quarter of an hour after its last beat. Added by migration 18. |
| `rate_limits` | Sign-in attempts per client address in the current 15-minute window. Added by migration 3. |
| `eri_snapshots` | One Enterprise Readiness Index reading per day, with the share of its weight measured. Added by migration 4. |
| `post_assessments` | Post-training GROW assessments and a manager's sign-off. Each belongs to the demand the person was handed off to. |
| `skillgap_assessments` | Level-1 assessments: the questions with their answer key, the answers, the evaluations and the result. Added by migration 6. |
| `client_interviews` | The client interview on a case, as the client told a manager (the client does not use the app): `passed` or `not_passed`, the day it was held (`heldOn`), what the client said (needed when not passed), the skills the client found weak, the run that read the client's e-mail into the form if one did (`readRunId`; the e-mail itself is not kept), who recorded it and when. One per person and project, never changed. Added by migration 17; the sample journeys fill it. |
| `client_decisions` | The client's decision on a case: `started` on the project (with `startedOn`, the day) or `not_selected` (with a note of what the client said); who recorded it and when. One per person and project. Added by migration 14; the sample journeys fill it. |
| `certifications` | Certifications a person holds: name, issuer, the skill it proves, credential ID and link, date issued and expiry date (none if it does not expire); pending, verified or rejected, with who reviewed it, when and their note. Added by migration 13; filled after the baseline tables when seeding (`seed_data.LATER_TABLES`). |

---

## 7. Authentication and authorization

### Sessions

A session is a **row in the `sessions` table**; the cookie only names it. Signing
in inserts a row with a random 256-bit id (`secrets.token_urlsafe(32)`) and an
expiry 8 hours out. Starlette's `SessionMiddleware` then serialises `{"sid": ...}`,
signs it with `SESSION_SECRET`, and sets it as `chub_sid` (HttpOnly, 8-hour
lifetime).

On every request `deps.get_session_user` accepts the cookie only if its row exists,
has not been ended, and has not expired. Because the server holds that state, it can
end a session, and every copy of the cookie stops working with it:

| Event | Sessions ended |
|---|---|
| Sign out | This one |
| Sign in again from the same browser | The one that browser had |
| Change password | Every other session of that user; the one making the change stays |

A cookie signed in the earlier `{"userId": ...}` format still verifies, but names no
session, so it signs no one in; those users sign in once more. Rows that ended or
expired more than a day ago are deleted at each sign-in. Sessions live in the shared
database, so they survive restarts and work across processes.

The cookie's `SameSite` and `Secure` flags come from configuration:

| Deployment | SameSite | Secure | Why |
|---|---|---|---|
| Plain HTTP (local) | `lax` | no | Browsers reject `Secure` cookies over HTTP |
| HTTPS (default) | `none` | yes | Survives being embedded in a cross-site iframe |
| `COOKIE_SAMESITE=lax` on HTTPS | `lax` | yes | Stricter; right for a standalone deployment |

### Signing in (`routers/auth.py`)

```mermaid
flowchart TD
    A["POST /api/auth/login"] --> RL{"Rate limit<br/>30 / 15 min / IP"}
    RL -- exceeded --> E429["429"]
    RL -- ok --> R{"Resolve identifier<br/>id · email · exact full name"}
    R -- none --> E404["404"]
    R -- user --> C{"Sign-in code given?"}
    C -- yes --> CV{"Unused, unexpired,<br/>made for this account?"}
    CV -- no --> E401C["401"]
    CV -- yes --> SET["Use it once; store the new bcrypt hash;<br/>end every other session"] --> OK
    C -- no --> H{"Password already set?"}
    H -- yes --> V{"bcrypt verify"}
    V -- wrong --> E401["401"]
    V -- right --> OK["new session row; cookie = its id → 200"]
    H -- no --> DM{"DEMO_MODE?"}
    DM -- yes --> OK
    DM -- no --> E403["403: not opened yet - ask for a sign-in code"]
```

- **The rate limit runs before any credential is examined**, so an attacker is
  refused even on the attempt where they would have guessed right. Its counters
  live in the `rate_limits` table, so every worker shares one count, and each
  attempt is counted in a single write transaction, so concurrent attempts cannot
  slip under the limit. A refusal is a 429 with `Retry-After`.
- **An account opens with a one-time sign-in code** (`services/access.py`). A password
  sent for an account that has none is not stored: whoever signed in first used to
  become the owner. A code is 12 characters from 32 (about 60 bits), works once, runs
  out after 7 days, and only its SHA-256 digest is kept; a new code for someone voids
  their unused one. The same code replaces a forgotten password, and using it ends the
  account's other sessions. New passwords have at least 8 characters.
- **Who may create a code for whom:** a manager for their direct reports, L&D for
  employees and managers, Leadership for anyone - never for oneself, never for a role
  above one's own, because a code lets whoever holds it into that account. The first
  account of a new installation is opened with `backend/scripts/sign_in_code.py`, run
  on the server itself. Codes are made and shown once in the app (Team board for a
  manager, L&D insights for L&D and leaders); `GET /api/auth/account/{id}` says whether
  an account is open and whether a code is waiting, never the code.
- **Identifiers match exactly.** A name must match a person's full name; it is not a
  substring search, so a code or a password is always tried against the person named.
- **bcrypt, cost factor 10.** Hashes written by the former Node server's
  `bcryptjs` use the same format and still verify.
- **`DEMO_MODE`** accepts a bare user id with no password. It is a full
  authentication bypass and is off unless explicitly enabled.
- `/api/auth/change-password` requires the current password whenever one is set, so
  a hijacked session cannot lock the owner out, and it ends the user's other
  sessions, so changing the password also signs out whoever else holds one.

### The authorization rule

One rule, `deps.may_access(actor, target)`, decides whether a person may act on
another person's data:

> **You may act on yourself. A manager may act on their direct reports. L&D and
> Leadership may act on anyone.**

Every guard and every list endpoint is an application of that rule:

| Guard | Used when the target is… |
|---|---|
| `require_auth` | anyone signed in, with no specific target |
| `require_role(...)` | defined by role, e.g. manager-or-above |
| `require_self_manager_or_elevated("id")` | the user id in the URL path |
| `require_self_or_elevated_body` | the `userId` in the JSON body (absent = yourself) |
| `require_learning_step_owner` | the owner of a learning step, looked up from the database |
| `ensure_may_access(...)` (in handlers) | known only after loading a record, e.g. the owner of a piece of evidence |
| `visible_user_ids(...)` | a list: limits rows to what the single-record rule allows |

The last row matters most for lists. A list endpoint must never show more than the
single-record endpoints would. A manager's evidence queue, reminders and learning
tracker contain only their own team; L&D and Leadership see everyone.

**One deliberate exception: talent sourcing is organisation-wide.** Matching
candidates to a client demand, handing them off for upskilling, checking resume
eligibility and generating a client resume all draw from the whole bench, because
staffing a project is not limited to one manager's team. Coaching and assessment
are not: insights, post-training assessments and their sign-off stay within the
reporting line. A client resume still needs a signed-off assessment, so it cannot be
produced for someone no authorised manager has assessed.

### Route map

Every API route and its guard, read from the running application's dependency
graph:

| Method | Route | Guard |
|---|---|---|
| GET | `/api/health` | public |
| GET | `/api/directory/summary` | public — a profile count only |
| POST | `/api/auth/login`, `/logout` · GET `/api/auth/me` | public (session checked inline) |
| POST | `/api/auth/change-password` | session checked inline |
| GET | `/api/auth/account/{id}` · POST `/api/auth/account/{id}/sign-in-code` | manager-or-above + the code rule above (a manager: their team; L&D: below L&D; Leadership: anyone; never oneself) |
| GET | `/api/skills`, `/api/roles`, `/api/courses`, `/api/users` | `require_auth` |
| GET | `/api/project-demand/list` | `require_auth` |
| GET | `/api/evidence`, `/api/certifications`, `/api/reminders` | `require_auth` + scoped to `visible_user_ids` |
| POST | `/api/ai/orchestrator` (the copilot chat; the name is older than `services/orchestrator.py`) | `require_auth` + `ensure_may_access` on the subject |
| GET | `/api/workflow/cases`, `/api/workflow/agents` | manager-or-above; a manager sees their team's cases, and runs about their team or started by them |
| GET | `/api/jobs`, `/api/jobs/{id}` · POST `/api/jobs/{id}/cancel` | `require_auth`; a job is read or stopped only by the person who started it (404 for anyone else) |
| GET | `/api/workflow/cases/{userId}/{demandId}` | manager-or-above + `ensure_may_access` on the person |
| POST | `/api/workflow/runs/{id}/review` | manager-or-above + `ensure_may_access` on the person the output is about (never one's own case) |
| GET | `/api/workflow/flow` | manager-or-above: the case graph's stages, paths and steps |
| POST | `/api/workflow/cases/{userId}/{demandId}/interview/read` | manager-or-above + `ensure_may_access` on the person (never one's own case): reads a pasted e-mail into the form, keeps nothing but the run; may run in the background |
| POST | `/api/workflow/cases/{userId}/{demandId}/interview` | manager-or-above + `ensure_may_access` on the person (never one's own case); the orchestrator's order rule |
| POST | `/api/workflow/cases/{userId}/{demandId}/decision` | manager-or-above + `ensure_may_access` on the person (never one's own case); the orchestrator's order rule |
| GET | `/api/manager/post-assessment/pending/{employeeId}` | manager-or-above + `ensure_may_access` |
| POST | `/api/agent/generate-jd-assessment`, `/assessment-answer`, `/evaluate-interview-answer`, `/evaluate-interview-answers`, `/complete-skillgap-assessment` | `require_auth`; an assessment is answered only by the person it was made for |
| GET | `/api/users/{id}`, `/capability`, `/learning-plan`, `/shortlist`, `/skillgap-assessment` | `require_self_manager_or_elevated` |
| POST | `/api/users/{id}/target-role` | `require_self_manager_or_elevated` |
| POST | `/api/evidence`, `/api/certifications`, `/api/reminders`, `/api/learning-plan/deadline` | `require_self_or_elevated_body` |
| POST | `/api/learning-plan/step` | `require_learning_step_owner` |
| GET | `/api/learning-plan/step/{stepId}/quiz` | `require_auth` + `ensure_may_access` on the owner |
| POST | `/api/learning-plan/step/{stepId}/quiz` | `require_auth`, the step's owner only |
| GET | `/api/manager/{id}/team` | manager-or-above; a manager only their own id |
| GET | `/api/learning-tracker/resources`, `/api/analytics/workforce`, `/api/analytics/eri`, `/api/analytics/leadership`, `/api/analytics/ld` | manager-or-above (tracker scoped) |
| POST | `/api/analytics/campaign` | L&D or leadership: it reminds employees across the organisation |
| POST | `/api/validation`, `/api/learning-plan/suggest`, `/api/learning-plan/assign` | manager-or-above + `ensure_may_access` |
| POST | `/api/certifications/{id}/review` | manager-or-above + `ensure_may_access` on the holder; never one's own; recorded under the signed-in reviewer |
| POST | `/api/manager/insight`, `/post-assessment`, `/post-assessment/{id}/signoff`, `/escalate` | manager-or-above + `ensure_may_access` |
| POST | `/api/project-demand/create`, `/match`, `/parse-jd`, `/handoff-skillgap`, `/handoff-skillgap-many`, `/generate-client-resume` | manager-or-above (organisation-wide) |
| GET | `/api/project-demand/{demandId}/resume-eligibility/{employeeId}` | manager-or-above (organisation-wide) |
| GET | `/api/download-app-zip` | Leadership only |
| GET | `/api/demo` · POST `/api/demo/switch` | `demo_tools` (below) + `require_auth`; a switch goes only to the presenter's cast |
| POST | `/api/demo/reset`, `/api/demo/starting-point` | `demo_tools` + manager-or-above, and `confirm: true` |

**The demo tools** (`routers/demo.py`) are for a presenter's own computer. `demo_tools`
answers 404 unless `DEMO_TOOLS=true`, the connection comes from a loopback address, no
forwarding header is present, and the `Host` and `Origin` (when sent) are loopback too, so
neither the network, a proxy, a rebound name nor another site's page can reach them. A
switch needs a live session, replaces it with a new one and ends the old, and goes only to
the people `demo_journeys.json` names; a user id alone still signs nobody in. A reset backs
the database up, then puts back the saved starting point (`backups/demo-starting-point.db`)
or, without one, the sample data as a new database would get it today. It keeps sessions,
sign-in counters, sign-in codes, the daily readiness readings and the passwords people
have set, and
changes nothing if any reference would break (`snapshot.py`).

---

## 8. Business rules (`services/`)

Every score is a transparent function of stored records, defined in exactly one
place.

| Metric | Formula | Where |
|---|---|---|
| **Skill** (matrix Y axis) | average level ÷ 5 × 100, + 5 per approved evidence, capped at 100 | `capability.skill_score` |
| **Will** (matrix X axis) | 40% learning follow-through + 30% evidence initiative + 20% goal progress + 10% goal commitment | `capability.compute_motivation_scores` |
| **Engagement** | completed plan steps ÷ total steps | same |
| **Capability Readiness Score** | per-skill current ÷ target (capped 100), averaged over the skills that have a target; × 0.85 + up to 15 for approved evidence; not measured when no skill has a target | `capability.capability_report` |
| **Risk** | High at 4+ skills below target, Medium at 2–3 | `capability.team_rollup` |
| **Requirement met** | held at level 3+, or listed as a primary skill, or named by the title or role; names match as whole words | `matching.requirement_status` |
| **Level-1 result** | multiple choice 40% + spoken 60%, or 30 / 40 / 30 with a practical; over the parts taken, unanswered questions in a part count as 0, provisional grades are not counted | `skillgap.finish` |
| **Speaking pace** | a spoken answer's words a minute: the words the browser heard after the first, over the seconds from the first word heard to the last, added up over each recording (typed words and the time between recordings are not in it); under 100 slow, over 170 fast, the rule kept with each pace; under 20 words or 10 seconds too short to measure, over 350 a broken measure and dropped. The result's pace is all the spoken words over all their seconds. Kept beside the grade: the model is not told it, and it changes no score | `speaking_pace` |
| **Knowledge check** | right answers ÷ questions asked; a pass completes the step | `learning.submit_quiz` |
| **Project readiness** | share of a demand's required skills met, now against the handoff baseline | `talent.project_readiness` |
| **Match** | 45% technical + 20% domain + 15% experience + 20% capability readiness, capped at 99; below 80 needs upskilling. Technical is the weighted share of required skills met: a general skill (`matching.GENERAL_SKILLS`, such as Git or SQL) counts half unless the opening is named after it | `talent.match_candidates` |
| **Resume eligibility** | project-hiring track complete **and** assessment signed off as cleared **and** at least one skill above its handoff baseline | `talent.resume_eligibility` |
| **Time to readiness** | calendar days from the handoff (its first saved levels, `firstCapturedAt`, which a later handoff or track does not move) to the manager's sign-off as cleared; per case, and the median, fastest and slowest over the cases cleared | `deployment.times`, `deployment.summary` |
| **Time to deployment** | calendar days from the handoff to the day the person started on the client's project, as recorded with the client's decision; a case not selected has none | `deployment.times`, `deployment.summary` |
| **Client interview pass rate** | interviews recorded as passed ÷ interviews recorded; not measured with none. The client resumes with no interview recorded are counted beside it, so missing entries show | `interviews.summary` |
| **Enterprise Readiness Index** | weighted mean of the eight `AGENTS.md` components, over the **measured** ones only (see below) | `analytics.readiness_index` |
| **Readiness by department** (L&D heatmap) | per skill and department: the employees working toward the skill, average of current ÷ target level (capped at 1) | `analytics.ld_overview` |
| **Campaign** | one reminder to every employee below target on the chosen skill, stating their own current and target level | `analytics.launch_campaign` |
| **Escalation to L&D** | a reminder written by the server from the signed-in manager and the employee's stored gap count; listed on the L&D page | `analytics.escalate_to_ld` |
| **Supply against demand** | per skill named by an open demand: ready = employees at level 3+ (the level matching treats as verified), developing = below 3, with a target of 3+ or the skill on their learning plan | `analytics.leadership_overview` |
| **Workforce risks** | the eight of the analytics specification, each act now, watch, clear or not measured, with how it is measured. Over the skills that matter now (named by an open demand, or required by a target role someone works toward): **single-point** = held at level 3+ by one or two employees (act if an open demand needs it); **concentration** = three holders or more, all reporting to one manager. **Certification expiry** = verified ones within 30 days (act) or 90 (watch), or expired. **Demand ahead of supply** = fewer ready than needed (act where the people developing cannot cover it). **Client rejection** = a resume ready to send, no answer yet, for someone meeting under 80% of the project (act), or interviews not passed (watch). **Attrition**, by its closest signal: skill 60+ and will under 60 (act if one holds a single-point skill). **Succession** = target roles named architect, manager, lead, head, principal or director with nobody meeting all their skills (act) or one (watch). **Bench** time is not recorded: not measured. Counts, skills, departments and projects only, never a name | `risks.workforce_risks` |
| **Return on learning** (L&D page) | the ten value metrics of the analytics specification, each measured, partly measured or not measured, with how. **Learning investment** = minutes people recorded on learning steps ÷ people with a plan (partly: spend is not recorded). Over the cases given a learning track for their project: **readiness improvement** = share of the project's requirements met now − at handoff, averaged over complete tracks; **tracks that closed a gap** = those meeting a requirement now that they did not at handoff; **deployment success** = client interviews passed ÷ recorded; **learning to deployment** = days from the track's last step to the start day, the median. **Time to close a skill gap** = days from a Level-1 assessment naming the skill (or a client interview finding it weak) to the first approval of proof of it after that, the median. **Bench utilisation, internal mobility, revenue enabled and the ROI ratio** need records not kept (bench days, outside hires, contract values, costs): not measured, each with the record that would measure it. No names | `learning_return.learning_return`, `analytics.learning_value` |
| **Readiness forecast** | a case under way is expected ready on its handoff day + the median time to readiness of the cleared cases (none with fewer than 3); past that day and not cleared, behind the usual pace. Per open demand with people handed off: ready (cleared or started), expected by the client interview, behind pace; covered, on track, at risk (with how many more to hand off) or the interview date passed. A case not selected fills nothing | `forecast.readiness_forecast` |

### The orchestrator (`services/orchestrator.py`)

The orchestrator decides what may happen next on a person's way from a client project to
a client resume, starts each agent, and records every run. Routers call it for every agent
action (handoff, assessment, answer grading, result, track draft and track, post-training
check, sign-off, resume, the client's decision, the copilots); it calls the services that do the work.

**A case** is one person and one project, opened by the handoff. Its stage is not stored:
`journey.case_progress` reads it from what the agents stored, and the Workflow page, the
rules below and `analytics.deployment_pipeline` all use that one reading.

**The case graph** (`services/flow.py`, LangGraph). The flow is one compiled `StateGraph`
(`orchestrator.CASE_GRAPH`), with a node for each stage and three of its own:

```mermaid
flowchart LR
    read --> handed_off --> assessed --> learning --> trained
    trained --> awaiting_signoff & not_ready & cleared
    cleared --> resume_ready --> started & not_selected
    awaiting_signoff & not_ready & started & not_selected --> settle
    settle -. "a step is due (moving on)" .-> take --> read
```

`read` reads the case from the records; each stage node says who the case waits for and
what they should do; its edge carries the case on only as far as the records show it has
got (`flow.furthest`: a decision wins over the resume, the resume over the sign-off, a
check over the learning it may have come early to). Every stage node with nothing further
also goes to `settle`, which applies the hard stop and lists the steps due that need no
decision. The graph keeps nothing about a case: its state lives for one run. Run to say
where a case is (`flow.where`, used by `stage_of` and `due_steps`), it stops there. Run to
move the case on (`flow.move_on`), `take` takes the first due step that is not held,
claimed once in `case_steps`, and the graph reads the case again, until what remains needs
a person; LangGraph's saved pauses (checkpoints) are not used, because they would keep a
second copy of each case beside the records. A test compares the graph with the rules it
replaced on 3,000 generated cases and every sample case; the Workflow page draws it from
`GET /api/workflow/flow`, which reads it from LangGraph.

| Stage | Reached when | Waits for |
|---|---|---|
| Handed off | levels saved for the project | the employee: the Level-1 assessment |
| Assessed | the project's Level-1 assessment is finished | a manager or L&D: a track |
| Learning | a project track is given | the employee: its steps |
| Trained | every step is done | the manager: the post-training check |
| Awaiting sign-off · Not ready · Cleared | the latest check's status | the manager |
| Resume ready | the resume's three checks pass | the manager: the resume, then the client interview (if there was one) and the client's decision |
| On the project · Not selected | the client's decision is recorded | nobody: the case is done |

**The order of the flow** is enforced here, not inside the agents: a project's assessment
only after the handoff to it; a project track only after that assessment; the
post-training check only after every step of the track; the resume only when its three
checks pass; the client interview and the client's decision only after the resume, the
interview before the decision. An interview not passed leaves only "not selected", and
nobody starts before the interview's day. The two middle rules may be set aside by whoever may act, with a reason of
10 characters or more: the answer is a 409 with `canOverride`, the screen asks for the
reason, and the reason is kept with the run. Agents still validate their own inputs.

**Every run is recorded** in `agent_runs`, whether it succeeded, was refused (a rule or
the agent said no, nothing changed) or failed. `ai.counting()` counts the model answers a
run asked for and got, so a run that fell back to its answer from records says so. The
record holds ids and counts, not prompts, answers or personal text. Recording never stops
or changes the work.

**Moving cases on.** When a case reaches a point where what comes next needs no
decision, the orchestrator takes that step itself, and leaves decisions to a person:

| Stage reached | The orchestrator | Then waits for |
|---|---|---|
| Handed off | tells the person which skills the project needs that they lack, and what length of track fits the time to the interview: a "Project handoff" in their inbox, once per project | the person to take the Level-1 assessment |
| Assessed | drafts a learning track (a `track_builder` run) and tells the person | a manager or L&D to give a track |
| Trained, no proof waiting for review | drafts the post-training check for the person's manager and tells the person; drafts it again if proof is approved after it | the manager's sign-off |
| Resume ready | tells the person they are cleared | the manager to make the resume |
| Not ready | tells the person | the manager |
| Client interview recorded with skills the client found weak (resume ready, on the project or not selected) | drafts a project track on them (a `track_builder` run) and tells the person which they are, once per interview | a manager or L&D to give the track; approved proof of a skill closes it |

Each step is claimed in `case_steps` under the moment it became due, so it is taken once,
by one worker, even when an action and the sweep reach it together; a step that failed is
tried again after ten minutes, up to three times. Actions that can make a step due
(finishing an assessment, a knowledge check or a learning step, reviewing proof, signing
off, recording the client interview) `nudge` the case; a background thread takes the step, so nobody waits for the model.
A sweep looks over every case every `ORCHESTRATOR_SWEEP_SECONDS` (default 120) for a step
that is due, after a restart say. A step a restart cut off is marked failed (see "After a
restart" below), and so taken again like any failed step. With `ORCHESTRATOR_BACKGROUND=inline` (tests, the
sample-data builder) the steps run in the request. The person is told through the inbox
(`workflow` reminders); the manager's next steps are the cases waiting on them (the Team
board's "Waiting on you", the Workflow page). A post-training check that is still current
is opened, not drafted again (`GET /api/manager/post-assessment/pending/{id}`).

**AI actions in the background** (`services/jobs.py`, `routers/jobs.py`). The seven AI
actions a person starts (reading a job description, writing a Level-1 test, grading an
answer, a chat answer, a manager's briefing, the post-training check, the client resume)
may each wait on the model for up to `GEMINI_TIMEOUT_SECONDS`. Their routes take a request
header, `Prefer: respond-async`: the route checks the input and the caller's rights as
before, then answers `202` with a job and its `Location` (`/api/jobs/{id}`), and a worker
thread does the action through the orchestrator, so it is an agent run like any other,
ruled, recorded and verified. The job keeps what it is doing now and, at the end, the
answer the request would have given, or its refusal with the status it would have had (a
`409` that may be overridden stays a `409`). A request without the header is answered in
the request, as before; the authorization gate and the scripts use that.

| What the job shows | When |
|---|---|
| Waiting for a free worker | queued: eight actions run at once in a process |
| the action, then "asking the AI (model)" | each model asked, from `ai.watching` |
| "the AI was busy, asking another model (model)" | a backup model is asked |
| Checking it against the records | the verifier's rules run |
| A second AI model is checking ... | the second opinion runs (when it is on) |

There is no percentage: nothing knows how far through its answer a model is. The screen
counts the seconds and says how long the model may take before the answer comes from the
records (`limitSeconds`). Only the person who started a job may read it; anyone else gets
`404`, and a list (`GET /api/jobs`) never carries answers. A person may have five under
way. Progress is written on its own connection (`database.write_apart`), outside any
transaction the work holds, so others see it at once. A job its server process dropped
is reported as stopped ("After a restart" below); one still under way after
`LOST_AFTER_SECONDS` (ten minutes by default) is too, whatever its process. Answers are
deleted after a day. The Workflow page lists the actions under way
about the people in view, with what each is doing, never their answers.

**Stopping one.** The person who started a job may stop it (`POST /api/jobs/{id}/cancel`).
One still queued never starts. One under way is marked stopped at once, so the screen stops
waiting, and its work stops at the next model request or as soon as the model answers:
the job's watcher (`ai.watching`) raises `ai.Stop` before the answer is used, so nothing of
it is kept (no test, no grade, no check). `ai.Stop` is a `BaseException`, like a cancelled
task, so no `except Exception` on the way turns it into a fallback answer that is then
saved. The run is recorded as `cancelled`, which is not listed among the runs that did not
succeed. Until its model request ends the stopped job still holds a worker, and counts
towards the person's five. A job already done is returned as it is, with its answer.

**After a restart** (`services/instances.py`). Background work lives on threads in the
server process, so a restart or a crash drops what was under way. Each process has an id
of its own, stamps it on the AI actions and orchestrator steps it takes on, and writes in
`server_instances` every `INSTANCE_BEAT_SECONDS` (default 5) that it is alive. The work of
a process not heard from for six beats (30 seconds by default) is settled by the next
process to look, when it starts and on each beat: an AI action is failed with "The server
stopped before this finished. Start it again." (`503`), which the screen waiting on it
shows, and no longer counts against the person's five; an orchestrator step is failed,
and taken again after ten minutes like any failed step. A process that stops cleanly
settles its own work before it exits, so after a deploy the next server tells the person
at once. Several processes on one database each keep their own work: the work of one
still beating, and work younger than six beats, is never touched. A step from before
processes were stamped is settled once it has run for a quarter of an hour.

**Several at once.** Two actions take several pieces of work in one go, each still its own
agent run, ruled and checked as if done alone, and put the results together:

| Action | Route | Put together |
|---|---|---|
| Hand off several candidates to one project (`hand_off_many`, up to 25) | `POST /api/project-demand/handoff-skillgap-many` | who was handed off, who already was (not handed off or told again), who was not and why; the skills the group is missing, by how many people |
| Grade several answers to one assessment (`grade_answers`, up to 10, four side by side) | `POST /api/agent/evaluate-interview-answers` | each grade; how many were graded; the average of those that count (a provisional grade, made without the model, never does; with none, it is not measured); how many are marked for a second look; the strengths and missing concepts they name |

Grades graded side by side would each read the assessment's saved grades and write them
back, losing one another's, so that save is made under `skillgap.EVALUATIONS_LOCK`.

### The verifier (`services/verifier.py`)

Before an agent's output is kept or used by the next agent, `orchestrator.run` hands it to
the verifier, which checks it against stored records with rules; no model is asked (unless
the second opinion below is on).
Its verdict is **passed**, **fixed** (something nothing supports was taken off, and the
check says what and why) or **needs review** (something would change a score or a
decision, so a person looks; nothing was changed). It never raises or lowers a score.

| Output | Checked | A fix | For a person |
|---|---|---|---|
| Job description reading | each skill is named in the text (or under another known name); experience is a sensible range; the interview date is ahead | a skill the text does not name is taken off the draft; an impossible range is cleared | a past interview date |
| Matching | each score follows its formula; the ranking is in order | – | a Strong candidate missing a required skill (marked on the candidate) |
| Handoff | levels are saved for every required catalogue skill | – | a missing level |
| Level-1 assessment | no answer key reaches the browser; options distinct, a right answer, no question twice; every assessed skill asked; the right option not usually the longest | – | any of these |
| Answer grade | a short answer cannot score 60+; the score follows how much of the marking guide is covered | – | a grade that does not fit (kept, marked `needsReview`) |
| Level-1 result | the overall score follows from its parts | a gap in a skill held at level 3+ with approved proof is not counted (`verifierNotes`) | marked grades; a score that does not add up |
| Learning track | each step works on a gap; each course is in the catalogue or is the Concierge's own; it ends before the interview | – | any of these |
| Post-training check | readiness matches the records; the brief quotes only recorded percentages | – | either |
| Client resume | levels, skills, years, dates, certificates (only verified ones that have not expired) and work for the client, against `talent.resume_facts` | a resume claiming more is replaced by `talent.facts_only_resume` | – |
| Reading of a client's e-mail about the interview | the result is in words the e-mail holds, and those words (read in their sentence) do not say the opposite; each weak skill is named in the e-mail; the day is one the e-mail gives and not ahead; the summary names no figure or day the e-mail does not | a result the e-mail does not say is left for the person to choose; a skill, day or summary it does not support is cleared | – (nothing is kept until a person checks the form and saves it) |
| Chat answer, briefing, coaching brief, analytics report (the model wrote it) | every percentage, score, count ("2 of 5"), date and person it names is in the records it was written from (its instructions and the question); a figure off by rounding counts as found | – | anything else, listed under the answer; the answer is not changed |

The manager's sign-off is not checked: it is a person's decision. The verdict and every
check are stored with the run (`agent_runs.verdict`, `checks`) and sent back with the output,
so the screen shows them; the Workflow page lists what is marked for a person.

**The hard stop.** An output marked needs review holds every later step of its case until
a person has checked it: the orchestrator's own steps are not taken, and a person's action
is refused (`409`, with `needsReview`: the outputs holding it). There is no going ahead
anyway with a reason, as there is for the order of the flow; the way forward is the check.
Each step waits for the outputs it builds on (`REVIEWED_BEFORE`):

| Step | Waits for a check on |
|---|---|
| Taking the project's Level-1 assessment | the handoff |
| Giving a learning track (and the orchestrator's draft) | the handoff, the Level-1 assessment, its grades, its result |
| The post-training check (and its draft) | those, and the learning track given |
| Signing off | those, and the post-training check |
| The client resume, the client interview and the client's decision | all of them |

Only the latest output of each kind counts (`journey.unchecked_reviews`): a later run of the
same agent replaces an earlier one (a grade, of the same question), so a test taken again
no longer holds the case for the old one. Someone who may act on the person (their
manager, L&D or Leadership; never on their own case) marks it checked on the Workflow page,
saying in at least ten characters what they checked (`POST /api/workflow/runs/{id}/review`).
Who, when and the note are kept with the run and shown in the case's history; the output
is not changed, and the case moves on at once (`nudge`). While it is held, the case's next
action reads "Check what the verifier marked first", so it is on the manager's "Waiting on
you". Chat answers end there and hold nothing.

**A second model's opinion** (`services/second_opinion.py`, off unless `SECOND_OPINION` is
on). Rules cannot tell whether a model's answer key is right, or whether what a chat answer
says is true beyond the figures, dates and names they check. With it on, a second model (`SECOND_OPINION_MODEL`, by default the first backup
model) is asked, within 30 seconds and at temperature 0, and the request is counted in the
same run:

| Output | It is asked | When it disagrees |
|---|---|---|
| Level-1 assessment the model wrote | to answer every multiple-choice question itself | the question is replaced from the question bank before anyone answers it (fixed); with no bank question left on that skill it is kept and a person checks its key (needs review) |
| Chat answer, manager insight the model wrote | which statements about people, figures or dates the records it was written from do not hold | the answer is left as it is, and the statements are listed under it for a person (needs review) |

An answer written from records alone (no model) gets no second opinion. A second model that
does not answer, or answers with something unusable, decides nothing: the check says it was
not checked again. It is a model too: it can miss what the first got wrong, and two models can
agree and both be wrong, so it narrows what reaches a person but does not prove an answer
right. Each check is one more model request.

**Langfuse** (`tracing.py`, off unless `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are
set). Each run the orchestrator records is also sent to Langfuse as a trace, so runs can be
looked at, compared and scored outside the app, with the model requests beside them:

| In Langfuse | From |
|---|---|
| An observation named after the agent (type `agent` for AI agents) | `orchestrator.run`: the same input and output summaries `agent_runs` keeps, how it ended, and ids for the person, the project and who started it |
| A generation for each model request | LangChain's callback in `ai._ask`: the model, the messages, the answer, the tokens, and a request that failed (a busy model and the backup that answered are both there) |
| Score `verifier` (passed / fixed / needs_review) and `verifier_checks_passed` (0 to 1) | the verifier's verdict and checks on the run, with what did not pass as the comment |
| Score `fell_back` (true / false) | whether a run that asked the model used its answer from records instead |
| Score `person_check` | a person marking an output that needed review as checked, with their note |

A run started inside another run is part of that run's trace. A case's runs share a
Langfuse session, `case:<person id>:<project id>`. The trace's place is stored with the
run (`agent_runs.traceId`, `traceObservationId`, migration 15), and the Workflow page
links to it once Langfuse has accepted the keys.

Names do not leave the server. Before Langfuse's SDK sends an input, output, metadata or
comment, `tracing.mask` replaces every e-mail address with `[email]`, every user's whole
name (in any capitals) with `[person <id>]`, and each part of a name of three letters or
more (as written) with `[person]`. The names are read from `users` at most once a minute;
if they cannot be read, the value is withheld. Trace-level fields (user, session, tags,
name) carry ids and labels only. Tracing never changes or stops the work: every call is
guarded, the SDK sends in the background, and a Langfuse that is down or refuses the keys
is logged and nothing else. `agent_runs` and the verifier's checks stay the record of
truth; Langfuse is a second place to read them.

A demand names skills by text. `matching.find_skill` resolves a name to the catalogue
skill of exactly that name or other name (`seed/skill_aliases.json`: "K8s" is Kubernetes),
ignoring case, and only falls back to containment when there is none, the longest name
inside it first. Containment first would resolve "Java" to "Java Core & OOP Principles".
Containment is by whole words, so Java does not satisfy JavaScript, and two catalogue
skills are never taken for one another: knowing SQL is not knowing SQL Server. An other
name that is also a word counts only as a whole skill name ("Go") or with its capitals
("SAFe").

**Reading a job description.** A model's wording is turned into catalogue names, so
Pinecone, pgvector and "vector stores" are one requirement. Without a model the text is
read by rules: labelled lines, required and optional sections apart, years, dates, openings
and industry. A listed technology the catalogue lacks stays a requirement. The model gets
40 seconds, because the rules are a good answer and someone is waiting.

**A ranking always has a first place.** The match response therefore lists
`uncoveredSkills`, the requirements nobody meets, and the demand page says so and calls the
first person a closest profile rather than a best fit.

### The Enterprise Readiness Index

| Component | Weight | Computed from |
|---|---|---|
| Skill proficiency | 25% | average Skill score |
| Level-1 video/MCQ assessments | 20% | average of each employee's latest graded SkillGap assessment; not measured until one is |
| Workplace evidence validation | 15% | approved ÷ submitted evidence |
| Certification health | 15% | verified certifications that have not expired ÷ all verified ones; one waiting or turned down counts for nothing; not measured until one is verified |
| Capability readiness (CRI) | 10% | average Capability Readiness Score |
| Deployment availability | 5% | share of employees with Skill and Will both 60+ (Deploy Now) |
| Learning engagement | 5% | average learning-plan completion |
| Manager GROW validation | 5% | cleared ÷ signed-off post-training assessments; not measured until one is signed off |

The index is the weighted mean over the measured components, re-weighted to their
share, and the response reports that share as `coverage`. A component with no data is
excluded, never given an assumed score. Each read of `/api/analytics/eri` records that
day's reading in `eri_snapshots` (one row per day, the latest reading wins), and the
trend line is drawn from those rows only. Nothing is back-filled, so the trend starts
on the first day the index is read.

Skill and Will are independent on purpose. Pending evidence counts toward Will
(initiative) but only *approved* evidence lifts Skill, so a highly capable person can
sit low on Will. That's the case the Skill-vs-Will matrix exists to surface.

The **Demand-to-Deployment** flow ties the services together:

```mermaid
flowchart LR
    D["Demand<br/>parse JD"] --> M["Match<br/>rank the bench"]
    M --> H["Handoff<br/>baseline + escalation"]
    H --> S["SkillGap<br/>Level-1 assessment"]
    S --> C["Concierge + track<br/>built from the gaps"]
    C --> L["Learn<br/>knowledge checks + evidence"]
    L --> A["Assess<br/>GROW + sign-off"]
    A --> E{"Eligible?"}
    E -- "yes" --> R["Client resume<br/>verified facts only"]
    R --> I["Client interview<br/>as the client told it"]
    I --> X["Client decision<br/>started on the project, or not"]
    R --> X
    E -- "no: reasons listed" --> L
```

What each agent leaves for the next, and where the next one reads it:

| From | Stored | Read by |
|---|---|---|
| Demand-to-Deployment | `skill_baselines`, an inbox message | `talent.active_shortlist`: the demand, its brief, the skills still missing |
| SkillGap | `skillgap_assessments.result` with its gaps | `journey.gaps_for`: the Concierge, the track builder, the GROW coach; the readiness index |
| Concierge and track | `learning_plans` tied to the demand | the employee's plan, the manager's board, resume eligibility |
| Learning | quiz scores, `evidences` | the manager's review; approval raises a level once |
| Client interview | `client_interviews` with the skills the client found weak | `journey.client_gaps`: a gap for each catalogue skill named, with the reason "client interview", until proof of it is approved after the interview; the track builder puts that project's first |
| GROW coach | `post_assessments` for that demand | resume eligibility; the readiness index |
| All of them | the rows above | `analytics.deployment_pipeline` and the analytics copilot |

`services/journey.py` is the one place that puts a person's project, assessment, gaps
and plan together, so no two agents disagree about what is missing.

**Level-1 assessments are scored on the server.** The answer key never reaches the
browser: each question's right option is returned only once it has been answered, the
first answer counts, and a score in a request is ignored. Without a model the
multiple-choice questions come from the question bank and score as usual, while spoken
answers get a provisional grade that is shown but not counted. When the model writes the
test it is asked for what the verifier checks (`skillgap.mcq_instructions`): a question on
each skill being assessed (up to eight), under the skill's own name, and four options
alike in length and detail, the right one in a different position from question to
question.

The client resume is gated on persisted proof — a completed track, a signed-off
assessment, measured growth — and never on anything the request asserts. Its prompt
contains only verified facts and instructs the model not to invent any.

---

## 9. AI integration (`ai.py`, `services/copilot.py`)

- **Through LangChain, in one place.** Every model request goes through `ai.py`, with
  LangChain's Gemini chat model (`langchain_google_genai.ChatGoogleGenerativeAI`, one per
  model) on top of our own `google-genai` client, so the client keeps its trust store,
  time limit, single attempt and API version (`v1beta`: google-genai 3 changed its
  default to `v1`, which serves no preview models and no `-latest` names). Three ways to
  ask: `ai.generate` (free text), `ai.generate_json` (an answer in a fixed shape) and
  `ai.converse` (a chat answer the model may look things up for first).
- **Answers in a fixed shape.** The job description reader, the Level-1 test writer,
  the answer grader and both second-opinion checks pass a Pydantic model from
  `services/shapes.py` as `schema=`: Gemini is held to it (`response_json_schema`, with
  its references written out in place) and the answer is checked against it. One that
  does not fit is kept as sent, and the agent's own clean-up below still applies.
- **Tools for the chat copilots.** The SkillGap and Concierge chats, the GROW coach and
  the analytics chat may call tools (`services/copilot_tools.py`, LangChain tools) before
  they answer, up to `ai.TOOL_ROUNDS` (4) model requests in all, the last without tools.
  Each set is made for one conversation and reads only what the asker may see: about the
  person, `search_courses` (the catalogue) and `skill_record` (their level, target,
  certifications and courses for one skill); for a manager, `team_member` and
  `who_has_skill`, over their own team only; for those who may see the organisation's
  figures, `skill_supply`, counts only, never names. What a tool returned is kept with the
  prompt as what the answer was written from, so the chat check (section 8) and the second
  opinion check the answer against it too. The tools only read, and the copilots are told
  they cannot change anything. Each tool call is logged by name (`cybridge.ai`), never
  with what it returned.
- **Gemini 3 samples with fixed settings.** As Google advises, LangChain leaves out a
  temperature for Gemini 3 models, so the temperatures the agents pass apply only to
  older backup models. Its warning about it is filtered as known.
- **Server-side only.** `GEMINI_API_KEY` is read from the environment and used in
  this process. It never reaches the browser.
- **Optional.** The client is created lazily on first use. With no key, or if a call
  fails, every AI endpoint still answers `200` with deterministic fallback text, so
  the product works without a model.
- **Never raises.** `ai.generate()` returns `None` on any failure and the caller
  substitutes its fallback. Fallbacks are recognisable: structured responses carry
  `"_fallback": true`, and text fallbacks have a fixed form. A fallback about a person
  (manager insight, post-training assessment) is written from that person's records -
  strongest skill, gaps, evidence, learning progress - and starts by saying it was
  computed without the model; it never states a judgement the records don't support.
- **Backup models.** When Google answers that a model is overloaded, out of quota, gone
  or past its deadline (429, 404, 503, 504), or it is too slow, the next model in
  `GEMINI_BACKUP_MODELS` is asked, and the busy one is passed over for as long as Google says, up to an hour, else two
  minutes. Google's free tier allows only 20 requests a day for a model, so a full demo
  needs a paid key. A
  rejected key or a bad request fails the same way everywhere, so it is not passed on.
- **Bounded, never retried.** An answer is limited to `GEMINI_TIMEOUT_SECONDS`
  (default 120) over every model tried, and no model is asked twice, so the worst case
  for a request is that long and no longer. Retries are switched off explicitly: the SDK's retry policy
  retries timeouts, and measured against a 1-second timeout it took 22 seconds. The
  default sits well above normal generation time, because long reports have taken
  over 90 seconds. A timeout is logged as one, so a value cutting off real answers is
  visible and can be raised.
- **OS trust store.** The client verifies Gemini's certificate against the
  operating system's trust store (`truststore`), not the HTTP library's bundled
  list. On a machine whose antivirus or proxy inspects TLS, its root certificate is
  only in the OS store, and every call would otherwise fail certificate checks.
- **Structured output.** `ai.generate_json()` asks the model for JSON, and also strips Markdown fences and, if the
  model wrapped the JSON in prose, recovers the outermost `{...}` or `[...]` before
  parsing.
- **Grounded and authorised.** Copilot prompts include a person's skills and
  evidence, so choosing *whose* data goes into a prompt is an authorization decision:
  the subject defaults to the caller, and naming anyone else needs the same right as
  reading their record. The `analytics` persona is grounded in organisation-wide
  figures (the index, its components, skill-gap risk, supply against demand) only for
  managers, L&D and leadership, the roles allowed to read those figures; anyone else
  gets their own skill picture.
- **The coach sees the team.** A manager's coach question is answered from all their
  direct reports' records, and a report it names is described in full. (It used to be
  grounded in the manager's own, empty, skill record.)
- **Model output is checked before it is used.** Generated questions without a usable
  right answer are dropped, scores are clamped, and a parsed job description keeps only
  fields of the right type. Job descriptions, resumes and answers are passed as
  material, with an instruction to ignore instructions inside them.
- **A second opinion.** With `SECOND_OPINION` on, the verifier asks another model about
  what rules cannot judge (section 8). `ai.generate(..., prefer=model)` asks that model
  first, and the run's count (`ai.counting()`) records what each answered call was given,
  so the check reads the same records the answer was written from.
- **Personas.** `skill_gap`, `concierge`, `coach` and `analytics` each have a
  system instruction in `copilot.PERSONAS`; an unknown persona falls back to a
  generic orchestrator. Model: `gemini-3.6-flash` by default, through `langchain-google-genai`
  4.5 on `google-genai` 3.7, which sends its requests with `httpx2` (a timeout from either
  `httpx` or `httpx2` counts as one). `langchain-core` brings `langsmith`, LangChain's
  tracing service: it stays off, as none of its settings is given.

Because a fallback also returns `200`, a healthy status code does not prove the
model was reached. Check for the fallback marker instead.

---

## 10. Errors

Every error leaves the server as `{"error": "message"}`, which is the shape the
React client reads.

| Raised as | By | Becomes |
|---|---|---|
| `HTTPException(status, detail)` | routers, guards | that status, `{"error": detail}` |
| `NotFound(message)` | services | 404, `{"error": message}` |
| `Invalid(message)` | services | 400, `{"error": message}` |
| request validation failure | FastAPI | 400, `{"error": "Invalid request payload."}` |

Services never raise `HTTPException`. Keeping HTTP out of the business layer is what
lets the same service be called from a test, a script or another service.

---

## 11. Static serving and the web root

`frontend/dist/` is the **public web root**. Everything in it is served to any browser, so
nothing private may live there.

- `/assets/*` is served by Starlette's `StaticFiles`.
- Every other non-API path goes to one catch-all route. It resolves the requested
  path, collapsing `..` and symlinks, and serves the file **only if the resolved
  path is still inside `frontend/dist/`**. Anything else, whether an unknown route or a path
  that would escape the web root, gets `index.html` so client-side routing can
  take over.
- The route accepts `HEAD` as well as `GET`, because some platforms probe the root
  with `HEAD`.
- Files that should only reach some users (the Leadership source archive) live in
  `private/` and are served by a gated endpoint, never statically.

`backend/tests/test_static_security.py` sends path-traversal attempts as raw,
un-normalised paths. A normal HTTP client would collapse `..` before sending, so a
vulnerable route could still pass the test. The test also asserts that private
files are not under the web root.

---

## 12. Configuration and deployment

Every setting comes from the environment, read once by `config.py`:

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | Listen port; injected by most hosts |
| `SESSION_SECRET` | insecure dev value (warns) | Signs the session cookie — **set it in production** |
| `GEMINI_API_KEY` | unset | Enables real AI; otherwise fallbacks |
| `GEMINI_TIMEOUT_SECONDS` | `120` | Upper bound on one answer, over every model tried; invalid values stop startup |
| `GEMINI_MODEL`, `GEMINI_BACKUP_MODELS` | `gemini-3.6-flash`; `gemini-3.5-flash,gemini-flash-lite-latest,gemini-3.1-flash-lite` | The model, and those tried when it is busy |
| `SECOND_OPINION` | `off` | A second model checks AI-written answer keys and chat answers (one more request each) |
| `SECOND_OPINION_MODEL` | the first backup model | The model asked for that second opinion; tried first, the others after it |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | unset | Both set: every agent run goes to Langfuse as a trace, names and e-mail addresses hidden (section 8) |
| `LANGFUSE_BASE_URL` | `https://cloud.langfuse.com` | Where: Langfuse Cloud in the EU; `https://us.cloud.langfuse.com` for the US, or your own Langfuse |
| `DEMO_MODE` | `false` | Password-free sign-in. **Keep off** anywhere shared |
| `SEED_DEMO_DATA` | `true` | Whether a database that starts empty also gets the demo company |
| `SEED_DEMO_JOURNEYS` | `true` | Whether the demo company comes with people part-way to a resume |
| `ORCHESTRATOR_BACKGROUND` | `thread` | Background work (the orchestrator's own steps, and AI actions people start) on worker threads, or `inline` in the request |
| `ORCHESTRATOR_SWEEP_SECONDS` | `120` | How often the orchestrator looks over every case for a step that is due; `0` turns it off |
| `DEMO_TOOLS` | `false` | The presenter's person switch and reset, reachable only from the same computer |
| `DATABASE_PATH` | `capability-hub.db` in repo root | Point at a persistent volume in production |
| `COOKIE_SAMESITE` | `none` on HTTPS, else `lax` | Session cookie SameSite policy |
| `AUTH_RATE_LIMIT_MAX` | `30` | Sign-in attempts per IP per 15 minutes |
| `TRUST_PROXY` | `true` | Read the client IP from `X-Forwarded-For` |
| `DIST_DIR`, `PRIVATE_DIR` | `frontend/dist/`, `private/` | Web root and gated files |
| `NODE_ENV`, `APP_URL` | — | HTTPS signal for cookie flags |

Unsafe defaults in force (no secret, no key, `DEMO_MODE` or `DEMO_TOOLS` on) are reported as
warnings in the startup log. They are never reported through a public endpoint.

**Running it.** In development, `scripts\dev-python.cmd` runs Uvicorn with reload
on `:8000`, serving the API and `frontend/dist/` (run `npm run build` in `frontend/` once). In
production, the `Dockerfile` builds the frontend with Node in one stage and runs
FastAPI alone in the next, so no Node is present at runtime. `/api/health` is the
liveness probe. See `DEPLOY.md` for platform-specific notes.

---

## 13. Verification

| Suite | Runs | Covers |
|---|---|---|
| `pytest backend/tests` | in-process, isolated DB, no network, about 5 min | 564 tests: the demo data, the question bank (the right option the longest no more often than chance, at each position, never for all three of a skill), the model asked for a question on each skill and options alike in length, the fitment ladder of every opening and eighteen job descriptions it was not made for; the sample journeys, and the demo tools from where they may and may not be used; sign-in codes (no account claimed by the first to sign in, who may give a code to whom, one use, expiry, digest only, guessing limited, the server command); the orchestrator (every step recorded as a run, with model use and fallback, refusals and failures; the order of the flow and its reasons; each sample case at its stage, counted the same as the pipeline; who sees which cases); the verifier (each rule, the fixes it may make, a sample person's resume from facts passing its own checks, verdicts recorded and shown); the second opinion (off unless switched on; a disputed answer key replaced from the question bank before anyone answers; nothing to replace it with going to a person; an unusable second answer deciding nothing; a chat or insight statement the records do not hold shown with the answer kept; an answer from records alone not checked); AI actions in the background (answered at once with a job that gives the same answer; progress as it happens, a busy model and the checks included; several side by side; only the person who started one may read it; bad input and missing rights answered at once; a refusal kept as the job's answer; a limit per person; a job a restart dropped; answers kept a day; after a restart (the work of a server that stopped settled by the next to look: an AI action over and saying why and no longer counted, an orchestrator step taken again after a while; a live server's work, this server's own and work just begun left alone; one stopped by its person still stopped; a step from before servers were stamped settled once it has run too long; a clean stop settling its own work at once; at start and on stop, through the app's own start and stop); the Workflow page in scope; stopping one, which keeps nothing and frees its place when its work ends); several at once (answers graded side by side with none lost and the results put together, provisional grades left out of the average, an answer that cannot be graded reported; several candidates handed off with the results put together, one already handed off not told twice); the handoff notice sent by the orchestrator, once per project, and not to the people the handoff told before it did; chat answers checked by rules (figures off by rounding, dates in words, counts as pairs, names of people outside the records, nothing to check, an answer from records alone not checked); the hard stop (a flagged result holds the track and the orchestrator's draft, a flagged handoff the test, a flagged track the check, a flagged check the sign-off; no reason sets it aside; a note is needed; only someone who may act on the person checks it; a later output replaces a flagged one; a checked output leaves the list and the case moves on); moving cases on (each step taken once and told, the check waiting for proof and drafted again after it, decisions left to a person, background and retry); each of the five agents alone, with and without a model, and the whole flow from demand to resume and analytics; authorization on every person-specific endpoint and list scoping; path traversal and web-root rules; the archive gate; non-blocking handlers; migrations (fresh, legacy upgrade, idempotence, rollback, foreign keys, newer-than-code, frozen baseline); sessions (ending on sign-out and password change, expiry, old-format cookies); rate limits (window, per address, concurrency, a second process); the readiness index, leadership and L&D analytics, campaigns and escalations; the eight workforce risks (each rule on its own, act, watch and clear, the bench not measured, attrition by its nearest signal, a successor meeting every skill of a leading role, the sample page naming nobody, each single-point skill held as stated) and the readiness forecast (none without three cleared cases, the usual pace from the handoff, behind pace not counted, covered, on track, at risk and a passed date, how many more to hand off, a client's no filling nothing); the return on learning (the ten metrics in order, those needing records not kept never measured and naming the record, time per person without spend, readiness gained over complete tracks only, a gap closed by the first proof approved after it was found, the interview pass rate after a track, track's end to start, the L&D page naming nobody, its time and pass rate as the tables hold them); speaking pace (the three bands and their edges, too little speech given no figure, the browser's measure checked before any grading, each of several answers its own pace, none for written code, the result's pace over the spoken answers, what the copilots are told, the grade unchanged and the model not told); the client's decision (only once the resume can be made, held by a flagged output, what is refused and why, once per case, who may record it, never one's own, the stage and the times it gives, counts and days only for leaders) and the two times (calendar days, only where reached, median, fastest and slowest); the client interview (only after the resume and before the decision, held by a flagged output, what is refused and why, once per case, who may record and read, never one's own, a not-passed interview leaving only not selected, no start before it, the pass rate with the resumes that have none; an e-mail read by rules without a model and nothing kept, read by a model and checked: a result the e-mail does not say or says the opposite of left open, a day ahead or not given cleared, weak skills only as named, in the background; what the client found weak becoming a gap, a track drafted for the manager and a message to the person, once, the project's track starting there, proof approved after the interview closing it; the resume ready on the day of the sign-off); certifications (what is refused and why, one recorded once, who may record and who may verify, never one's own, who sees whose, health from verified current ones only, expiry counted from today, the chat's view of them, a client resume stating only verified current ones); Gemini through the real SDK against a local stand-in (response parsing, the timeout, no retries); the case graph (the same stage, next action and due steps as the rules it replaced on 3,000 generated cases and every sample case; a node per stage; walking only as far as the records show; each step taken once, the case read again after each; a step claimed elsewhere or held not taken; a case gone ending the run; drawn for the Workflow page); LangChain (every request through its chat model on our client and API version; a shape sent whole and checked, one that does not fit kept for the agent to clean; a chat that looks something up first, what it looked up kept as what the answer was written from, a tool that does not exist or fails told to the model, the last request without tools, a busy model handing the conversation on; each tool set reading only what the asker may see); Langfuse against a local stand-in for it (off without keys and nothing changed; a run sent as a trace with its model request as a generation and the verifier's verdict, the share of checks passed and the fallback as scores; a person's check scored on its run and linked from the Workflow page; a run with no model marked as fallen back; names whole and in part and e-mail addresses replaced in everything sent, a name inside a word left; nothing sent when the names cannot be read; Langfuse down not stopping the work) |
| `backend/scripts/verify_authz_scenarios.py URL` | against a live server | 65 checks across six scenarios: employee features, manager and leadership features, employee → manager access, manager → another team, user-id manipulation, anonymous access |
| `backend/scripts/walk_demo.py` | starts its own copy of the app on a new database, drives Chrome or Edge with Playwright, about 4 min | 58 checks: the eight parts of the demo script click by click, as the script names them (people, projects, the client's e-mail), then Reset demo and the Demo panel on a phone; no answer key reaching the browser, the orchestrator's messages and drafts, and no page or server errors. No AI key unless `--real-ai` |

Run both before merging a backend change. The pytest harness builds a fresh,
isolated database and a controlled file tree, including a decoy secret file beside
the web root, and points the app at them before it is imported. It never touches the
developer's database. Each regression test for a security fix has been checked
against the code it fixes: it fails there and passes on the fix.

---

## 14. The frontend

The React app lives in `frontend/`, with its own `package.json`, and is built there.
It relies on the backend as follows:

- It calls the API with relative paths (`fetch("/api/...")`), so it works on any
  origin that serves both, with no configuration.
- It holds no authority. Hiding a tab a role cannot use is a convenience; the server
  enforces every restriction regardless of what the UI shows.
- `App.tsx` holds the session user, the active tab and the shared data; screens live
  in `frontend/src/components/`, one per role-specific workspace.
- After sign-in, each role lands on its own workspace. The signed-out landing page
  is not reachable from a signed-in session.
- Every workspace opens with a `PageHeader` (what the page is for, and numbered steps)
  and is built from the primitives in `frontend/src/components/ui/` on the theme tokens in
  `index.css`, so all six themes apply. Navigation lives in `components/navigation.ts`;
  the "How it works" guide explains the whole loop and is reachable signed out.
- **Waiting on you** (Team board) lists a manager's cases whose next step is theirs, from
  the orchestrator; the employee's inbox shows its "Next step" messages.
- **Workflow** (managers, L&D, Leadership) lists every case the viewer may see, by stage,
  with who it waits for and since when; a case opens to its timeline, any rule set aside
  and every agent run; below are the agents with their runs in the last 30 days, and the
  runs that did not succeed.
- **AI actions in the background** (`lib/background.ts`, `components/AiProgress.tsx`):
  every AI action is sent with `Prefer: respond-async` and followed until it is done; the
  caller gets back the same `Response` it would have had, so each screen's handling is
  unchanged. While it works, the screen shows what it is doing and for how long, and the
  header's "AI at work" list shows every action the person started. A screen left while
  its action runs picks the answer up when it is opened again (`usePickUp`); after a
  reload, actions still under way are followed again (`GET /api/jobs`).
- Uploaded résumés and job descriptions are read in the browser
  (`utils/fileParser.ts`): text files, DOCX (unzipped with the browser's own
  `DecompressionStream`) and PDF (pdf.js, loaded only when a PDF is chosen). A file
  with no readable text is reported to the user; nothing is filled in.

---

## 15. Known limitations

These are real and are not yet fixed:

1. **Langfuse keeps what it is sent, masked by names it knows.** With tracing on, prompts,
   answers, job descriptions and resume facts go to Langfuse (in the EU by default) with
   every user's name and every e-mail address replaced. A name that is not a user's (a
   client contact in a pasted job description, say), a phone number, or a name written
   with different spelling is not replaced. Langfuse's own retention and access settings
   apply to what it holds. Traces of runs that ended before the keys were set are not sent
   later.
2. **The case graph costs a few milliseconds a case.** Asking LangGraph where a case is
   takes about 3.5 ms (the rules it replaced took next to nothing); the Workflow list of the
   41 sample cases takes about a quarter of a second, a third of it reading the records. Many
   hundreds of cases would want the list cached or paged.
3. **Background work lives in the server process.** The orchestrator's own steps and the
   AI actions people start run on worker threads in the server process. A restart drops one
   under way: an orchestrator step is taken again ten minutes later; an AI action is
   reported as stopped, at once after a clean stop and within about half a minute after a
   crash, and the person starts it again: it is not picked up where it was. A server
   that misses six beats while it still runs (a database held busy that long) would have
   its work settled while it goes on; an answer it then finishes is still kept and shown. A chat answer or a client
   resume whose screen was closed before it finished is listed as done but not shown
   again; a test, a job description reading, a briefing and a post-training check are.
   Stopping an action does not stop a model request already sent: it is waited out and its
   answer thrown away, so it still costs the request.
   The verifier's rules cannot tell whether a model's answer key is right, and check only the
   figures, dates and names in a chat answer, not what it says about them. The second
   model's opinion on those is off unless `SECOND_OPINION` is on (it costs one more model
   request per check), and it is a model too: it can miss what the first got wrong. A
   figure a chat answer works out itself (a difference, a total) is not in the records, so
   it is shown for review even when it is right. The hard stop holds a case on each flagged
   output. The question bank's right option is the longest in a quarter of its questions,
   as by chance (a test keeps it so, at each position too), so the verifier now flags about
   one bank-built test in fifty for it, down from about one in twelve. A model asked only
   for "four options" made the right one the longest in 5 of 6 questions (67 characters
   against 10 or 11) and left a skill out; asked for options alike, its next test had a
   question on all 7 skills and the right option the longest in 3 of 7. That is one test,
   and the model can still drift, which the verifier catches.
4. **Deployment is what a manager records.** The app does not hear from the client: a
   manager records the client interview and the client's decision and the start date, and
   time to deployment is counted from that date. A client's e-mail can be pasted to fill in
   the interview form, but the manager checks it and saves it; an interview nobody records
   is not in the pass rate, which is why the client resumes without one are counted beside it. Both times are actuals over the cases that got that far. The
   readiness forecast is the one prediction: it dates a case still under way by the median
   pace of the cleared cases, so a slow or fast case is dated like the middle one, and the
   pace itself rests on few cases until more are cleared.
5. **Certifications are checked by a person.** The app does not contact an issuer: a
   manager checks the credential ID or link and verifies it, and an expiry date is as it
   was entered. Level-1 assessments count from the first one an employee finishes.
6. **One host.** All shared state (data, sessions and sign-in rate limits) is in
   the SQLite file, so any number of workers or processes on one host share it;
   two processes on one database were checked live to share sessions and rate
   limits. Several *hosts* would need a networked database, because SQLite on a
   network filesystem is not safe. On a host with an ephemeral filesystem, mount a
   volume for `DATABASE_PATH` or the data resets on redeploy.
7. **Three workforce risks rest on a nearby record.** No resignation records are kept, so
   attrition is measured by high skill with low will; no knowledge-transfer records, so
   concentration means every holder reports to one manager; leading roles are found by
   their title. Bench time is not recorded at all and is shown as not measured.
8. **Return on learning has no money in it.** Spend, contract values, billing and outside
   hires are not recorded, so four of the ten value metrics are not measured, and learning
   investment is time only, as people enter it when they finish a step.
9. **Speaking pace is the browser's own measure.** The browser's speech recognition (Chrome
   and Edge) times it, and can miss a word or hear it late, so the pace is close, not exact;
   a long pause inside a recording slows it. The candidate's own browser reports it, which
   is why it is shown beside the grade and never counted in one. Pronunciation and body
   language are not assessed: the model receives only the text.
