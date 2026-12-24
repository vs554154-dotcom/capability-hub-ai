"""Runtime configuration, read once from the environment (and .env) at import.

Every variable is listed, with its default, in .env.example and DEPLOY.md.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Repo root is two levels up from this file (backend/app/config.py -> repo root).
REPO_ROOT = Path(__file__).resolve().parents[2]

load_dotenv(REPO_ROOT / ".env")

# This backend owns its schema and seed (see schema_sql.py and seed/seed.json) and
# creates the database if it is absent. The older name CAPABILITY_DB_PATH is still
# accepted, so existing deployments keep working.
DB_PATH = Path(
    os.getenv("DATABASE_PATH")
    or os.getenv("CAPABILITY_DB_PATH")
    or (REPO_ROOT / "capability-hub.db")
)

# Seed rows loaded into any table that is still empty on startup.
SEED_PATH = Path(__file__).resolve().parent.parent / "seed" / "seed.json"

# A larger made-up company for demos, added to those rows unless SEED_DEMO_DATA is
# "false" (see seed_data.py).
DEMO_SEED_PATH = SEED_PATH.with_name("demo_seed.json")
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "true").lower() != "false"

# Demo people part-way from a demand to a resume, built by scripts/build_demo_journeys.py.
DEMO_JOURNEYS_PATH = SEED_PATH.with_name("demo_journeys.json")
SEED_DEMO_JOURNEYS = os.getenv("SEED_DEMO_JOURNEYS", "true").lower() != "false"

# Multiple-choice questions per skill, for assessments and knowledge checks.
QUESTION_BANK_PATH = SEED_PATH.with_name("question_bank.json")

# Other names a job description may use for a catalogue skill ("K8s" for Kubernetes).
SKILL_ALIASES_PATH = SEED_PATH.with_name("skill_aliases.json")

# Signs the session cookie. Unset, an insecure development fallback is used and
# startup logs a warning.
SESSION_SECRET = os.getenv("SESSION_SECRET") or "dev-insecure-secret-change-me"
SESSION_SECRET_IS_DEFAULT = not os.getenv("SESSION_SECRET")

# When true the server accepts a bare userId as proof of identity. This is the flag
# that, left on, let anyone open a manager's cockpit with one click. Off by default.
DEMO_MODE = os.getenv("DEMO_MODE", "false").lower() == "true"

# Switching between sample people and resetting the demo, for a presenter's own computer.
# Off by default, and refused from anywhere but this computer (routers/demo.py).
DEMO_TOOLS = os.getenv("DEMO_TOOLS", "false").lower() == "true"

# The orchestrator's own steps (services/orchestrator.py, "Moving cases on"): run in a
# background thread ("thread"), or straight away in the request ("inline", for tests and
# the sample-data builder). The sweep looks over every case every so many seconds for a
# step that is due, after a restart say; 0 turns it off.
ORCHESTRATOR_BACKGROUND = os.getenv("ORCHESTRATOR_BACKGROUND", "thread").lower()
ORCHESTRATOR_SWEEP_SECONDS = int(os.getenv("ORCHESTRATOR_SWEEP_SECONDS", "120") or 0)

# How often this server process writes that it is still alive (services/instances.py).
# Work left by a process silent for six beats is settled: an AI action is reported as
# stopped, an orchestrator step is taken again. 0 turns the beat off (the tests).
INSTANCE_BEAT_SECONDS = float(os.getenv("INSTANCE_BEAT_SECONDS", "5") or 0)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# A second model's opinion on what rules cannot judge: AI-written answer keys, and the
# facts in chat answers (services/second_opinion.py). Off by default: each check is one
# more model request, which a free key's daily quota cannot spare.
SECOND_OPINION = os.getenv("SECOND_OPINION", "off").strip().lower() in ("on", "true", "1", "yes")

# Langfuse (tracing.py): each agent run, its model requests and the verifier's checks as a
# trace, with every name and e-mail address replaced before it leaves the server. Off
# unless both keys are set. LANGFUSE_BASE_URL: Langfuse Cloud EU by default; the US region
# is https://us.cloud.langfuse.com, or the address of your own Langfuse.
LANGFUSE_PUBLIC_KEY = (os.getenv("LANGFUSE_PUBLIC_KEY") or "").strip()
LANGFUSE_SECRET_KEY = (os.getenv("LANGFUSE_SECRET_KEY") or "").strip()
LANGFUSE_BASE_URL = (os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")
                     or "https://cloud.langfuse.com").strip().rstrip("/")


def _positive_seconds(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds, got {raw!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero, got {raw!r}")
    return value


# Upper bound on one Gemini call. Without it a call that never answers holds a
# worker thread indefinitely. It bounds hung calls, not slow ones, so it sits well
# above normal generation time: long reports have been observed to take over 90s.
# A misconfigured value fails at startup rather than silently removing the bound.
GEMINI_TIMEOUT_SECONDS = _positive_seconds("GEMINI_TIMEOUT_SECONDS", 120.0)

# The model every agent uses, and the ones tried in order when Google answers that it
# is overloaded, out of quota or gone. Set the second to an empty string for none.
GEMINI_MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.6-flash"
GEMINI_BACKUP_MODELS = [
    name.strip()
    for name in os.getenv("GEMINI_BACKUP_MODELS", "gemini-3.5-flash,gemini-flash-lite-latest,gemini-3.1-flash-lite").split(",")
    if name.strip() and name.strip() != GEMINI_MODEL
]

# The model asked for a second opinion: by default the first backup model, so it is not
# the one whose answer it checks; SECOND_OPINION_MODEL names another.
SECOND_OPINION_MODEL = os.getenv("SECOND_OPINION_MODEL") or (GEMINI_BACKUP_MODELS[0] if GEMINI_BACKUP_MODELS else GEMINI_MODEL)
SECOND_OPINION_SECONDS = 30.0

SESSION_COOKIE_NAME = "chub_sid"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 8  # 8 hours

# Local/on-prem: plain HTTP, so Secure must be off and SameSite=lax.
IS_HTTPS_DEPLOY = (
    os.getenv("NODE_ENV") == "production"
    or (os.getenv("APP_URL") or "").startswith("https://")
)

# Session cookie SameSite policy. Embedding the app in a cross-site iframe needs
# "none"; a standalone deployment is better served by the
# stricter "lax". Defaults to "none" on HTTPS, "lax" otherwise; COOKIE_SAMESITE
# overrides. Browsers reject SameSite=None without Secure, so "none" forces Secure.
_samesite = (os.getenv("COOKIE_SAMESITE") or "").strip().lower()
COOKIE_SAMESITE = _samesite if _samesite in ("lax", "strict", "none") else (
    "none" if IS_HTTPS_DEPLOY else "lax"
)
COOKIE_SECURE = IS_HTTPS_DEPLOY or COOKIE_SAMESITE == "none"

PORT = int(os.getenv("PORT", "8000"))

# Vite dev server origin, allowed through CORS with credentials so the React app can
# hold a session while running on its own port.
DEV_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

# Built frontend - the public web root. Everything under it is served to any
# browser, so nothing private may live here. Overridable so tests can point it at
# a controlled tree.
DIST_DIR = Path(os.getenv("DIST_DIR") or (REPO_ROOT / "frontend" / "dist"))

# Files that exist for gated endpoints only (e.g. the Leadership source download).
# Deliberately outside frontend/, whose public/ and dist/ are served to everyone.
PRIVATE_DIR = Path(os.getenv("PRIVATE_DIR") or (REPO_ROOT / "private"))
