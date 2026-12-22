"""Database helpers (SQLite, standard library only)."""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "/data"))


def config_dir() -> Path:
    """Where config.json and the login key live. Defaults to the data folder; Docker sets CONFIG_DIR=/config."""
    return Path(os.environ.get("CONFIG_DIR") or data_dir())


def db_path() -> Path:
    return data_dir() / "posters.db"


@contextmanager
def db():
    """Open the database; save changes on success, undo them if anything fails."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upgrade_roles(conn) -> None:
    """Older databases only allow the roles manager and crew. Allow admin too, and make the first manager the admin."""
    import re
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'").fetchone()
    pattern = r"role\s+IN\s*\(\s*'manager'\s*,\s*'crew'\s*\)"
    if row and re.search(pattern, row["sql"]):
        ddl = re.sub(pattern, "role IN ('admin', 'manager', 'crew')", row["sql"], count=1)
        ddl = re.sub(r"CREATE TABLE\s+(IF NOT EXISTS\s+)?\"?users\"?", "CREATE TABLE users_new", ddl, count=1, flags=re.I)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")            # standard SQLite table rebuild: other tables keep pointing at "users"
        try:
            conn.executescript(f"BEGIN; {ddl}; INSERT INTO users_new SELECT * FROM users; DROP TABLE users; "
                               "ALTER TABLE users_new RENAME TO users; COMMIT;")
        except Exception:
            conn.execute("ROLLBACK") if conn.in_transaction else None
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
    if not conn.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone():
        conn.execute("UPDATE users SET role = 'admin' WHERE id = (SELECT MIN(id) FROM users WHERE role = 'manager')")


def upgrade_kinds(conn) -> None:
    """Older databases only allow the poster kinds one-sheet and standee. Allow the newer kinds too (a table's rule can't be edited
    in place, so each table is rebuilt: the same safe steps as upgrade_roles)."""
    import re
    pattern = r"kind\s+IN\s*\(\s*'one_sheet'\s*,\s*'bus_shelter'\s*\)"
    rebuilt = False
    for table in ("poster_variants", "poster_requests", "title_requests"):
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        if not row or not re.search(pattern, row["sql"]):
            continue
        ddl = re.sub(pattern, "kind IN ('one_sheet', 'bus_shelter', 'shelter', 'banner')", row["sql"], count=1)
        ddl = re.sub(r"CREATE TABLE\s+(IF NOT EXISTS\s+)?\"?" + table + r"\"?", f"CREATE TABLE {table}_new", ddl, count=1, flags=re.I)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")            # standard SQLite table rebuild: other tables keep pointing at the name
        try:
            conn.executescript(f"BEGIN; {ddl}; INSERT INTO {table}_new SELECT * FROM {table}; DROP TABLE {table}; "
                               f"ALTER TABLE {table}_new RENAME TO {table}; COMMIT;")
        except Exception:
            conn.execute("ROLLBACK") if conn.in_transaction else None
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        rebuilt = True
    if rebuilt:
        conn.executescript(SCHEMA.read_text())               # a rebuilt table loses its indexes: make them again


def init_db() -> None:
    with db() as conn:
        conn.executescript(SCHEMA.read_text())
        # Databases made by earlier versions don't have the newest columns yet. Add them.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(poster_variants)")}
        request_columns = {row["name"] for row in conn.execute("PRAGMA table_info(poster_requests)")}
        if "variant_id" not in request_columns:
            conn.execute("ALTER TABLE poster_requests ADD COLUMN variant_id INTEGER REFERENCES poster_variants(id) ON DELETE SET NULL")
        if "received_at" not in request_columns:
            conn.execute("ALTER TABLE poster_requests ADD COLUMN received_at TEXT")
            # posters given out before confirmations existed are already done: they go straight to the archive
            conn.execute("UPDATE poster_requests SET received_at = COALESCE(resolved_at, datetime('now')) WHERE status = 'given'")
        for column in ("voided_at", "no_stock_at", "no_stock_seen_at"):
            if column not in request_columns:
                conn.execute(f"ALTER TABLE poster_requests ADD COLUMN {column} TEXT")
        movie_columns = {row["name"] for row in conn.execute("PRAGMA table_info(movies)")}
        for column, ddl in (("archived_at", "TEXT"), ("keep_active", "INTEGER NOT NULL DEFAULT 0")):
            if column not in movie_columns:
                conn.execute(f"ALTER TABLE movies ADD COLUMN {column} {ddl}")
        if "other_kinds" not in {row["name"] for row in conn.execute("PRAGMA table_info(layouts)")}:
            conn.execute("ALTER TABLE layouts ADD COLUMN other_kinds INTEGER NOT NULL DEFAULT 0")
        title_columns = {row["name"] for row in conn.execute("PRAGMA table_info(title_requests)")}
        for column, kind in (("tmdb_id", "INTEGER"), ("release_date", "TEXT"), ("poster_path", "TEXT")):
            if column not in title_columns:
                conn.execute(f"ALTER TABLE title_requests ADD COLUMN {column} {kind}")
        upgrade_roles(conn)
        upgrade_kinds(conn)
        # Layout weeks used to start on Monday. A week now starts on the Friday, so a saved Monday week moves to the Friday of that
        # same calendar week (its titles, slots and lock are untouched). Safe to repeat: after the move nothing starts on a Monday.
        conn.execute("UPDATE layouts SET week_start = date(week_start, '+4 days') WHERE strftime('%w', week_start) = '1'")
        # Remember what has ever been in stock, for databases made before that was tracked: what is in stock now, and what was handed out.
        conn.execute("INSERT OR IGNORE INTO stocked_history (movie_id, kind) SELECT movie_id, kind FROM poster_variants WHERE copies > 0")
        conn.execute("INSERT OR IGNORE INTO stocked_history (movie_id, kind) SELECT DISTINCT movie_id, kind FROM poster_requests WHERE status = 'given'")
        case_columns = {row["name"] for row in conn.execute("PRAGMA table_info(cases)")}
        if "stars" not in case_columns:
            conn.execute("ALTER TABLE cases ADD COLUMN stars REAL CHECK (stars IS NULL OR stars BETWEEN 1 AND 5)")
            # Keep the planner's behaviour: turn each case's old team average into its fixed rating (nearest half star).
            conn.execute("""UPDATE cases SET stars = (SELECT MIN(5.0, MAX(1.0, ROUND(AVG(stars) * 2) / 2.0))
                                                       FROM case_ratings WHERE case_ratings.case_id = cases.id)""")
        user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if "priority" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN priority INTEGER NOT NULL DEFAULT 5")
        for column, ddl in (("email", "TEXT"), ("failed_logins", "INTEGER NOT NULL DEFAULT 0"), ("locked", "INTEGER NOT NULL DEFAULT 0"), ("verified", "INTEGER NOT NULL DEFAULT 1")):
            if column not in user_columns:
                conn.execute(f"ALTER TABLE users ADD COLUMN {column} {ddl}")
        for column in ("image_url", "image_file"):
            if column not in columns:
                conn.execute(f"ALTER TABLE poster_variants ADD COLUMN {column} TEXT")


def log(conn, user, action: str, detail: str = "") -> None:
    """Record who did what. Call this inside the same `with db()` block as the change."""
    conn.execute(
        "INSERT INTO audit_log (user_id, username, action, detail) VALUES (?, ?, ?, ?)",
        (user["id"] if user else None, user["username"] if user else "", action, detail),
    )
