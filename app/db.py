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


def init_db() -> None:
    with db() as conn:
        conn.executescript(SCHEMA.read_text())
        # Databases made by earlier versions don't have the newest columns yet. Add them.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(poster_variants)")}
        request_columns = {row["name"] for row in conn.execute("PRAGMA table_info(poster_requests)")}
        if "variant_id" not in request_columns:
            conn.execute("ALTER TABLE poster_requests ADD COLUMN variant_id INTEGER REFERENCES poster_variants(id) ON DELETE SET NULL")
        title_columns = {row["name"] for row in conn.execute("PRAGMA table_info(title_requests)")}
        for column, kind in (("tmdb_id", "INTEGER"), ("release_date", "TEXT"), ("poster_path", "TEXT")):
            if column not in title_columns:
                conn.execute(f"ALTER TABLE title_requests ADD COLUMN {column} {kind}")
        user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if "priority" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN priority INTEGER NOT NULL DEFAULT 5")
        for column in ("image_url", "image_file"):
            if column not in columns:
                conn.execute(f"ALTER TABLE poster_variants ADD COLUMN {column} TEXT")


def log(conn, user, action: str, detail: str = "") -> None:
    """Record who did what. Call this inside the same `with db()` block as the change."""
    conn.execute(
        "INSERT INTO audit_log (user_id, username, action, detail) VALUES (?, ?, ?, ?)",
        (user["id"] if user else None, user["username"] if user else "", action, detail),
    )
