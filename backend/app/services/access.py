"""Opening an account, and replacing a forgotten password, with a one-time sign-in code.

An account with no password cannot be signed into. Someone responsible for the person
creates a code and hands it over in person or over a company channel; the person signs
in with it once and chooses their password. The same code replaces a forgotten
password, and then every other session of that account ends.

Who may create a code for whom:
    * a manager, for their own direct reports below them;
    * L&D, for employees and managers;
    * Leadership, for anyone;
    * the server's own command line (scripts/sign_in_code.py), for anyone - this is how
      the first account of a new installation is opened.
Nobody creates a code for themselves, and nobody for a role above their own: a code
lets whoever holds it into that account.

A code has 12 characters from 32 (about 60 bits), works once, runs out after
CODE_DAYS, and is stored only as a SHA-256 digest. Sign-in attempts are rate-limited,
which bounds guessing.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from ..database import transaction
from ..errors import Forbidden, Invalid, NotFound, Unauthorized
from ..repositories import sessions, sign_in_codes, users
from ..repositories._common import iso
from ..security import hash_password

# No 0/O or 1/I, so a code read aloud or copied by hand comes through.
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12
CODE_DAYS = 7
MIN_PASSWORD = 8

RANK = {"employee": 0, "manager": 1, "ld": 2, "leadership": 3}

NOT_OPENED = (
    "This account has not been opened yet. Ask your manager or L&D for a sign-in code, "
    "then sign in with it and choose your password."
)
WRONG_CODE = "That sign-in code is not right for this account, or it has been used or has run out."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def normalise(code: str) -> str:
    """The code without spaces, dashes or case, as it is compared."""
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def digest(code: str) -> str:
    return hashlib.sha256(normalise(code).encode("ascii", "ignore")).hexdigest()


def _new_code() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    return "-".join(raw[i:i + 4] for i in range(0, CODE_LENGTH, 4))


def may_create_for(actor: dict[str, Any], target: dict[str, Any]) -> bool:
    if actor["id"] == target["id"]:
        return False
    mine, theirs = RANK.get(actor["role"], -1), RANK.get(target["role"], 99)
    if actor["role"] == "leadership":
        return True
    if actor["role"] == "ld":
        return theirs < mine
    if actor["role"] == "manager":
        return target.get("managerId") == actor["id"] and theirs < mine
    return False


def _target(actor: dict[str, Any], user_id: str) -> dict[str, Any]:
    target = users.get_user_by_id(str(user_id or ""))
    if not target:
        raise NotFound("No such person.")
    if not may_create_for(actor, target):
        raise Forbidden(
            "You can give sign-in codes only to people below your role: a manager to their own "
            "team, L&D to employees and managers, a leader to anyone. Never to yourself."
        )
    return target


def _create(target: dict[str, Any], created_by: str | None) -> dict[str, Any]:
    code, now = _new_code(), _now()
    expires = now + timedelta(days=CODE_DAYS)
    with transaction():
        sign_in_codes.create(target["id"], digest(code), created_by, iso(now), iso(expires))
    return {
        "userId": target["id"], "name": target["name"], "code": code, "expiresAt": iso(expires),
        "replacesPassword": users.get_user_password_hash(target["id"]) is not None,
    }


def create_code(actor: dict[str, Any], user_id: str) -> dict[str, Any]:
    """A new code for `user_id`. The code is in this answer only; it cannot be read back."""
    return _create(_target(actor, user_id), actor["id"])


def create_code_on_server(identifier: str) -> dict[str, Any]:
    """For the command line on the server itself, which may open any account."""
    target = users.find_user_by_identifier(identifier)
    if not target:
        raise NotFound(f"No one matches {identifier!r}: give an id, an email or a full name.")
    return _create(target, None)


def account(actor: dict[str, Any], user_id: str) -> dict[str, Any]:
    """Whether the account is open, and whether a code is waiting. Never the code."""
    target = _target(actor, user_id)
    waiting = sign_in_codes.waiting_for(target["id"], iso(_now()))
    return {
        "userId": target["id"],
        "name": target["name"],
        "hasPassword": users.get_user_password_hash(target["id"]) is not None,
        "lastSignIn": sign_in_codes.last_sign_in(target["id"]),
        "codeWaiting": waiting,
    }


def redeem(user: dict[str, Any], code: str, new_password: Any) -> None:
    """Use a code to set `user`'s password. Every session they had ends. The password is
    checked first, so a code is not spent on one that would be refused."""
    if not isinstance(new_password, str) or len(new_password) < MIN_PASSWORD:
        raise Invalid(f"Choose a password of at least {MIN_PASSWORD} characters.")
    hashed, now = hash_password(new_password), iso(_now())
    with transaction():
        found = sign_in_codes.find_usable(user["id"], digest(code), now)
        if not found or not sign_in_codes.mark_used(found["id"], now):
            raise Unauthorized(WRONG_CODE)
        users.set_user_password(user["id"], hashed)
        sessions.end_all_for_user(user["id"])
