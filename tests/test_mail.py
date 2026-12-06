import sqlite3

from app import mailer
from app.db import db, db_path, init_db
from app.unlock import main as unlock
from app.auth import verify_password


def test_email_addresses_are_checked():
    assert mailer.valid_email("a@b.co") and not any(mailer.valid_email(x) for x in ("", "a@b", "a b@c.de", "@x.com", "x" * 250 + "@a.bc"))


def test_mail_settings_are_checked_and_normalised():
    good = {"public_url": "https://p.example.com/", "smtp_host": "smtp.example.com", "smtp_port": "465", "smtp_security": "ssl",
            "smtp_user": " u ", "smtp_password": "", "smtp_from": "p@example.com"}
    s, problem = mailer.clean(good, keep_password="saved")
    assert problem is None and s["public_url"] == "https://p.example.com" and s["smtp_port"] == 465 and s["smtp_password"] == "saved" and s["smtp_user"] == "u"
    assert mailer.configured(s)
    for change, words in (({"public_url": "posters"}, "http"), ({"smtp_port": "0"}, "port"), ({"smtp_port": "x"}, "port"),
                          ({"smtp_from": "nobody"}, "from"), ({"smtp_host": "bad host!"}, "mail server name")):
        _, problem = mailer.clean({**good, **change})
        assert problem and words in problem, change
    blank, problem = mailer.clean({**good, "smtp_host": ""})
    assert problem is None and not mailer.configured(blank) and blank["smtp_password"] == ""
    assert mailer.clean({**good, "smtp_security": "weird"})[0]["smtp_security"] == "starttls"


def test_old_databases_gain_the_lock_columns(client=None):
    path = db_path()
    path.unlink(missing_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(path)
    raw.executescript("""CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        display_name TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('manager','crew')), password_hash TEXT NOT NULL,
        must_change_password INTEGER NOT NULL DEFAULT 0, priority INTEGER NOT NULL DEFAULT 5, active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('old', 'Old', 'manager', 'x');""")
    raw.commit(); raw.close()
    init_db()
    with db() as conn:
        row = conn.execute("SELECT * FROM users").fetchone()
        assert row["role"] == "admin" and row["email"] is None and row["failed_logins"] == 0 and row["locked"] == 0
        conn.execute("SELECT 1 FROM password_resets")


def test_the_unlock_command_clears_a_lock_and_sets_a_temporary_password(capsys):
    path = db_path()
    path.unlink(missing_ok=True)
    init_db()
    with db() as conn:
        conn.execute("INSERT INTO users (username, display_name, role, password_hash, locked, failed_logins) VALUES ('ann', 'Ann', 'admin', 'x', 1, 3)")
    assert unlock(["ann"]) == 0
    assert "Temporary password:" in capsys.readouterr().out
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = 'ann'").fetchone()
    assert row["locked"] == 0 and row["failed_logins"] == 0 and row["must_change_password"] == 1 and not verify_password("x", row["password_hash"])
    assert unlock(["nobody"]) == 1 and unlock([]) == 2
