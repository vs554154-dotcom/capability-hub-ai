"""Langfuse: each agent run as a trace, to look at, compare and score outside the app.

Off unless LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are both set. When on, every run
the orchestrator records (`orchestrator.run`) becomes an observation in Langfuse:

    the run            named after the agent, with what went in and what came out (the
                       same short summaries agent_runs keeps), how it ended, and ids for
                       the person and project it was about;
    model requests     one generation each, through LangChain (`ai._ask`): the model, the
                       messages, the answer, the tokens, and any request that failed;
    scores             the verifier's verdict ("verifier": passed, fixed or needs_review),
                       the share of its checks that passed, whether the run fell back to
                       its answer from records, and later a person's check of an output
                       marked needs review ("person_check").

A run started inside another run (an automatic step and the agent it drafts with, say) is
part of the outer run's trace. A case's runs share a Langfuse session
(`case:<person id>:<project id>`), so one person's way through one project reads as one
thread there.

Nobody's name leaves the server: before Langfuse sees an input, output, metadata or
comment, every e-mail address and every user's name (whole, and each part of three
letters or more) is replaced (`mask`). If the names cannot be read, the value is withheld
instead. Trace-level fields (user, session, tags, trace name) carry ids and labels only.

Tracing never changes or stops the work: every call here is guarded, and the Langfuse
client sends in the background. Our own records (agent_runs, the verifier's checks) stay
the source of truth; Langfuse is a second place to look at them, with the model requests
beside them.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from typing import Any, Iterator

from . import config

logger = logging.getLogger("cybridge.tracing")

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
MIN_PART = 3                    # name parts shorter than this are left (initials, "Li")
NAMES_FOR_SECONDS = 60.0        # how long the list of names is kept before it is read again
DEEPEST = 40                    # nesting past this is withheld rather than walked
WITHHELD = "[withheld]"

_lock = threading.Lock()
_client: Any = None
_tried = False
_project_id: str | None = None

_names_lock = threading.Lock()
_names: tuple[float, "_People"] | None = None


def enabled() -> bool:
    return bool(config.LANGFUSE_PUBLIC_KEY and config.LANGFUSE_SECRET_KEY)


def status() -> dict[str, Any]:
    """For the Workflow page: whether runs are traced, and where to."""
    return {"on": enabled(), "where": config.LANGFUSE_BASE_URL if enabled() else None,
            "connected": _project_id is not None}


# --------------------------------------------------------------------------- #
# The client
# --------------------------------------------------------------------------- #

def client() -> Any:
    """The Langfuse client, made on first use; None when tracing is off or could not start."""
    global _client, _tried
    if not enabled():
        return None
    if _client is not None or _tried:
        return _client
    with _lock:
        if _client is None and not _tried:
            _tried = True
            try:
                from langfuse import Langfuse
                _client = Langfuse(
                    public_key=config.LANGFUSE_PUBLIC_KEY, secret_key=config.LANGFUSE_SECRET_KEY,
                    base_url=config.LANGFUSE_BASE_URL, mask=mask,
                )
                threading.Thread(target=_find_project, args=(_client,), name="langfuse-project", daemon=True).start()
                logger.info("Langfuse tracing is on: agent runs go to %s, with names hidden.", config.LANGFUSE_BASE_URL)
            except Exception:
                logger.exception("Langfuse could not be started; agent runs are not traced.")
                _client = None
    return _client


def _find_project(langfuse: Any) -> None:
    """Ask Langfuse which project the keys belong to: it says the keys work, and gives the
    project id a link to a trace needs."""
    global _project_id
    try:
        found = langfuse.api.projects.get()
        _project_id = found.data[0].id if found.data else None
        if _project_id:
            logger.info("Langfuse accepted the keys.")
        else:
            logger.warning("Langfuse answered, but the keys belong to no project.")
    except Exception as exc:
        code = getattr(exc, "status_code", None)
        logger.warning("Langfuse did not accept the keys or could not be reached (%s%s); traces may not arrive.",
                       type(exc).__name__, f" {code}" if code else "")


def start() -> None:
    """At startup: make the client now, so the keys are checked before the first run."""
    client()


def flush() -> None:
    c = _client
    if c is not None:
        try:
            c.flush()
        except Exception:
            logger.exception("Could not send the last traces to Langfuse.")


def shutdown() -> None:
    """Send what is waiting and stop the client's threads (at server shutdown)."""
    c = _client
    if c is not None:
        try:
            c.shutdown()
        except Exception:
            logger.exception("Could not shut the Langfuse client down cleanly.")


def reset() -> None:
    """Forget the client and the names (tests, or after the keys change)."""
    global _client, _tried, _project_id, _names
    with _lock:
        old, _client, _tried, _project_id = _client, None, False, None
    with _names_lock:
        _names = None
    if old is not None:
        try:
            old.shutdown()
        except Exception:
            logger.exception("Could not shut the Langfuse client down cleanly.")


def trace_url(trace_id: str | None) -> str | None:
    """Where a run's trace is in Langfuse, once Langfuse has said which project it is."""
    if not trace_id or not enabled() or not _project_id:
        return None
    return f"{config.LANGFUSE_BASE_URL}/project/{_project_id}/traces/{trace_id}"


# --------------------------------------------------------------------------- #
# Hiding names
# --------------------------------------------------------------------------- #

class _People:
    def __init__(self, users: list[dict[str, Any]]) -> None:
        whole: dict[str, str] = {}
        parts: set[str] = set()
        for user in users:
            name = " ".join(str(user.get("name") or "").split())
            if not name:
                continue
            whole[name.lower()] = str(user.get("id") or "")
            parts.update(p for p in re.split(r"[\s\-]+", name) if len(p.strip(".'")) >= MIN_PART)
        self.ids = whole
        self.whole = self._pattern((r"\s+".join(map(re.escape, n.split(" "))) for n in whole), re.IGNORECASE)
        self.parts = self._pattern((re.escape(p) for p in parts), 0)

    @staticmethod
    def _pattern(alternatives: Iterator[str], flags: int) -> re.Pattern[str] | None:
        # Longest first, so "Ana Maria" is taken before "Ana".
        listed = sorted(set(alternatives), key=len, reverse=True)
        return re.compile(r"(?<!\w)(?:" + "|".join(listed) + r")(?!\w)", flags) if listed else None

    def hide(self, text: str) -> str:
        text = EMAIL.sub("[email]", text)
        if self.whole is not None:
            text = self.whole.sub(lambda m: f"[person {self.ids.get(' '.join(m.group(0).lower().split()), '')}]"
                                  .replace(" ]", "]"), text)
        if self.parts is not None:
            text = self.parts.sub("[person]", text)
        return text


def _people() -> _People:
    """Everyone's name, read at most once a minute. Raises if they cannot be read, so the
    value is withheld rather than sent with names in it."""
    global _names
    cached = _names
    if cached and time.monotonic() - cached[0] < NAMES_FOR_SECONDS:
        return cached[1]
    with _names_lock:
        cached = _names
        if cached and time.monotonic() - cached[0] < NAMES_FOR_SECONDS:
            return cached[1]
        from .repositories import users
        people = _People(users.get_users())
        _names = (time.monotonic(), people)
        return people


def _plain(value: Any) -> Any:
    """Something Langfuse would send that is not plain data (a LangChain message, a model
    object, a date), as plain data, so its text can be masked."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    for dump in ("model_dump", "dict"):
        method = getattr(value, dump, None)
        if callable(method):
            try:
                return method()
            except Exception:
                pass
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return str(value)


def _walk(value: Any, people: _People, depth: int) -> Any:
    if depth > DEEPEST:
        return WITHHELD
    if isinstance(value, str):
        return people.hide(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        return {(people.hide(k) if isinstance(k, str) else k): _walk(v, people, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_walk(v, people, depth + 1) for v in value]
    plain = _plain(value)
    return people.hide(plain) if isinstance(plain, str) else _walk(plain, people, depth + 1)


def mask(*, data: Any, **_: Any) -> Any:
    """Langfuse's mask: called on every input, output and metadata before it is sent.
    If it raises, Langfuse withholds the value."""
    return _walk(data, _people(), 0)


def hidden(text: str | None) -> str | None:
    """A comment or message, masked; withheld if the names cannot be read."""
    if not text:
        return text
    try:
        return _people().hide(text)
    except Exception:
        logger.exception("Could not read the names to hide; the text is withheld from Langfuse.")
        return WITHHELD


# --------------------------------------------------------------------------- #
# Runs
# --------------------------------------------------------------------------- #

LEVEL = {"succeeded": "DEFAULT", "refused": "WARNING", "cancelled": "WARNING"}


class Run:
    """One agent run's observation: how it ended, then the verifier's scores. Does
    nothing when the run is not traced."""

    def __init__(self, span: Any = None) -> None:
        self._span = span
        self.trace_id: str | None = getattr(span, "trace_id", None) if span is not None else None
        self.observation_id: str | None = getattr(span, "id", None) if span is not None else None

    def end(self, *, status: str, output: dict[str, Any] | None, message: str | None, verdict: str | None,
            checks: list[dict[str, Any]], ai_calls: int, ai_answered: int, fallback: bool,
            override: str | None) -> None:
        if self._span is None:
            return
        try:
            self._span.update(
                output=output or {}, level=LEVEL.get(status, "ERROR"),
                status_message=hidden(message) if message else None,
                metadata={"status": status, "verdict": verdict, "modelRequests": ai_calls,
                          "modelAnswers": ai_answered, "fellBack": fallback, "ruleSetAsideBecause": override},
            )
        except Exception:
            logger.exception("Could not finish a run's Langfuse observation.")
        if verdict:
            found = [c for c in checks if c.get("result") != "pass"]
            self.score("verifier", verdict, "CATEGORICAL",
                       "; ".join(f"{c.get('name')}: {c.get('detail')}" for c in found) or "Every check held.")
            if checks:
                passed = len(checks) - len(found)
                self.score("verifier_checks_passed", round(passed / len(checks), 4), "NUMERIC",
                           f"{passed} of {len(checks)} checks passed.")
        if ai_calls:
            self.score("fell_back", 1 if fallback else 0, "BOOLEAN",
                       f"{ai_answered} of {ai_calls} model requests answered.")

    def score(self, name: str, value: Any, data_type: str, comment: str | None = None) -> None:
        score(self.trace_id, self.observation_id, name, value, data_type, comment)


NOT_TRACED = Run()


def score(trace_id: str | None, observation_id: str | None, name: str, value: Any, data_type: str,
          comment: str | None = None) -> None:
    c = client()
    if c is None or not trace_id:
        return
    try:
        c.create_score(name=name, value=value, trace_id=trace_id, observation_id=observation_id,
                       data_type=data_type, comment=hidden(comment))
    except Exception:
        logger.exception("Could not send the %s score to Langfuse.", name)


def person_checked(trace_id: str | None, observation_id: str | None, note: str) -> None:
    """A person checked an output the verifier marked needs review: a score on its run."""
    score(trace_id, observation_id, "person_check", "checked", "CATEGORICAL", note)


@contextmanager
def agent_run(*, name: str, agent: str, group: str | None, kind: str | None, actor_id: str | None,
              user_id: str | None, demand_id: str | None, inputs: dict[str, Any] | None) -> Iterator[Run]:
    """Trace one agent run: the model requests made inside the block (in this thread)
    become its generations. Yields NOT_TRACED when tracing is off or cannot start."""
    c = client()
    if c is None:
        yield NOT_TRACED
        return
    stack = ExitStack()
    run = NOT_TRACED
    try:
        from langfuse import propagate_attributes
        about = {"agent": agent, "about": user_id, "project": demand_id, "startedBy": actor_id or "orchestrator"}
        stack.enter_context(propagate_attributes(
            user_id=user_id or actor_id or None,
            session_id=f"case:{user_id}:{demand_id}" if user_id and demand_id else None,
            tags=[t for t in (group, kind, None if actor_id else "automatic") if t],
            trace_name=name,
            metadata={k: v for k, v in about.items() if v},
        ))
        span = stack.enter_context(c.start_as_current_observation(
            name=name, as_type="agent" if kind == "ai" else "span", input=inputs or {},
            metadata={"agent": agent, "group": group, "kind": kind},
        ))
        run = Run(span)
    except Exception:
        logger.exception("Could not start a Langfuse trace; the run goes on untraced.")
        _close(stack)
        stack, run = ExitStack(), NOT_TRACED
    try:
        yield run
    finally:
        _close(stack)


def _close(stack: ExitStack) -> None:
    try:
        stack.close()
    except Exception:
        logger.exception("Could not close a Langfuse observation.")


def callbacks() -> list[Any]:
    """LangChain callbacks that make a model request a generation in the current run's
    trace; none when tracing is off."""
    if client() is None:
        return []
    try:
        from langfuse.langchain import CallbackHandler
        return [CallbackHandler(public_key=config.LANGFUSE_PUBLIC_KEY)]
    except Exception:
        logger.exception("Could not make the Langfuse callback; this model request is not traced.")
        return []
