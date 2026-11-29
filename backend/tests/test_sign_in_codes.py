"""Opening an account with a one-time sign-in code.

An account with no password used to belong to whoever signed in to it first. Now it
opens only with a code that someone responsible for the person created; the same code
replaces a forgotten password. These tests use Siddharth (E1010), one of Marcus's
team, and put his password back afterwards.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import ratelimit
from backend.app.database import execute, query_all, query_one
from backend.app.main import app
from backend.app.services import access

from .conftest import ACCOUNTS, PASSWORD

PERSON, OTHER_TEAM = "E1010", "E1001"            # Marcus's report; Rachel's report
NEW_PASSWORD = "a-new-password"
CODE = re.compile(r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")


@pytest.fixture
def closed():
    """Siddharth's account as if never opened; put back as it was afterwards."""
    before = query_one("SELECT passwordHash FROM users WHERE id = ?", (PERSON,))["passwordHash"]
    execute("UPDATE users SET passwordHash = NULL WHERE id = ?", (PERSON,))
    execute("DELETE FROM sign_in_codes WHERE userId = ?", (PERSON,))
    yield
    execute("UPDATE users SET passwordHash = ? WHERE id = ?", (before, PERSON))
    execute("DELETE FROM sign_in_codes WHERE userId = ?", (PERSON,))


def signed_in(role: str) -> TestClient:
    """Staff signed in with the password every other account has (conftest), without
    opening Siddharth's account along the way as conftest.signed_in would."""
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"identifier": ACCOUNTS[role], "password": PASSWORD}).status_code == 200
    return client


def sign_in(identifier: str = PERSON, **body) -> tuple[TestClient, object]:
    client = TestClient(app)
    return client, client.post("/api/auth/login", json={"identifier": identifier, **body})


def code_for(user_id: str = PERSON, by: str = "manager") -> str:
    answer = signed_in(by).post(f"/api/auth/account/{user_id}/sign-in-code")
    assert answer.status_code == 200, answer.text
    return answer.json()["code"]


def password_of(user_id: str = PERSON):
    return query_one("SELECT passwordHash FROM users WHERE id = ?", (user_id,))["passwordHash"]


def test_an_account_with_no_password_is_not_claimed_by_the_first_to_sign_in(closed):
    _, answer = sign_in(password="i-got-here-first")
    assert answer.status_code == 403
    assert "sign-in code" in answer.json()["error"]
    assert password_of() is None
    assert sign_in(password="i-got-here-first")[1].status_code == 403     # still nobody's


def test_a_manager_gives_a_code_and_the_person_opens_their_account_with_it_once(closed):
    answer = signed_in("manager").post(f"/api/auth/account/{PERSON}/sign-in-code").json()
    code = answer["code"]
    assert CODE.match(code) and answer["name"] == "Siddharth" and answer["replacesPassword"] is False

    # Only a digest is kept, never the code.
    stored = [dict(r) for r in query_all("SELECT * FROM sign_in_codes WHERE userId = ?", (PERSON,))]
    assert len(stored) == 1 and stored[0]["createdBy"] == "user_2"
    assert code.replace("-", "") not in str(stored) and code not in str(stored)

    # A password too short is refused without spending the code.
    assert sign_in(code=code, password="short")[1].status_code == 400
    # Typed in lower case and without dashes, it still works.
    person, opened = sign_in(code=code.replace("-", " ").lower(), password=NEW_PASSWORD)
    assert opened.status_code == 200 and opened.json()["passwordJustSet"] is True
    assert person.get("/api/auth/me").json()["user"]["id"] == PERSON

    assert sign_in(code=code, password="another-password")[1].status_code == 401     # used once
    assert sign_in(password=NEW_PASSWORD)[1].status_code == 200
    assert sign_in(password="another-password")[1].status_code == 401


def test_only_the_newest_code_works_and_a_code_runs_out(closed):
    first, second = code_for(), code_for()
    assert first != second
    assert sign_in(code=first, password=NEW_PASSWORD)[1].status_code == 401
    execute("UPDATE sign_in_codes SET expiresAt = '2000-01-01T00:00:00.000Z' WHERE userId = ?", (PERSON,))
    assert sign_in(code=second, password=NEW_PASSWORD)[1].status_code == 401
    assert password_of() is None


def test_a_code_opens_only_the_account_it_was_made_for(closed):
    code = code_for()
    assert sign_in(ACCOUNTS["employee"], code=code, password=NEW_PASSWORD)[1].status_code == 401
    assert sign_in(code=code, password=NEW_PASSWORD)[1].status_code == 200


def test_a_code_replaces_a_forgotten_password_and_signs_out_every_other_device(closed):
    code_for()                                                  # opened once, as usual
    execute("UPDATE users SET passwordHash = NULL WHERE id = ?", (PERSON,))
    sign_in(code=code_for(), password="first-password")
    laptop, _ = sign_in(password="first-password")
    assert laptop.get("/api/auth/me").status_code == 200

    made = signed_in("manager").post(f"/api/auth/account/{PERSON}/sign-in-code").json()
    assert made["replacesPassword"] is True
    phone, answer = sign_in(code=made["code"], password=NEW_PASSWORD)
    assert answer.status_code == 200
    assert laptop.get("/api/auth/me").status_code == 401                # signed out
    assert phone.get("/api/auth/me").status_code == 200
    assert sign_in(password="first-password")[1].status_code == 401


WHO = [
    ("manager", PERSON, 200),         # their own team
    ("manager", OTHER_TEAM, 403),     # another manager's team
    ("manager", "user_2", 403),       # themselves
    ("manager", "mgr_2", 403),        # a fellow manager
    ("employee", "E1005", 403),
    ("ld", PERSON, 200),
    ("ld", "user_2", 200),            # a manager
    ("ld", "user_4", 403),            # a leader, above L&D
    ("ld", "user_3", 403),            # themselves
    ("leadership", "user_3", 200),
    ("leadership", "user_4", 403),    # themselves
    ("leadership", "nobody", 404),
]


@pytest.mark.parametrize("who, whom, status", WHO)
def test_who_may_give_a_code_to_whom(closed, who, whom, status):
    assert signed_in(who).post(f"/api/auth/account/{whom}/sign-in-code").status_code == status
    assert signed_in(who).get(f"/api/auth/account/{whom}").status_code == status
    execute("DELETE FROM sign_in_codes WHERE userId = ?", (whom,))


def test_nobody_signed_out_can_make_or_see_codes(anon):
    assert anon.post(f"/api/auth/account/{PERSON}/sign-in-code").status_code == 401
    assert anon.get(f"/api/auth/account/{PERSON}").status_code == 401


def test_the_account_shows_whether_it_is_open_and_never_the_code(closed):
    code = code_for()
    shown = signed_in("manager").get(f"/api/auth/account/{PERSON}")
    body = shown.json()
    assert body["hasPassword"] is False and body["codeWaiting"]["createdByName"] == "Marcus Sterling"
    assert code not in shown.text and code.replace("-", "") not in shown.text
    sign_in(code=code, password=NEW_PASSWORD)
    body = signed_in("manager").get(f"/api/auth/account/{PERSON}").json()
    assert body["hasPassword"] is True and body.get("codeWaiting") is None and body["lastSignIn"]


def test_guessing_codes_is_limited(closed, monkeypatch):
    code_for()
    ratelimit.reset()                               # the manager's own sign-in counted too
    monkeypatch.setattr(ratelimit, "MAX_ATTEMPTS", 3)
    statuses = [sign_in(code=f"AAAA-AAAA-AAA{n}", password=NEW_PASSWORD)[1].status_code for n in range(2, 6)]
    assert statuses == [401, 401, 401, 429]


def test_the_server_command_opens_any_account_for_the_first_time(closed):
    repo = Path(__file__).resolve().parents[2]
    run = subprocess.run(
        [sys.executable, str(repo / "backend/scripts/sign_in_code.py"), "siddharth@capabilityhub.ai", "no-such-person"],
        capture_output=True, text=True, env=os.environ, cwd=repo, timeout=60,
    )
    assert run.returncode == 1                                    # one name was not found
    code = re.search(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", run.stdout).group(0)
    assert "opens the account of Siddharth (E1010)" in run.stdout and "No one matches 'no-such-person'" in run.stdout
    assert query_one("SELECT createdBy FROM sign_in_codes WHERE userId = ?", (PERSON,))["createdBy"] is None
    assert sign_in(code=code, password=NEW_PASSWORD)[1].status_code == 200


def test_new_passwords_are_at_least_eight_characters(closed):
    code = code_for()
    sign_in(code=code, password=NEW_PASSWORD)
    person, _ = sign_in(password=NEW_PASSWORD)
    short = person.post("/api/auth/change-password", json={"currentPassword": NEW_PASSWORD, "newPassword": "seven77"})
    assert short.status_code == 400
    assert access.MIN_PASSWORD == 8
