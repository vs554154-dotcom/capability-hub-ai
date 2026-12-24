"""Versioned schema migrations.

The schema version is SQLite's built-in `PRAGMA user_version`. Each migration below
moves the database from version N-1 to N, inside one transaction that also records
the new version - so a migration either applies completely or not at all, and a
database can never claim a version whose changes it does not have.

To change the schema, append a Migration with the next version number. Never edit
schema_sql.py: it is the frozen version-1 baseline, and editing it would make new
databases differ from upgraded ones (test_migrations.py enforces this).

Guarantees, each covered by a test:
  * an empty database is built to the latest version;
  * any older database - including one built by any version of the Node server,
    which added 20 columns over time with ALTER TABLE - is upgraded in place, with
    its rows kept and new columns given their defaults;
  * migrating twice changes nothing;
  * a failing migration leaves the database exactly as it was;
  * a migration that would introduce a foreign-key violation is rolled back;
  * a database newer than this code is refused instead of being misread.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable, Sequence

from .schema_sql import SCHEMA_STATEMENTS


class MigrationError(RuntimeError):
    """The database cannot be brought to the schema this code expects."""


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    apply: Callable[[sqlite3.Connection], None]


# --------------------------------------------------------------------------- #
# Migrations
# --------------------------------------------------------------------------- #

def _baseline(conn: sqlite3.Connection) -> None:
    """Bring any database to the version-1 schema in schema_sql.py.

    Missing tables are created. Then each table is compared column by column with
    the baseline and anything missing is added, with the type and default the
    baseline declares. That covers every historical shape at once - an empty file,
    a database this backend built, and a Node-built database from before any of its
    ALTER TABLE statements ran - without listing them one by one.
    """
    for statement in SCHEMA_STATEMENTS:
        conn.execute(statement)

    reference = sqlite3.connect(":memory:")
    try:
        for statement in SCHEMA_STATEMENTS:
            reference.execute(statement)
        tables = [r[0] for r in reference.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )]
        for table in tables:
            present = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
            for _cid, name, col_type, notnull, default, pk in reference.execute(
                f'PRAGMA table_info("{table}")'
            ):
                if name in present:
                    continue
                if pk:
                    raise MigrationError(
                        f"{table}.{name} is part of the primary key and cannot be added "
                        "to an existing table."
                    )
                if notnull and default is None:
                    raise MigrationError(
                        f"{table}.{name} is NOT NULL with no default, so existing rows "
                        "would have no value for it."
                    )
                ddl = f'ALTER TABLE "{table}" ADD COLUMN "{name}" {col_type}'
                if notnull:
                    ddl += " NOT NULL"
                if default is not None:
                    ddl += f" DEFAULT {default}"
                conn.execute(ddl)
    finally:
        reference.close()


def _sessions(conn: sqlite3.Connection) -> None:
    """Session records kept in the database, so signing out ends a session."""
    conn.execute(
        """CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            createdAt TEXT NOT NULL,
            expiresAt TEXT NOT NULL,
            revokedAt TEXT,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE
        )"""
    )
    conn.execute("CREATE INDEX idx_sessions_user ON sessions(userId)")


def _rate_limits(conn: sqlite3.Connection) -> None:
    """Sign-in attempt counters, shared by every process using the database."""
    conn.execute(
        """CREATE TABLE rate_limits (
            key TEXT PRIMARY KEY,
            windowStart REAL NOT NULL,
            count INTEGER NOT NULL
        )"""
    )


def _eri_snapshots(conn: sqlite3.Connection) -> None:
    """One Enterprise Readiness Index reading per day, the history behind its trend."""
    conn.execute(
        """CREATE TABLE eri_snapshots (
            day TEXT PRIMARY KEY,
            eri INTEGER NOT NULL,
            coverage INTEGER NOT NULL,
            recordedAt TEXT NOT NULL
        )"""
    )


def _fix_seeded_title(conn: sqlite3.Connection) -> None:
    """The seed gave one employee the title "Senior Senior Software Engineer". Only
    that exact value is corrected, so a title someone has since changed is left alone."""
    conn.execute(
        "UPDATE users SET title = 'Senior Software Engineer' "
        "WHERE title = 'Senior Senior Software Engineer'"
    )


def _skillgap_assessments(conn: sqlite3.Connection) -> None:
    """Level-1 SkillGap assessments: the questions asked, the answers given and the
    scores the server gave them. `content` holds the questions with their answer key."""
    conn.execute(
        """CREATE TABLE skillgap_assessments (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            demandId TEXT,
            mode TEXT NOT NULL,
            roleTitle TEXT NOT NULL,
            content TEXT NOT NULL,
            answers TEXT NOT NULL DEFAULT '{}',
            evaluations TEXT NOT NULL DEFAULT '{}',
            result TEXT,
            status TEXT NOT NULL DEFAULT 'in_progress',
            createdAt TEXT NOT NULL,
            completedAt TEXT,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE
        )"""
    )
    conn.execute("CREATE INDEX idx_skillgap_user ON skillgap_assessments(userId, status)")


def _sign_in_codes(conn: sqlite3.Connection) -> None:
    """One-time sign-in codes: how an account is opened, or a forgotten password
    replaced. Only a digest of each code is kept, never the code itself."""
    conn.execute(
        """CREATE TABLE sign_in_codes (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            codeDigest TEXT NOT NULL UNIQUE,
            createdBy TEXT,
            createdAt TEXT NOT NULL,
            expiresAt TEXT NOT NULL,
            usedAt TEXT,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE
        )"""
    )
    conn.execute("CREATE INDEX idx_sign_in_codes_user ON sign_in_codes(userId)")


def _agent_runs(conn: sqlite3.Connection) -> None:
    """Every agent run the orchestrator started: about whom and which project, who asked,
    how it ended, whether the model answered or the agent fell back, and a short summary
    of what went in and came out (services/orchestrator.py)."""
    conn.execute(
        """CREATE TABLE agent_runs (
            id TEXT PRIMARY KEY,
            agent TEXT NOT NULL,
            userId TEXT,
            demandId TEXT,
            triggeredBy TEXT,
            status TEXT NOT NULL,
            startedAt TEXT NOT NULL,
            finishedAt TEXT NOT NULL,
            aiCalls INTEGER NOT NULL DEFAULT 0,
            aiAnswered INTEGER NOT NULL DEFAULT 0,
            usedFallback INTEGER NOT NULL DEFAULT 0,
            overrideReason TEXT,
            input TEXT NOT NULL DEFAULT '{}',
            output TEXT NOT NULL DEFAULT '{}',
            message TEXT,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (triggeredBy) REFERENCES users(id) ON DELETE SET NULL
        )"""
    )
    conn.execute("CREATE INDEX idx_agent_runs_case ON agent_runs(userId, demandId, startedAt)")
    conn.execute("CREATE INDEX idx_agent_runs_started ON agent_runs(startedAt)")


def _run_verdicts(conn: sqlite3.Connection) -> None:
    """The verifier's verdict on each agent run, and every check it made
    (services/verifier.py). Runs recorded before it have none."""
    conn.execute("ALTER TABLE agent_runs ADD COLUMN verdict TEXT")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN checks TEXT NOT NULL DEFAULT '[]'")


def _run_reviews(conn: sqlite3.Connection) -> None:
    """Who checked an output the verifier marked "needs review", when, and what they found:
    until someone has, the case's next step waits (the hard stop)."""
    conn.execute("ALTER TABLE agent_runs ADD COLUMN reviewedBy TEXT")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN reviewedAt TEXT")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN reviewNote TEXT")


def _case_steps(conn: sqlite3.Connection) -> None:
    """The steps the orchestrator takes by itself on a case: drafting a learning track,
    drafting the post-training check, telling the person. One row per step and moment,
    so no step is taken twice, by any worker; with its state while it runs."""
    conn.execute(
        """CREATE TABLE case_steps (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            demandId TEXT NOT NULL,
            step TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 1,
            startedAt TEXT NOT NULL,
            finishedAt TEXT,
            message TEXT,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE
        )"""
    )
    conn.execute("CREATE INDEX idx_case_steps_case ON case_steps(userId, demandId)")


def _agent_jobs(conn: sqlite3.Connection) -> None:
    """AI actions a person started, done in the background: what each is doing now, and
    its answer (or refusal), which only the person who started it may read. Kept a day."""
    conn.execute(
        """CREATE TABLE agent_jobs (
            id TEXT PRIMARY KEY,
            action TEXT NOT NULL,
            ownerId TEXT NOT NULL,
            userId TEXT,
            status TEXT NOT NULL,
            stage TEXT,
            createdAt TEXT NOT NULL,
            startedAt TEXT,
            finishedAt TEXT,
            result TEXT,
            errorStatus INTEGER,
            FOREIGN KEY (ownerId) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE SET NULL
        )"""
    )
    conn.execute("CREATE INDEX idx_agent_jobs_owner ON agent_jobs(ownerId, createdAt)")
    conn.execute("CREATE INDEX idx_agent_jobs_status ON agent_jobs(status, createdAt)")


def _certifications(conn: sqlite3.Connection) -> None:
    """Certifications people hold: what, from whom, when issued and until when valid, and
    the manager's verification. Certification health in the readiness index is read here."""
    conn.execute(
        """CREATE TABLE certifications (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            name TEXT NOT NULL,
            issuer TEXT NOT NULL,
            skillId TEXT,
            credentialId TEXT,
            credentialUrl TEXT,
            issuedOn TEXT NOT NULL,
            expiresOn TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            submittedAt TEXT NOT NULL,
            reviewedBy TEXT,
            reviewComment TEXT,
            reviewedAt TEXT,
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (skillId) REFERENCES skills(id) ON DELETE SET NULL,
            FOREIGN KEY (reviewedBy) REFERENCES users(id) ON DELETE SET NULL
        )"""
    )
    conn.execute("CREATE INDEX idx_certifications_user ON certifications(userId)")
    conn.execute("CREATE INDEX idx_certifications_status ON certifications(status, expiresOn)")


def _client_decisions(conn: sqlite3.Connection) -> None:
    """The client's decision on a case once it has the resume: the person started on the
    project (and on which day), or was not selected. One per case. Time to deployment is
    read from here."""
    conn.execute(
        """CREATE TABLE client_decisions (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            demandId TEXT NOT NULL,
            outcome TEXT NOT NULL,
            startedOn TEXT,
            note TEXT,
            recordedBy TEXT,
            recordedAt TEXT NOT NULL,
            UNIQUE (userId, demandId),
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (demandId) REFERENCES project_demands(id) ON DELETE CASCADE,
            FOREIGN KEY (recordedBy) REFERENCES users(id) ON DELETE SET NULL
        )"""
    )


def _run_traces(conn: sqlite3.Connection) -> None:
    """Where a run is in Langfuse, when tracing was on for it: its trace and its own
    observation, so the Workflow page can link to it and a person's check is scored on it."""
    conn.execute("ALTER TABLE agent_runs ADD COLUMN traceId TEXT")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN traceObservationId TEXT")


def _server_instances(conn: sqlite3.Connection) -> None:
    """Which server process took on each piece of background work, and when each process
    last said it was alive, so the work of one that stopped (a restart, a crash) is
    settled soon after, not left under way."""
    conn.execute(
        """CREATE TABLE server_instances (
            id TEXT PRIMARY KEY,
            startedAt TEXT NOT NULL,
            beatAt TEXT NOT NULL
        )"""
    )
    conn.execute("ALTER TABLE agent_jobs ADD COLUMN instanceId TEXT")
    conn.execute("ALTER TABLE case_steps ADD COLUMN instanceId TEXT")
    conn.execute("CREATE INDEX idx_case_steps_status ON case_steps(status)")


def _first_capture(conn: sqlite3.Connection) -> None:
    """When each baseline was first captured. `capturedAt` moves on with every later
    capture (a repeat handoff, a learning track for the project), so the project captured
    last is a person's active one; `firstCapturedAt` is set when the row is written and
    never moves, and the time to readiness and the time to deployment count from it.

    Rows already there get the first successful handoff or project-track run of their
    case, since either one captures the baselines, or their own `capturedAt` when that is
    earlier or no such run was recorded."""
    conn.execute("ALTER TABLE skill_baselines ADD COLUMN firstCapturedAt TEXT")
    conn.execute(
        """UPDATE skill_baselines SET firstCapturedAt = MIN(capturedAt, COALESCE((
               SELECT MIN(r.startedAt) FROM agent_runs r
                WHERE r.userId = skill_baselines.userId AND r.demandId = skill_baselines.demandId
                  AND r.agent IN ('handoff', 'track_assigner') AND r.status = 'succeeded'
           ), capturedAt))"""
    )


def _client_interviews(conn: sqlite3.Connection) -> None:
    """The client interview on a case, as a manager heard it from the client: the day it
    was held, passed or not, what the client said and the skills they found weak (a JSON
    list of names). One per case, recorded before the client's decision. `readRunId` is
    the reading of the client's e-mail the entry started from, when one was used."""
    conn.execute(
        """CREATE TABLE client_interviews (
            id TEXT PRIMARY KEY,
            userId TEXT NOT NULL,
            demandId TEXT NOT NULL,
            heldOn TEXT NOT NULL,
            outcome TEXT NOT NULL,
            feedback TEXT,
            weakSkills TEXT NOT NULL DEFAULT '[]',
            readRunId TEXT,
            recordedBy TEXT,
            recordedAt TEXT NOT NULL,
            UNIQUE (userId, demandId),
            FOREIGN KEY (userId) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (demandId) REFERENCES project_demands(id) ON DELETE CASCADE,
            FOREIGN KEY (recordedBy) REFERENCES users(id) ON DELETE SET NULL
        )"""
    )


MIGRATIONS: list[Migration] = [
    Migration(
        1,
        "Baseline: create all 12 tables and add any column an older database lacks",
        _baseline,
    ),
    Migration(2, "Sessions table: database-backed sign-in sessions", _sessions),
    Migration(3, "Rate-limit table: sign-in attempt counters shared across processes", _rate_limits),
    Migration(4, "ERI snapshots: one readiness reading per day, for its trend", _eri_snapshots),
    Migration(5, "Data: correct a duplicated word in one seeded job title", _fix_seeded_title),
    Migration(6, "SkillGap assessments: server-scored results the later agents read", _skillgap_assessments),
    Migration(7, "Sign-in codes: one-time codes that open an account or replace a password", _sign_in_codes),
    Migration(8, "Agent runs: what the orchestrator ran, for whom, and how it ended", _agent_runs),
    Migration(9, "Verdicts: the verifier's checks on each agent run", _run_verdicts),
    Migration(10, "Case steps: what the orchestrator does by itself, done once", _case_steps),
    Migration(11, "Agent jobs: AI actions people start, done in the background", _agent_jobs),
    Migration(12, "Run reviews: who checked an output marked needs review, before the case moves on", _run_reviews),
    Migration(13, "Certifications: what people hold, until when, and who verified it", _certifications),
    Migration(14, "Client decisions: started on the project, or not selected, once the client has the resume",
              _client_decisions),
    Migration(15, "Run traces: where each agent run is in Langfuse, when tracing is on", _run_traces),
    Migration(16, "Baselines: when each was first captured, which the time to readiness and to deployment count from",
              _first_capture),
    Migration(17, "Client interviews: passed or not, on which day, and what the client said", _client_interviews),
    Migration(18, "Server instances: which process took on background work, so a restart settles it",
              _server_instances),
]

LATEST_VERSION = max(m.version for m in MIGRATIONS)


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #

def current_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _foreign_key_violations(conn: sqlite3.Connection) -> set[tuple]:
    return {tuple(row) for row in conn.execute("PRAGMA foreign_key_check").fetchall()}


def migrate(
    conn: sqlite3.Connection, migrations: Sequence[Migration] = MIGRATIONS
) -> list[int]:
    """Apply every migration newer than the database, in order. Returns the versions
    applied (empty if the database was already current).

    `conn` must be in autocommit mode (isolation_level=None) so that each migration's
    transaction is controlled explicitly here.
    """
    if conn.isolation_level is not None:
        raise ValueError("migrate() needs a connection opened with isolation_level=None")

    ordered = sorted(migrations, key=lambda m: m.version)
    known = ordered[-1].version if ordered else 0
    if current_version(conn) > known:
        raise MigrationError(
            f"This database is at schema version {current_version(conn)}, newer than the "
            f"{known} this code knows. It was migrated by a newer release; run that "
            "release, or restore a backup taken before the upgrade."
        )

    applied: list[int] = []
    for migration in ordered:
        # IMMEDIATE takes the write lock up front. The version is then re-read under
        # that lock, so two processes starting together cannot both apply it.
        conn.execute("BEGIN IMMEDIATE")
        try:
            if migration.version <= current_version(conn):
                conn.execute("ROLLBACK")
                continue
            before = _foreign_key_violations(conn)
            migration.apply(conn)
            introduced = _foreign_key_violations(conn) - before
            if introduced:
                raise MigrationError(
                    f"Migration {migration.version} would leave {len(introduced)} row(s) "
                    "violating foreign keys; it was rolled back."
                )
            conn.execute(f"PRAGMA user_version = {int(migration.version)}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        applied.append(migration.version)
    return applied
