"""The check scripts' test accounts, opened where nobody has opened them yet.

An account opens only with a one-time sign-in code, which only the server's own command
line can make without someone signed in. So on a fresh database, and when the script runs
on the server's machine (same DATABASE_PATH), each account is opened here with a code and
the script's password. An account that is already open is never changed: its password
must be one of those the script knows.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

SIGN_IN_CODE = Path(__file__).resolve().parent / "sign_in_code.py"


def _login(base: str, body: dict) -> int:
    req = urllib.request.Request(
        base + "/api/auth/login", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def ready(base: str, identifier: str, *passwords: str) -> str:
    """The password that signs `identifier` in: the first of `passwords` that works, or
    the first one, after opening a never-opened account with it."""
    for password in passwords:
        status = _login(base, {"identifier": identifier, "password": password})
        if status == 200:
            return password
        if status == 403:                                     # never opened
            made = subprocess.run([sys.executable, str(SIGN_IN_CODE), identifier],
                                  capture_output=True, text=True, timeout=60)
            code = re.search(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", made.stdout)
            if code and _login(base, {"identifier": identifier, "code": code.group(0),
                                      "password": passwords[0]}) == 200:
                print(f"  (opened {identifier} with a sign-in code made on this machine)")
            else:
                print(f"  {identifier} has never been opened. Run backend/scripts/sign_in_code.py "
                      f"{identifier} on the server and sign in once with the password {passwords[0]!r}.")
            return passwords[0]
    return passwords[0]
