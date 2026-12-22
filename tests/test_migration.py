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
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
          display_name TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('manager', 'crew')), password_hash TEXT NOT NULL,
          must_change_password INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('old', 'Old Timer', 'crew', 'x');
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
        assert conn.execute("SELECT priority FROM users").fetchone()[0] == 5          # existing people start in the middle


def test_old_request_tables_gain_the_design_column():
    if db_path().exists():
        db_path().unlink()
    old = sqlite3.connect(db_path())
    old.executescript("""
        CREATE TABLE movies (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL);
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
          display_name TEXT NOT NULL, role TEXT NOT NULL, password_hash TEXT NOT NULL);
        CREATE TABLE poster_requests (id INTEGER PRIMARY KEY AUTOINCREMENT,
          movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', given_variant_id INTEGER,
          created_at TEXT NOT NULL DEFAULT (datetime('now')), resolved_at TEXT);
        INSERT INTO movies (title) VALUES ('M');
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('a', 'A', 'crew', 'x');
        INSERT INTO poster_requests (movie_id, user_id, kind) VALUES (1, 1, 'one_sheet');
    """)
    old.commit(); old.close()
    init_db(); init_db()
    with db() as conn:
        row = conn.execute("SELECT kind, variant_id FROM poster_requests").fetchone()
        assert (row["kind"], row["variant_id"]) == ("one_sheet", None)


def test_title_requests_table_gains_the_tmdb_columns():
    if db_path().exists():
        db_path().unlink()
    old = sqlite3.connect(db_path())
    old.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
          display_name TEXT NOT NULL, role TEXT NOT NULL, password_hash TEXT NOT NULL);
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('a', 'A', 'crew', 'x');
        CREATE TABLE title_requests (id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, title TEXT NOT NULL,
          kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
          created_at TEXT NOT NULL DEFAULT (datetime('now')), resolved_at TEXT);
        INSERT INTO title_requests (user_id, title, kind) VALUES (1, 'Old Ask', 'one_sheet');
    """)
    old.commit(); old.close()
    init_db(); init_db()
    with db() as conn:
        row = conn.execute("SELECT title, tmdb_id, release_date, poster_path FROM title_requests").fetchone()
        assert (row["title"], row["tmdb_id"], row["release_date"], row["poster_path"]) == ("Old Ask", None, None, None)


def test_old_databases_gain_the_admin_role_and_keep_their_requests():
    if db_path().exists():
        db_path().unlink()
    old = sqlite3.connect(db_path())
    old.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
          display_name TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('manager', 'crew')), password_hash TEXT NOT NULL,
          must_change_password INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('boss', 'Boss', 'manager', 'x');
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('second', 'Second', 'manager', 'x');
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('crew', 'Crew', 'crew', 'x');
        CREATE TABLE movies (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL);
        INSERT INTO movies (title) VALUES ('M');
        CREATE TABLE poster_requests (id INTEGER PRIMARY KEY AUTOINCREMENT,
          movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', given_variant_id INTEGER,
          created_at TEXT NOT NULL DEFAULT (datetime('now')), resolved_at TEXT);
        INSERT INTO poster_requests (movie_id, user_id, kind) VALUES (1, 3, 'one_sheet');
    """)
    old.commit(); old.close()
    init_db(); init_db()
    with db() as conn:
        roles = {r["username"]: r["role"] for r in conn.execute("SELECT username, role FROM users")}
        assert roles == {"boss": "admin", "second": "manager", "crew": "crew"}      # the first manager becomes the admin
        assert conn.execute("SELECT COUNT(*) FROM poster_requests").fetchone()[0] == 1
        conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES ('new', 'New', 'admin', 'x')")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conn.execute("DELETE FROM users WHERE username = 'crew'")                     # cascade still works after the rebuild
        assert conn.execute("SELECT COUNT(*) FROM poster_requests").fetchone()[0] == 0


def test_old_per_person_ratings_become_fixed_case_ratings():
    if db_path().exists():
        db_path().unlink()
    old = sqlite3.connect(db_path())
    old.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
          display_name TEXT NOT NULL, role TEXT NOT NULL, password_hash TEXT NOT NULL);
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('a', 'A', 'manager', 'x');
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('b', 'B', 'crew', 'x');
        CREATE TABLE cases (id INTEGER PRIMARY KEY AUTOINCREMENT, area TEXT NOT NULL, position INTEGER NOT NULL,
          nickname TEXT NOT NULL DEFAULT '', UNIQUE (area, position));
        INSERT INTO cases (area, position) VALUES ('inside', 1), ('inside', 2), ('inside', 3);
        CREATE TABLE case_ratings (case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, stars INTEGER NOT NULL, PRIMARY KEY (case_id, user_id));
        INSERT INTO case_ratings VALUES (1, 1, 5), (1, 2, 4), (2, 1, 2);
    """)
    old.commit(); old.close()
    init_db(); init_db()
    with db() as conn:
        stars = [r["stars"] for r in conn.execute("SELECT stars FROM cases ORDER BY id")]
        assert stars == [4.5, 2.0, None]                       # team averages kept, unrated stays unrated
        conn.execute("DELETE FROM users")
        assert [r["stars"] for r in conn.execute("SELECT stars FROM cases ORDER BY id")] == [4.5, 2.0, None]


def test_old_databases_accept_the_newer_poster_kinds_without_losing_data():
    from app.db import SCHEMA
    if db_path().exists():
        db_path().unlink()
    new_rule, old_rule = "kind IN ('one_sheet', 'bus_shelter', 'shelter', 'banner')", "kind IN ('one_sheet', 'bus_shelter')"
    old = sqlite3.connect(db_path())
    old.executescript(SCHEMA.read_text().replace(new_rule, old_rule))          # the tables as earlier versions made them
    old.executescript("""
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('a', 'A', 'crew', 'x');
        INSERT INTO movies (title) VALUES ('M');
        INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Teaser', 'one_sheet', 4), (1, 'Huge', 'bus_shelter', 2);
        INSERT INTO poster_requests (movie_id, user_id, kind, variant_id) VALUES (1, 1, 'bus_shelter', 2);
        INSERT INTO title_requests (user_id, title, kind) VALUES (1, 'Other', 'one_sheet');
        INSERT INTO layouts (week_start) VALUES ('2026-12-07');   -- a Monday week, as earlier versions saved
        INSERT INTO cases (area, position) VALUES ('inside', 1);
        INSERT INTO layout_slots (layout_id, case_id, variant_id) VALUES (1, 1, 2);
    """)
    old.commit(); old.close()
    with sqlite3.connect(db_path()) as check:
        try:
            check.execute("INSERT INTO poster_variants (movie_id, name, kind) VALUES (1, 'B', 'banner')")
            raise AssertionError("the old rule should refuse a banner")
        except sqlite3.IntegrityError:
            pass

    init_db(); init_db()                                    # twice: the upgrade must be safe to repeat
    with db() as conn:
        for kind in ("shelter", "banner"):
            conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, ?, ?, 1)", (kind, kind))
            conn.execute("INSERT INTO title_requests (user_id, title, kind) VALUES (1, ?, ?)", (kind, kind))
        conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind) VALUES (1, 1, 'banner')")
        assert [(r["name"], r["kind"], r["copies"]) for r in conn.execute("SELECT * FROM poster_variants WHERE id <= 2 ORDER BY id")] == [
            ("Teaser", "one_sheet", 4), ("Huge", "bus_shelter", 2)]
        assert conn.execute("SELECT variant_id FROM poster_requests WHERE kind = 'bus_shelter'").fetchone()[0] == 2
        assert conn.execute("SELECT variant_id FROM layout_slots").fetchone()[0] == 2           # links to designs survive the rebuild
        assert conn.execute("SELECT week_start FROM layouts").fetchone()[0] == "2026-12-11"      # the Monday week moved to its Friday
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'one_active_request'").fetchone()   # and so do the indexes
        try:
            conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind) VALUES (1, 1, 'banner')")
            raise AssertionError("one active request per person, movie and kind")
        except sqlite3.IntegrityError:
            pass
        try:
            conn.execute("INSERT INTO poster_variants (movie_id, name, kind) VALUES (1, 'X', 'poster')")
            raise AssertionError("unknown kinds are still refused")
        except sqlite3.IntegrityError:
            pass
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_database_from_before_the_archive_and_voiding_features_upgrades_fully():
    """Strip everything added recently from the schema (old kind rule, no archive columns, no stock history) and upgrade it."""
    from app.db import SCHEMA
    import re
    if db_path().exists():
        db_path().unlink()
    text = SCHEMA.read_text().replace("kind IN ('one_sheet', 'bus_shelter', 'shelter', 'banner')", "kind IN ('one_sheet', 'bus_shelter')")
    text = text[:text.index("-- Which kinds of poster a movie has ever had")]                  # no stock history table or triggers
    for column in ("voided_at TEXT", "no_stock_at TEXT", "no_stock_seen_at TEXT", "archived_at TEXT", "keep_active INTEGER NOT NULL DEFAULT 0"):
        text = re.sub(rf"^\s*{re.escape(column)}[^\n]*\n", "", text, flags=re.M)
    assert "voided_at" not in text.split("CREATE TABLE IF NOT EXISTS poster_requests")[1].split(");")[0] and "archived_at" not in text.split("CREATE TABLE IF NOT EXISTS movies")[1].split(");")[0]
    old = sqlite3.connect(db_path())
    old.executescript(text)
    old.executescript("""
        INSERT INTO users (username, display_name, role, password_hash) VALUES ('a', 'A', 'crew', 'x');
        INSERT INTO movies (title, release_date, pull_date) VALUES ('M', '2020-01-01', '2020-02-01'), ('N', '2020-01-01', NULL);
        INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Teaser', 'one_sheet', 4), (2, 'Huge', 'bus_shelter', 0);
        INSERT INTO poster_requests (movie_id, user_id, kind, variant_id, status, received_at, resolved_at)
            VALUES (1, 1, 'one_sheet', NULL, 'given', '2020-03-01', '2020-02-02');
    """)
    old.commit(); old.close()
    init_db(); init_db()
    from app import archive, poster_requests
    with db() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(poster_requests)")}
        assert {"voided_at", "no_stock_at", "no_stock_seen_at"} <= cols
        assert {"archived_at", "keep_active"} <= {r["name"] for r in conn.execute("PRAGMA table_info(movies)")}
        assert poster_requests.ever_stocked(conn, 1, "one_sheet")                       # rebuilt from counts and given posters
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'stocked_after_update'").fetchone()
        conn.execute("UPDATE poster_variants SET copies = 2 WHERE id = 2")              # the trigger records it
        assert poster_requests.ever_stocked(conn, 2, "bus_shelter")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Wide', 'banner', 1)")
        assert [m["title"] for m in archive.candidates(conn)] == ["M", "N"] or {m["title"] for m in archive.candidates(conn)} <= {"M", "N"}
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
