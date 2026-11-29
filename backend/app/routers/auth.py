"""Sign-in, session and password routes, and the sign-in codes that open accounts.

An account with no password is opened with a one-time sign-in code that a manager, L&D,
a leader or the server's command line created for it (services/access.py); every later
sign-in needs the password chosen then. DEMO_MODE (off by default) is the one path that
accepts a bare user id - it is an authentication bypass for trusted demos only.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import security
from ..config import DEMO_MODE
from ..deps import (
    NOT_AUTHENTICATED,
    require_manager_or_above,
    current_session_id,
    end_session,
    get_session_user,
    json_body,
    start_session,
)
from ..ratelimit import enforce_auth_rate_limit
from ..repositories import sessions, users
from ..services import access

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _resolve_target(body: dict[str, Any]) -> dict[str, Any] | None:
    """Explicit userId first, then an email / id / name identifier."""
    user_id = body.get("userId")
    if user_id:
        user = users.get_user_by_id(user_id)
        if user:
            return user
    return users.find_user_by_identifier(body.get("email") or body.get("identifier") or "")


@router.post("/login")
def login(request: Request, body: dict[str, Any] = Depends(json_body)) -> dict[str, Any]:
    # Throttle before any credential is examined, so a brute-forcer is refused even
    # on the request where they would finally guess right.
    enforce_auth_rate_limit(request)

    supplied_secret = body.get("password") or body.get("pin")
    user = _resolve_target(body)
    if not user:
        raise HTTPException(status_code=404, detail="No resource account matched those credentials.")

    # A sign-in code opens the account, or replaces a forgotten password, and the
    # password given with it becomes the account's password.
    if body.get("code"):
        access.redeem(user, body["code"], supplied_secret)
        start_session(request, user["id"])
        return {
            "success": True,
            "message": f"Your password is set. Welcome, {user['name']}!",
            "user": user,
            "passwordJustSet": True,
        }

    existing_hash = users.get_user_password_hash(user["id"])
    if existing_hash:
        if not supplied_secret:
            raise HTTPException(status_code=400, detail="A password is required for this account.")
        if not security.verify_password(supplied_secret, existing_hash):
            raise HTTPException(status_code=401, detail="Incorrect password.")
        start_session(request, user["id"])
        return {"success": True, "message": f"Welcome back, {user['name']}!", "user": user}

    if DEMO_MODE:
        start_session(request, user["id"])
        return {
            "success": True,
            "message": "Resource authenticated successfully (demo mode - no password check)",
            "user": user,
        }

    # No password and no code. A password given here is not stored: whoever signed in
    # first used to become the owner of the account.
    raise HTTPException(status_code=403, detail=access.NOT_OPENED)


@router.get("/me")
def me(request: Request) -> dict[str, Any]:
    user = get_session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    return {"user": user}


@router.post("/logout")
def logout(request: Request) -> dict[str, Any]:
    end_session(request)
    return {"success": True}


@router.post("/change-password")
def change_password(request: Request, body: dict[str, Any] = Depends(json_body)) -> dict[str, Any]:
    user = get_session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail=NOT_AUTHENTICATED)

    current_password = body.get("currentPassword")
    new_password = body.get("newPassword")
    if not isinstance(new_password, str) or len(new_password) < access.MIN_PASSWORD:
        raise HTTPException(
            status_code=400, detail=f"New password must be at least {access.MIN_PASSWORD} characters."
        )

    existing_hash = users.get_user_password_hash(user["id"])
    if existing_hash:
        # Require the current password so a hijacked session cannot lock the owner out.
        if not current_password:
            raise HTTPException(status_code=400, detail="Current password is required to change it.")
        if not security.verify_password(current_password, existing_hash):
            raise HTTPException(status_code=401, detail="Current password is incorrect.")

    users.set_user_password(user["id"], security.hash_password(new_password))
    # Anyone else signed in as this user - another device, or a copied cookie -
    # is signed out. The session making the change stays signed in.
    sessions.end_all_for_user(user["id"], keep=current_session_id(request))
    return {"success": True}


# --------------------------------------------------------------------------- #
# Sign-in codes
# --------------------------------------------------------------------------- #

@router.get("/account/{user_id}")
def account(user_id: str, actor: dict[str, Any] = Depends(require_manager_or_above)) -> dict[str, Any]:
    """Whether someone's account is open and whether a code is waiting - never the code."""
    return access.account(actor, user_id)


@router.post("/account/{user_id}/sign-in-code")
def sign_in_code(user_id: str, actor: dict[str, Any] = Depends(require_manager_or_above)) -> dict[str, Any]:
    """A new one-time code for someone. It is in this answer only."""
    return access.create_code(actor, user_id)
