"""Certifications: recorded by the person (or their manager), verified by a manager.

A certification counts once a manager has verified it against the issuer's record (its
credential ID or link), and is current until its expiry date. Certification health in
the readiness index is the share of verified certifications that are current; nothing
is assumed for a certification that is waiting or was turned down.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from ..database import transaction
from ..errors import Forbidden, Invalid, NotFound
from ..numeric import js_round
from ..repositories import catalog, users
from ..repositories import certifications as records
from ..repositories.certifications import PENDING, REJECTED, VERIFIED

# A verified certification this close to its expiry date is shown as expiring, and counts
# toward the renewals a leader is asked to plan.
EXPIRING_DAYS = 90
VERDICTS = (VERIFIED, REJECTED)
LIMITS = {"name": 160, "issuer": 120, "credentialId": 120, "credentialUrl": 500, "comment": 1000}
# What each field is called on screen, so a refusal reads as the form does.
LABELS = {"name": "Certification name", "issuer": "Issuer", "credentialId": "Credential ID",
          "credentialUrl": "Verification link", "issuedOn": "Date issued", "expiresOn": "Expiry date"}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LINK = re.compile(r"^https?://[^\s<>\"']+$", re.I)
EARLIEST = date(1980, 1, 1)


def _text(body: dict[str, Any], field: str, required: bool = False) -> str | None:
    value = body.get(field)
    value = value.strip() if isinstance(value, str) else ""
    if required and not value:
        raise Invalid(f"{LABELS[field]} is required.")
    if len(value) > LIMITS[field]:
        raise Invalid(f"{LABELS[field]} can be at most {LIMITS[field]} characters.")
    return value or None


def _day(value: Any, field: str) -> date | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _DATE.match(value):
        raise Invalid(f"{LABELS[field]} must be a date written YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Invalid(f"{LABELS[field]} is not a real date.") from None


def validity(cert: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """The certification with how long it is still valid: `daysLeft` (none when it does
    not expire) and `validity` - no_expiry, current, expiring or expired."""
    today = today or date.today()
    if not cert.get("expiresOn"):
        return {**cert, "validity": "no_expiry"}
    days = (date.fromisoformat(cert["expiresOn"][:10]) - today).days
    state = "expired" if days < 0 else "expiring" if days <= EXPIRING_DAYS else "current"
    return {**cert, "daysLeft": days, "validity": state}


def is_current(cert: dict[str, Any], today: date | None = None) -> bool:
    """Verified, and not expired today."""
    return cert["status"] == VERIFIED and validity(cert, today)["validity"] != "expired"


def get(certification_id: str) -> dict[str, Any]:
    cert = records.get(certification_id)
    if not cert:
        raise NotFound("Certification not found")
    return cert


def for_user(user_id: str, today: date | None = None) -> list[dict[str, Any]]:
    return [validity(c, today) for c in records.get_for_user(user_id)]


def for_people(visible: set[str] | None, today: date | None = None) -> list[dict[str, Any]]:
    """Everyone's certifications the caller may see (None: everyone), with the holder's name."""
    with transaction():
        rows = records.get_all()
        names = {u["id"]: u["name"] for u in users.get_users()}
    return [
        validity({**c, "userName": names.get(c["userId"], c["userId"])}, today)
        for c in rows if visible is None or c["userId"] in visible
    ]


def add(user_id: str, body: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """Record a certification for `user_id`, waiting for a manager to verify it."""
    today = today or date.today()
    name = _text(body, "name", required=True)
    issuer = _text(body, "issuer", required=True)
    credential_id = _text(body, "credentialId")
    link = _text(body, "credentialUrl")
    if link and not _LINK.match(link):
        raise Invalid("Verification link must be a web link starting with http:// or https://.")
    issued = _day(body.get("issuedOn"), "issuedOn")
    if issued is None:
        raise Invalid("Date issued is required.")
    expires = _day(body.get("expiresOn"), "expiresOn")
    if issued > today:
        raise Invalid("Date issued cannot be in the future.")
    if issued < EARLIEST:
        raise Invalid("Date issued is too far in the past.")
    if expires is not None and expires <= issued:
        raise Invalid("Expiry date must be after the date issued.")
    if expires is not None and expires > issued + timedelta(days=365 * 15):
        raise Invalid("Expiry date is more than 15 years after the date issued; leave it empty if it does not expire.")

    with transaction():
        if not users.get_user_by_id(user_id):
            raise NotFound("User not found")
        skill_id = body.get("skillId") or None
        if skill_id is not None and not any(s["id"] == skill_id for s in catalog.get_skills()):
            raise Invalid("That skill is not in the catalogue.")
        if records.exists(user_id, name, issued.isoformat()):
            raise Invalid("This certification is already recorded.")
        made = records.insert(
            user_id, name, issuer, skill_id, credential_id, link,
            issued.isoformat(), expires.isoformat() if expires else None,
        )
        return validity(records.get(made), today)


def review(certification_id: str, reviewer: dict[str, Any], status: str, comment: Any) -> dict[str, Any]:
    """A manager's verdict, recorded under the signed-in reviewer. Nobody verifies their own."""
    if status not in VERDICTS:
        raise Invalid("status must be 'verified' or 'rejected'.")
    note = comment.strip() if isinstance(comment, str) else ""
    if not note:
        raise Invalid("Write what you checked: a comment is required.")
    if len(note) > LIMITS["comment"]:
        raise Invalid(f"The comment can be at most {LIMITS['comment']} characters.")
    with transaction():
        cert = records.get(certification_id)
        if not cert:
            raise NotFound("Certification not found")
        if cert["userId"] == reviewer["id"]:
            raise Forbidden("Someone else must verify your own certification.")
        if not records.set_review(certification_id, reviewer["id"], status, note):
            raise Invalid("This certification has already been reviewed.")
        return validity(records.get(certification_id))


def health(today: date | None = None) -> dict[str, Any]:
    """Certification health over every verified certification: how many are current,
    expired, and expiring within EXPIRING_DAYS; and how many wait for a manager."""
    today = today or date.today()
    with transaction():
        rows = records.get_all()
        names = {u["id"]: u["name"] for u in users.get_users()}
    verified = [validity(c, today) for c in rows if c["status"] == VERIFIED]
    current = [c for c in verified if c["validity"] != "expired"]
    soon = sorted((c for c in verified if c["validity"] == "expiring"), key=lambda c: (c["daysLeft"], c["name"]))
    return {
        "verified": len(verified),
        "current": len(current),
        "expired": len(verified) - len(current),
        "pending": sum(1 for c in rows if c["status"] == PENDING),
        "score": js_round(len(current) / len(verified) * 100) if verified else None,
        "expiringSoon": [
            {"userId": c["userId"], "userName": names.get(c["userId"], c["userId"]), "name": c["name"],
             "issuer": c["issuer"], "expiresOn": c["expiresOn"], "daysLeft": c["daysLeft"]}
            for c in soon
        ],
    }


def current_for(user_id: str, today: date | None = None) -> list[dict[str, Any]]:
    """The person's verified certifications that have not expired: what a client resume
    may state."""
    return [c for c in for_user(user_id, today) if is_current(c, today)]
