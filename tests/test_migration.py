import sqlite3

from app.db import db, db_path, init_db


def test_old_databases_gain_the_image_column_without_losing_data():
    if db_path().exists():
        db_path().unlink()
    old = sqlite3.connect(db_path())
    old.executescript("""
        CREATE TABLE movies (id INTEGER PRIMARY KEY AUTOINCREMENT, tmdb_id INTEGER UNIQUE, title TEXT NOT NULL,
          release_date TEXT, pull_date TEXT, popularity REAL NOT NULL DEFAULT 0, poster_path TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE poster_variants (id INTEGER PRIMARY KEY AUTOINCREMENT,
          movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE, name TEXT NOT NULL,
          kind TEXT NOT NULL CHECK (kind IN ('one_sheet', 'bus_shelter')),
          copies INTEGER NOT NULL DEFAULT 0 CHECK (copies >= 0), in_rotation INTEGER NOT NULL DEFAULT 1);
        INSERT INTO movies (title) VALUES ('Old Movie');
        INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Teaser', 'one_sheet', 4);
    """)
    old.commit(); old.close()

    init_db(); init_db()                                    # twice: the upgrade must be safe to repeat
    with db() as conn:
        row = conn.execute("SELECT name, copies, image_url, image_file FROM poster_variants").fetchone()
        assert (row["name"], row["copies"], row["image_url"], row["image_file"]) == ("Teaser", 4, None, None)
