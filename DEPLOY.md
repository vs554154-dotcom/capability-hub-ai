# Deploying CyBridge

The app is a single **Python/FastAPI** process (`backend/app`) that serves both the API
and the built Vite frontend from `frontend/dist/`. One build, one start command, one port.

## Environment variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `PORT` | no | `8000` | Port to listen on. **Injected by most hosts** (Cloud Run, Render, Railway, Fly, Heroku, Replit); the app reads it automatically. |
| `SESSION_SECRET` | **yes in prod** | insecure dev default | Signs the session cookie. Set a long random string, or anyone who knows the default can forge sessions. The server logs a warning if it's missing on an HTTPS deploy. |
| `DEMO_MODE` | no | `false` (off) | When `true`, a bare `userId` is accepted as login (no password). **Leave off/unset in any shared environment** — it is a full authentication bypass. |
| `SEED_DEMO_DATA` | no | `true` | Whether a database that starts empty also gets the made-up demo company. Set `false` for a real organisation. |
| `SEED_DEMO_JOURNEYS` | no | `true` | Whether the demo company comes with 41 people part-way to a client resume. |
| `DEMO_TOOLS` | no | `false` (off) | The presenter's person switch and reset. They answer only to the same computer, and 404 otherwise, but **leave it off on a host**. |
| `ORCHESTRATOR_SWEEP_SECONDS` | no | `120` | How often the orchestrator looks over every case for a step it should take by itself (draft a track or a post-training check, tell a person). `0` turns the sweep off; steps are still taken when an action makes them due. |
| `ORCHESTRATOR_BACKGROUND` | no | `thread` | `thread` takes those steps, and the AI actions people start, on worker threads in the server process; `inline` takes them in the request (tests). A restart drops work under way: a step is taken again later, and an AI action is reported as stopped for the person to start again (see `INSTANCE_BEAT_SECONDS`). |
| `INSTANCE_BEAT_SECONDS` | no | `5` | How often each server process writes in the database that it is alive. The work of a process silent for six beats (30 seconds by default) is settled by another: its AI actions are reported as stopped, its steps taken again. A clean stop settles its own work at once. `0` turns the beat off (the tests). |
| `GEMINI_API_KEY` | no | — | Enables the real Gemini AI copilots. Without it, AI endpoints return deterministic fallbacks. Never commit it; set it in the host's secrets. |
| `GEMINI_TIMEOUT_SECONDS` | no | `120` | Upper bound on one answer, over every model tried; no model is asked twice. Raise it if long reports are being cut off (each timeout is logged). Zero, negative or non-numeric values stop startup. |
| `GEMINI_MODEL` | no | `gemini-3.6-flash` | The model the agents use. |
| `GEMINI_BACKUP_MODELS` | no | `gemini-3.5-flash,gemini-flash-lite-latest,gemini-3.1-flash-lite` | Tried in order when the model is busy, out of quota, gone or too slow. Set it to an empty string for none. |
| `SECOND_OPINION` | no | `off` | `on`: a second model checks AI-written answer keys (a question it answers differently is replaced from the question bank) and the facts in AI chat answers (anything the records do not hold is shown to a person). One more model request per check, so it needs a paid key. |
| `SECOND_OPINION_MODEL` | no | the first backup model | The model asked for that second opinion. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | no | — | Both set: every agent run goes to Langfuse as a trace (its model requests, the verifier's verdict and a person's check as scores), with every user's name and every e-mail address replaced first. From your Langfuse project's settings (API keys). Set them in the host's secrets, never in the repository. |
| `LANGFUSE_BASE_URL` | no | `https://cloud.langfuse.com` | Langfuse Cloud in the EU. `https://us.cloud.langfuse.com` for the US, or the address of your own Langfuse. |
| `DATABASE_PATH` | no | `capability-hub.db` (cwd) | Path to the SQLite file. Point it at a **mounted, persistent, writable volume** on hosts whose app dir is ephemeral or read-only (see the SQLite note below). |
| `AUTH_RATE_LIMIT_MAX` | no | `30` | Login attempts allowed per IP per 15 minutes. |
| `TRUST_PROXY` | no | `true` | Read the client IP from `X-Forwarded-For`. Set `false` if not behind a proxy. |
| `COOKIE_SAMESITE` | no | `none` on HTTPS, else `lax` | Override the session-cookie SameSite policy. `none` lets the app work inside a cross-site iframe; a **standalone** deployment should set `lax` for stricter CSRF protection. |
| `APP_URL` | no | — | Public HTTPS URL of the deploy. Used as an HTTPS signal for cookie flags and for self-referential links. |
| `NODE_ENV` | no | — | `production` also marks the deploy as HTTPS (Secure cookies). The Docker image sets it, assuming the host terminates TLS. |

## Build and run (any host)

The frontend is built once with Node; the runtime is Python only.

```bash
npm --prefix frontend ci
npm --prefix frontend run build              # -> frontend/dist/ (SPA assets)
pip install -r backend/requirements.txt
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

The server listens on `$PORT` (default 8000) at `0.0.0.0` and serves the SPA from `frontend/dist/`
at the same origin. Health check: `GET /api/health`.

The database is created, migrated to the current schema and seeded automatically at
startup - there is no separate migration step.

**The first sign-in.** Accounts open only with a one-time sign-in code. On a new
server, make the first one there, for a leader:

```bash
python backend/scripts/sign_in_code.py david.vance@capabilityhub.ai
```

That person signs in with the code and a password of their own, then creates codes
for everyone else in the app (L&D insights → Accounts and sign-in codes). In Docker,
run the same command with `docker exec <container> python backend/scripts/sign_in_code.py ...`.

**More than one worker.** Add `--workers N` to the uvicorn command to use more CPU
cores. Sessions and sign-in rate limits live in the database, so all workers share
them. Keep every worker on one host, against one database file: SQLite is not safe
over a network filesystem, so several hosts would need a networked database.

## Docker (works on any container platform)

```bash
docker build -t cybridge .
docker run -p 8000:8000 \
  -e SESSION_SECRET="$(openssl rand -hex 32)" \
  -e GEMINI_API_KEY=your-key \
  -v cybridge-data:/app/data \
  cybridge
```

The image builds the frontend with Node in one stage and runs FastAPI in the next, so no
Node is present at runtime. The volume keeps the SQLite file across restarts.

## Platform notes

- **Render / Railway / Fly.io / any container host** — build from the bundled
  `Dockerfile`, health-check path `/api/health`. `PORT` is injected. Set `SESSION_SECRET`
  and `GEMINI_API_KEY` in the dashboard, and mount a volume at `/app/data` so the database
  survives redeploys. Not framed, so `COOKIE_SAMESITE=lax` is recommended.
- **Plain VM** — the commands under *Build and run*, behind nginx or Caddy.

## SQLite persistence caveat

The database is a single SQLite file. On platforms with an **ephemeral filesystem**
(most PaaS free tiers, Cloud Run without a volume) it resets on every restart or redeploy.
For a demo that is fine — the schema and seed data (including the computed Skill-vs-Will
signals) are recreated on boot from `backend/app/schema_sql.py` and `backend/seed/seed.json`. For anything durable, mount a persistent
volume and point `DATABASE_PATH` at it, or migrate to a networked database.

## Not needed at runtime

Node is used only to build the frontend; `frontend/node_modules/` is not in the runtime image,
and the container that ships runs Python alone. Google AI Studio, which can only run
Node, is not a deployment target (see the Architecture Decision in `AGENTS.md`).
