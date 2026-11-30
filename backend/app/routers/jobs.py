"""AI actions in the background (services/jobs.py): the job a person started, and the
answer `respond` gives an AI route that may be asked to work in the background.

A job is read only by the person who started it: for anyone else it does not exist.
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..deps import require_auth
from ..services import jobs

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def wants_background(request: Request) -> bool:
    """The client asked to be answered at once and to ask again for the result (RFC 7240)."""
    return "respond-async" in request.headers.get("prefer", "").lower()


def respond(request: Request, action: str, owner: dict[str, Any], work: Callable[[], Any],
            *, user_id: str | None = None) -> Any:
    """The route's answer: `work()` now, or - when the request prefers it - a job doing
    `work` in the background, answered 202 with the job and where to ask for it. Check
    the input and who may do this before calling: those answers stay immediate."""
    if not wants_background(request):
        return work()
    job = jobs.start(action, owner, work, user_id=user_id)
    return JSONResponse(status_code=202, content={"job": job}, headers={"Location": f"/api/jobs/{job['id']}"})


@router.get("")
def my_jobs(session_user: dict = Depends(require_auth)) -> dict[str, Any]:
    """The signed-in person's AI actions of the last hour, without their answers."""
    return {"jobs": jobs.mine(session_user)}


@router.get("/{job_id}")
def my_job(job_id: str, session_user: dict = Depends(require_auth)) -> dict[str, Any]:
    """One of the signed-in person's AI actions: what it is doing, or its answer."""
    return {"job": jobs.get(session_user, job_id)}


@router.post("/{job_id}/cancel")
def stop_my_job(job_id: str, session_user: dict = Depends(require_auth)) -> dict[str, Any]:
    """Stop one of the signed-in person's AI actions. One already done comes back as it is."""
    return {"job": jobs.cancel(session_user, job_id)}
