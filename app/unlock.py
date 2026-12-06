"""Unlock an account from the command line, for a locked admin who can't get a reset email.

    docker compose exec posters python -m app.unlock <username>

Prints a temporary password. The person must choose a new one at their next sign-in.
"""
import sys

from .auth import hash_password, new_temp_password
from .db import db


def main(argv) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    username = argv[0].strip()
    temp = new_temp_password()
    with db() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            print(f"No user named {username}.")
            return 1
        conn.execute("UPDATE users SET locked = 0, failed_logins = 0, must_change_password = 1, password_hash = ? WHERE id = ?",
                     (hash_password(temp), row["id"]))
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
    print(f"Unlocked {username}. Temporary password: {temp}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
