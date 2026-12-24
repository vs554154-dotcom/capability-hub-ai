"""A server that stops: the background work it had under way is settled, not left under
way. Each process stamps its own id on the work it takes on and says every few seconds
that it is alive; the work of one not heard from is settled by the next to look. An AI
action is over and says why, so the person starts it again; an orchestrator step has
failed, and is taken again after a while. A clean stop settles its own work at once."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.database import execute, query_one
from backend.app.main import app
from backend.app.repositories import case_steps, server_instances
from backend.app.repositories._common import iso
from backend.app.services import instances, jobs

from .test_agent_flow import DEMAND, NEHA, neha  # noqa: F401
from .test_background import LATER, put_job
from .test_demo_tools import saved_database  # noqa: F401

STOPPED = {"status": 503, "body": {"error": instances.JOB_STOPPED}}
LONG_AGO = timedelta(seconds=instances.GONE_AFTER_SECONDS + 60)


@pytest.fixture(autouse=True)
def _same_records(saved_database):  # noqa: F811 - every test leaves the records as it found them
    instances.here()
    yield
    instances.here()                    # registered again, after a test that stopped this process


def ago(delta: timedelta) -> str:
    return iso(datetime.now(timezone.utc) - delta)


def heard(instance: str, delta: timedelta) -> None:
    """A server process last heard from `delta` ago."""
    server_instances.beat(instance, ago(delta))


def put_step(instance: str | None, *, started: timedelta) -> str:
    """An orchestrator step a server process was taking `started` ago."""
    step_id = f"draft_track:{NEHA}:{DEMAND}:" + secrets.token_hex(4)
    assert case_steps.claim(step_id, NEHA, DEMAND, "draft_track", instance or "x")
    execute("UPDATE case_steps SET startedAt = ?, instanceId = ? WHERE id = ?", (ago(started), instance, step_id))
    return step_id


def step(step_id: str) -> dict:
    return dict(query_one("SELECT * FROM case_steps WHERE id = ?", (step_id,)))


# --------------------------------------------------------------------------- #
# AI actions
# --------------------------------------------------------------------------- #

def test_an_action_a_stopped_server_left_is_over_and_says_why(neha):  # noqa: F811
    heard("srv_gone", LONG_AGO)
    job = put_job(NEHA, ago=timedelta(minutes=2), instance="srv_gone")
    assert neha.get(f"/api/jobs/{job}").json()["job"]["status"] == "running"     # not ten minutes yet
    assert instances.settle() == {"actions": 1, "steps": 0}
    shown = neha.get(f"/api/jobs/{job}").json()["job"]
    assert shown["status"] == "failed" and shown["error"] == STOPPED
    assert instances.settle() == {"actions": 0, "steps": 0}                       # once


def test_the_work_of_a_live_server_and_work_just_begun_are_left_alone(neha):  # noqa: F811
    heard("srv_live", timedelta(seconds=3))
    live = put_job(NEHA, ago=timedelta(minutes=2), instance="srv_live")          # another process, beating
    mine = put_job(NEHA, ago=timedelta(minutes=2))                               # this process
    young = put_job(NEHA, ago=timedelta(seconds=5), instance="srv_starting")     # its process may not have said so yet
    unheard = put_job(NEHA, ago=timedelta(minutes=2), instance="srv_never_heard")
    assert instances.settle()["actions"] == 1
    status = {j: neha.get(f"/api/jobs/{j}").json()["job"]["status"] for j in (live, mine, young, unheard)}
    assert status == {live: "running", mine: "running", young: "running", unheard: "failed"}


def test_once_settled_the_lost_actions_no_longer_hold_the_person_back(neha):  # noqa: F811
    heard("srv_gone", LONG_AGO)
    for _ in range(jobs.PER_PERSON):
        put_job(NEHA, ago=timedelta(minutes=2), instance="srv_gone")
    assert neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER).status_code == 429
    instances.settle()
    assert neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?"}, headers=LATER).status_code == 202


def test_a_stopped_action_still_waiting_on_a_gone_server_frees_its_worker():
    heard("srv_gone", LONG_AGO)
    job = put_job(NEHA, ago=timedelta(minutes=2), instance="srv_gone")
    execute("UPDATE agent_jobs SET status = 'cancelled', stage = 'stopping' WHERE id = ?", (job,))
    instances.settle()
    row = query_one("SELECT status, stage FROM agent_jobs WHERE id = ?", (job,))
    assert (row["status"], row["stage"]) == ("cancelled", None)                 # still the person's stop


def test_new_actions_carry_this_process():
    owner = {"id": NEHA}
    made = jobs.start("chat", owner, lambda: {"response": "Hello."})
    stamped = query_one("SELECT instanceId FROM agent_jobs WHERE id = ?", (made["id"],))["instanceId"]
    assert stamped == instances.INSTANCE_ID


# --------------------------------------------------------------------------- #
# Orchestrator steps
# --------------------------------------------------------------------------- #

def test_a_step_a_stopped_server_left_is_taken_again_after_a_while():
    heard("srv_gone", LONG_AGO)
    lost = put_step("srv_gone", started=timedelta(minutes=2))
    assert instances.settle() == {"actions": 0, "steps": 1}
    settled = step(lost)
    assert (settled["status"], settled["message"]) == ("failed", instances.STEP_STOPPED)
    assert not case_steps.claim(lost, NEHA, DEMAND, "draft_track", instances.INSTANCE_ID)      # not straight away
    execute("UPDATE case_steps SET startedAt = ? WHERE id = ?",
            (ago(timedelta(minutes=case_steps.RETRY_AFTER_MINUTES + 1)), lost))
    assert case_steps.claim(lost, NEHA, DEMAND, "draft_track", instances.INSTANCE_ID)
    again = step(lost)
    assert (again["status"], again["attempts"], again["instanceId"]) == ("running", 2, instances.INSTANCE_ID)


def test_a_step_from_before_processes_were_stamped_is_settled_once_it_has_run_too_long():
    stuck = put_step(None, started=timedelta(minutes=instances.UNSTAMPED_AFTER_MINUTES + 5))
    recent = put_step(None, started=timedelta(minutes=5))
    assert instances.settle()["steps"] == 1
    assert (step(stuck)["status"], step(recent)["status"]) == ("failed", "running")


def test_a_live_servers_step_is_left_alone():
    heard("srv_live", timedelta(seconds=3))
    live = put_step("srv_live", started=timedelta(minutes=2))
    mine = put_step(instances.INSTANCE_ID, started=timedelta(minutes=2))
    assert instances.settle()["steps"] == 0
    assert step(live)["status"] == step(mine)["status"] == "running"


# --------------------------------------------------------------------------- #
# Starting and stopping
# --------------------------------------------------------------------------- #

def test_a_clean_stop_settles_its_own_work_at_once(neha):  # noqa: F811
    job = put_job(NEHA, ago=timedelta(seconds=2))
    own_step = put_step(instances.INSTANCE_ID, started=timedelta(seconds=2))
    heard("srv_live", timedelta(seconds=3))
    other = put_job(NEHA, ago=timedelta(minutes=2), instance="srv_live")
    assert instances.stop() == {"actions": 1, "steps": 1}
    assert neha.get(f"/api/jobs/{job}").json()["job"]["error"] == STOPPED
    assert step(own_step)["status"] == "failed"
    assert neha.get(f"/api/jobs/{other}").json()["job"]["status"] == "running"
    assert query_one("SELECT COUNT(*) AS n FROM server_instances WHERE id = ?", (instances.INSTANCE_ID,))["n"] == 0


def test_the_server_settles_what_was_left_when_it_starts_and_its_own_when_it_stops():
    heard("srv_gone", LONG_AGO)
    left = put_job(NEHA, ago=timedelta(minutes=2), instance="srv_gone")
    with TestClient(app):                                   # the server starts ...
        assert query_one("SELECT status FROM agent_jobs WHERE id = ?", (left,))["status"] == "failed"
        beat = query_one("SELECT beatAt FROM server_instances WHERE id = ?", (instances.INSTANCE_ID,))
        assert beat is not None                             # ... says it is alive
        own = put_job(NEHA, ago=timedelta(seconds=1))
    row = query_one("SELECT status, result FROM agent_jobs WHERE id = ?", (own,))   # ... and stops
    assert row["status"] == "failed" and json.loads(row["result"]) == {"error": instances.JOB_STOPPED}
