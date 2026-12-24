"""AI actions a person starts, done in the background.

An AI action (a Level-1 test, a grade, a chat answer, a briefing, a post-training check,
a job description read, a client resume) can wait on a model for up to
GEMINI_TIMEOUT_SECONDS. A request that asks for it (`Prefer: respond-async`) is answered
at once with a job; a worker thread does the action - through the orchestrator, so it is
an agent run like any other, ruled, recorded and verified - and keeps in `agent_jobs`
what it is doing now and, at the end, the answer the request would have given, or its
refusal. The screen asks for the job every second or so and shows that progress; only
the person who started a job may read it.

So nobody holds a request open for the model, several actions run side by side (a
manager's briefings on three people at once), and a person may go elsewhere in the app
and find the answer when they come back. A request that does not ask is answered in the
request, as before.

What a job says it is doing is real: the action, the model being asked (and that the
first was busy, when it was), the verifier's checks, a second model's opinion. There is
no percentage: nothing knows how far through its answer a model is.

Limits: the workers are threads in this process, like the orchestrator's own steps. A
restart drops a job under way. Each job carries the id of the process that took it on
(services/instances.py): when that process stops, the job is reported as stopped, at once
on a clean stop and within GONE_AFTER_SECONDS after a crash, and the person starts it
again. A job under way longer than any action can take (LOST_AFTER_SECONDS) is reported
as stopped too, whatever its process.
"""
from __future__ import annotations

import contextvars
import json
import logging
import queue
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .. import ai, config
from ..errors import DomainError, NotFound
from ..repositories import agent_jobs
from ..repositories._common import iso
from . import instances
from .talent import JD_SECONDS

logger = logging.getLogger("cybridge.jobs")

# What each action is, in the words the person waiting sees.
ACTIONS: dict[str, str] = {
    "read_jd": "Reading the job description",
    "build_assessment": "Writing the Level-1 questions",
    "grade_answer": "Grading the answer",
    "chat": "Writing the answer",
    "insight": "Writing the briefing",
    "post_check": "Running the post-training check",
    "client_resume": "Writing the client resume",
    "grade_answers": "Grading the answers",
    "read_interview": "Reading the client's e-mail",
}
# The actions a second model may check (services/second_opinion.py) when it is on.
SECOND_OPINION_ACTIONS = {"build_assessment", "chat", "insight"}

WORKERS = 8                # actions done at once in this process; the rest wait their turn
PER_PERSON = 5             # actions one person may have under way at once
KEEP_HOURS = 24            # a finished job's answer is kept this long for the person
# Longer than any action can take: the model's bound, a second opinion's, and room for
# the records. A job still under way after this was dropped by a restart.
LOST_AFTER_SECONDS = max(600.0, 2 * (config.GEMINI_TIMEOUT_SECONDS + config.SECOND_OPINION_SECONDS) + 60)

WAITING = "Waiting for a free worker"
STOPPED = instances.JOB_STOPPED
CANCELLED = {"error": "Stopped before it finished.", "cancelled": True}
CANCELLED_STATUS = 499       # "the client closed the request": the person stopped it


class TooMany(DomainError):
    status_code = 429


_current: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("job", default=None)
_queue: queue.Queue[tuple[str, Callable[[], Any]]] = queue.Queue()
_lock = threading.Lock()
_threads: list[threading.Thread] = []


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(moment.replace("Z", "+00:00")) if moment else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Starting and doing
# --------------------------------------------------------------------------- #

def start(action: str, owner: dict[str, Any], work: Callable[[], Any], *, user_id: str | None = None) -> dict[str, Any]:
    """Queue `work` as `owner`'s job and return the job. `work` returns what the request
    would have answered; a refusal it raises is kept as the job's error."""
    if action not in ACTIONS:
        raise ValueError(f"Unknown action {action!r}.")
    now = _now()
    agent_jobs.purge(iso(now - timedelta(hours=KEEP_HOURS)))
    if agent_jobs.unfinished_count(owner["id"], iso(now - timedelta(seconds=LOST_AFTER_SECONDS))) >= PER_PERSON:
        raise TooMany(f"You already have {PER_PERSON} AI actions under way. Wait for one to finish.")
    job_id = "job_" + secrets.token_hex(8)
    agent_jobs.create(job_id, action, owner["id"], user_id, WAITING, iso(now), instances.here())
    if config.ORCHESTRATOR_BACKGROUND == "inline":
        _do(job_id, work)
    else:
        _start_workers()
        _queue.put((job_id, work))
    return get(owner, job_id)


def _do(job_id: str, work: Callable[[], Any]) -> None:
    """Do one job and keep its answer. Never raises: it runs on a worker thread."""
    job = agent_jobs.get(job_id)
    if not job:
        return
    doing = ACTIONS[job["action"]]
    token = _current.set({"id": job_id, "doing": doing})
    try:
        if not agent_jobs.started(job_id, doing, iso(_now())):
            return                                  # stopped while it waited: never started
        status, error_status = "succeeded", None
        try:
            with ai.watching(_on_model):
                body = work()
        except ai.Stop:
            agent_jobs.work_ended(job_id)           # stopped: nothing was kept
            return
        except DomainError as refused:
            status, error_status, body = "failed", refused.status_code, {"error": refused.message, **refused.extra}
        except Exception:
            logger.exception("The %s job %s failed.", job["action"], job_id)
            status, error_status, body = "failed", 500, {"error": "Something went wrong while doing this. Try again."}
        agent_jobs.finish(job_id, status, json.dumps(body, default=str), error_status, iso(_now()))
    except Exception:
        logger.exception("Could not keep the answer of job %s.", job_id)
    finally:
        _current.reset(token)


def say(doing: str) -> None:
    """What the job is doing now, for the person waiting. Nothing outside a job."""
    job = _current.get()
    if job:
        job["doing"] = doing
        agent_jobs.stage(job["id"], doing)


def _on_model(model: str, attempt: int, answered: bool) -> None:
    """Before each model request, and once it has answered: stop if the person stopped
    the job (before anything is kept), else say which model is being asked."""
    job = _current.get()
    if not job:
        return
    if agent_jobs.cancelled(job["id"]):
        raise ai.Stop()
    if not answered:
        how = f"asking the AI ({model})" if attempt == 0 else f"the AI was busy, asking another model ({model})"
        agent_jobs.stage(job["id"], f"{job['doing']} · {how}")


def cancel(owner: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Stop the person's job. One not started never starts; one under way stops before
    the model's answer is used, so nothing of it is kept, and the person stops waiting
    now. One already done is left as it is, and returned with its answer."""
    job = agent_jobs.get(job_id) if isinstance(job_id, str) else None
    if not job or job["ownerId"] != owner["id"]:
        raise NotFound("There is no such AI action.")
    if public(job, with_answer=False)["status"] in ("queued", "running"):
        agent_jobs.cancel(job_id, json.dumps(CANCELLED), iso(_now()))
    return get(owner, job_id)


def _worker() -> None:
    while True:
        job_id, work = _queue.get()
        try:
            _do(job_id, work)
        finally:
            _queue.task_done()


def _start_workers() -> None:
    with _lock:
        _threads[:] = [t for t in _threads if t.is_alive()]
        while len(_threads) < WORKERS:
            thread = threading.Thread(target=_worker, name=f"ai-actions-{len(_threads) + 1}", daemon=True)
            thread.start()
            _threads.append(thread)


def wait_until_idle(seconds: float = 30) -> bool:
    """For tests and scripts: wait until every queued job is done."""
    deadline = time.monotonic() + seconds
    while _queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _queue.unfinished_tasks


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #

def limit_seconds(action: str) -> float:
    """How long the model may take on this action, at most: after that, the answer comes
    from the records. A second opinion adds its own bound."""
    model = JD_SECONDS if action in ("read_jd", "read_interview") else config.GEMINI_TIMEOUT_SECONDS
    second = config.SECOND_OPINION_SECONDS if (
        action in SECOND_OPINION_ACTIONS and config.SECOND_OPINION and ai.available()) else 0
    return model + second


def public(job: dict[str, Any], *, with_answer: bool = True) -> dict[str, Any]:
    now = _now()
    created, started, finished = (_stamp(job.get(k)) for k in ("createdAt", "startedAt", "finishedAt"))
    status, stage, error_status = job["status"], job.get("stage"), job.get("errorStatus")
    body = json.loads(job["result"]) if job.get("result") else None
    since = started or created
    if status in ("queued", "running") and since and (now - since).total_seconds() > LOST_AFTER_SECONDS:
        status, stage, error_status, body = "failed", None, 503, {"error": STOPPED}
    end = finished or now
    out: dict[str, Any] = {
        "id": job["id"], "action": job["action"], "label": ACTIONS.get(job["action"], job["action"]),
        "status": status, "stage": stage, "createdAt": job["createdAt"], "startedAt": job.get("startedAt"),
        "finishedAt": job.get("finishedAt"),
        "seconds": round(max(0.0, (end - (started or created or end)).total_seconds())),
        "waitedSeconds": round(max(0.0, ((started or now) - (created or now)).total_seconds())),
        "limitSeconds": round(limit_seconds(job["action"])),
        "userId": job.get("userId"),
        # Whom it is about, when that is someone else: a manager's briefing on a report.
        "about": job.get("userName") if job.get("userId") != job["ownerId"] else None,
    }
    if with_answer and status == "succeeded":
        out["result"] = body
    if status == "cancelled":
        out["stage"] = None
    if with_answer and status == "failed":
        out["error"] = {"status": error_status or 500, "body": body or {"error": "It did not finish."}}
    if with_answer and status == "cancelled":
        out["error"] = {"status": CANCELLED_STATUS, "body": body or CANCELLED}
    return out


def get(owner: dict[str, Any], job_id: str) -> dict[str, Any]:
    """The job, for the person who started it; for anyone else there is none."""
    job = agent_jobs.get(job_id) if isinstance(job_id, str) else None
    if not job or job["ownerId"] != owner["id"]:
        raise NotFound("There is no such AI action.")
    return public(job)


def mine(owner: dict[str, Any], hours: float = 1) -> list[dict[str, Any]]:
    """The person's recent jobs, newest first, without their answers."""
    since = iso(_now() - timedelta(hours=hours))
    return [public(j, with_answer=False) for j in agent_jobs.for_owner(owner["id"], since)]


def under_way(visible: set[str] | None) -> list[dict[str, Any]]:
    """Jobs being done now, about the people in view, for the Workflow page: what, for
    whom, started by whom, and what each is doing. Never their answers."""
    since = iso(_now() - timedelta(seconds=LOST_AFTER_SECONDS))
    listed = []
    for job in agent_jobs.under_way(since):
        if visible is not None and job["ownerId"] not in visible and job.get("userId") not in visible:
            continue
        shown = public(job, with_answer=False)
        listed.append({
            "id": job["id"], "kind": "action", "step": job["action"], "label": shown["label"],
            "status": "running", "attempts": 1, "startedAt": job.get("startedAt") or job["createdAt"],
            "finishedAt": None, "message": None, "stage": shown["stage"], "seconds": shown["seconds"],
            "userId": job.get("userId"), "name": job.get("userName"), "by": job.get("ownerName"),
        })
    return listed
