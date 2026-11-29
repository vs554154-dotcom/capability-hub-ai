"""Creates a one-time sign-in code, on the server itself. Run where the database is.

    python backend/scripts/sign_in_code.py david.vance@capabilityhub.ai
    python backend/scripts/sign_in_code.py E1000 user_2 "Sarah Jenkins"

Each person is named by id, email or full name. The code opens their account, or
replaces a forgotten password, once, within 7 days; an earlier unused code for them
stops working. This is how the first account of a new installation is opened: after
that, managers, L&D and leaders create codes in the app.

The database is DATABASE_PATH, or capability-hub.db in the repository root.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.database import init_database  # noqa: E402
from backend.app.errors import NotFound  # noqa: E402
from backend.app.services import access  # noqa: E402


def main(names: list[str]) -> int:
    if not names:
        print(__doc__.strip())
        return 2
    init_database()
    failed = 0
    for name in names:
        try:
            made = access.create_code_on_server(name)
        except NotFound as missing:
            print(missing.message)
            failed += 1
            continue
        what = "replaces the password of" if made["replacesPassword"] else "opens the account of"
        print(f"{made['code']}  {what} {made['name']} ({made['userId']}), until {made['expiresAt'][:16].replace('T', ' ')} UTC")
    if not failed:
        print("Give each code to its person directly. It is shown only now.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
