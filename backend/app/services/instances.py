"""This server process, and what happens to its background work when it stops.

Background work lives on threads in the server process: an AI action a person started
(services/jobs.py, `agent_jobs`) and a step the orchestrator takes by itself
(`case_steps`). A restart or a crash drops what was under way. So each process has an
id of its own, stamps it on the work it takes on, and writes in `server_instances`
every INSTANCE_BEAT_SECONDS that it is alive. Work whose process has not been heard
from for GONE_AFTER_SECONDS is settled by whichever process looks next (at its start,
then on each beat):

- an AI action is over: "The server stopped before this finished. Start it again.",
  which the person waiting sees as soon as the server answers again;
- an orchestrator step has failed, and the sweep takes it again after a while
  (case_steps.RETRY_AFTER_MINUTES), as any failed step.

A process that stops cleanly settles its own work at once. Several processes on one
database each keep their own: the work of one still beating is never touched. A step
from before processes were stamped is settled once it has been running longer than any
step can (UNSTAMPED_AFTER_MINUTES).
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
from datetime import datetime, timedelta, timezone

from .. import config
from ..repositories import server_instances
from ..repositories._common import iso

logger = logging.getLogger("cybridge.instances")

INSTANCE_ID = "srv_" + secrets.token_hex(6)       # this process, from its start to its end
BEAT_SECONDS = config.INSTANCE_BEAT_SECONDS
GONE_AFTER_SECONDS = max(30.0, 6 * BEAT_SECONDS)  # six missed beats: the process has stopped
UNSTAMPED_AFTER_MINUTES = 15

JOB_STOPPED = "The server stopped before this finished. Start it again."
STEP_STOPPED = "The server stopped before this finished; it is taken again."

_lock = threading.Lock()
_stop = threading.Event()             # the running beat's own: a new beat gets a new one
_registered = False
_thread: threading.Thread | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def here() -> str:
    """This process's id, stamped on the work it takes on. The first time, the process
    says it is alive, and keeps saying so while it runs."""
    global _registered, _thread, _stop
    if not _registered:
        with _lock:
            if not _registered:
                server_instances.beat(INSTANCE_ID, iso(_now()))
                _registered = True
                if BEAT_SECONDS > 0 and _thread is None:
                    _stop = threading.Event()
                    _thread = threading.Thread(target=_beating, args=(_stop,), name="instance-beat", daemon=True)
                    _thread.start()
    return INSTANCE_ID


def start() -> dict[str, int]:
    """When the server starts: say this process is alive, and settle what stopped
    processes left under way."""
    here()
    server_instances.beat(INSTANCE_ID, iso(_now()))     # now, even when this process said so before
    return settle()


def settle() -> dict[str, int]:
    """Settle the work of every process that has stopped. Returns how much was settled."""
    if not server_instances.anything_under_way():
        return {"actions": 0, "steps": 0}
    now = _now()
    actions, steps = server_instances.settle_gone(
        INSTANCE_ID,
        gone_before=iso(now - timedelta(seconds=GONE_AFTER_SECONDS)),
        unstamped_before=iso(now - timedelta(minutes=UNSTAMPED_AFTER_MINUTES)),
        job_result=json.dumps({"error": JOB_STOPPED}), step_message=STEP_STOPPED, at=iso(now),
    )
    if actions or steps:
        logger.warning("Settled the work of a server that stopped: %d AI action(s) over, %d step(s) to take again.",
                       actions, steps)
    return {"actions": actions, "steps": steps}


def stop() -> dict[str, int]:
    """A clean stop: settle this process's own unfinished work now, so nobody waits for
    it, and stop saying it is alive."""
    global _registered, _thread
    _stop.set()
    actions, steps = server_instances.leave(
        INSTANCE_ID, json.dumps({"error": JOB_STOPPED}), STEP_STOPPED, iso(_now()))
    if actions or steps:
        logger.info("Stopping: %d AI action(s) over, %d step(s) to take again.", actions, steps)
    with _lock:
        _registered, _thread = False, None
    return {"actions": actions, "steps": steps}


def _beating(stopped: threading.Event) -> None:
    while not stopped.wait(BEAT_SECONDS):
        try:
            server_instances.beat(INSTANCE_ID, iso(_now()))
            settle()
        except Exception:
            logger.exception("The server's beat failed; the next one tries again.")

