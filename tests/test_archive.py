from app import archive, layouts
from app.db import db, init_db
from tests.test_layouts import add_movie, day, fresh_db

USER = {"id": None, "username": "boss"}


def add_request(conn, movie_id, status="waiting", received=False):
    conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind, status, received_at) VALUES (?, 1, 'one_sheet', ?, ?)",
                 (movie_id, status, "2026-01-01" if received else None))


def archived_titles(conn):
    return {r["title"] for r in conn.execute("SELECT title FROM movies WHERE archived_at IS NOT NULL")}


def test_pulled_with_no_stock_is_archived():
    with fresh_db() as conn:
        add_movie(conn, "Gone", 5, day(-60), copies=0, pull=day(-1))
        assert [m["title"] for m in archive.sweep(conn)] == ["Gone"]
        assert archived_titles(conn) == {"Gone"}


def test_pulled_with_stock_and_no_requests_is_archived():
    with fresh_db() as conn:
        add_movie(conn, "Spare", 5, day(-60), copies=4, pull=day(0))
        archive.sweep(conn)
        assert archived_titles(conn) == {"Spare"}


def test_waiting_or_unconfirmed_request_keeps_a_stocked_title():
    with fresh_db() as conn:
        waiting, _ = add_movie(conn, "Wanted", 5, day(-60), copies=3, pull=day(-1))
        given, _ = add_movie(conn, "Handed out", 5, day(-60), copies=3, pull=day(-1))
        done, _ = add_movie(conn, "All done", 5, day(-60), copies=3, pull=day(-1))
        add_request(conn, waiting)
        add_request(conn, given, "given")
        add_request(conn, done, "given", received=True)      # confirmed and in the request archive: no longer open
        archive.sweep(conn)
        assert archived_titles(conn) == {"All done"}


def test_titles_not_yet_pulled_stay():
    with fresh_db() as conn:
        add_movie(conn, "Showing", 5, day(-10), copies=0)
        add_movie(conn, "Showing stocked", 5, day(-10), copies=2, pull=day(10))
        add_movie(conn, "Pulls tomorrow", 5, day(-10), copies=0, pull=day(1))
        archive.sweep(conn)
        assert archived_titles(conn) == set()


def test_bring_back_stops_the_automatic_move_and_archiving_again_resets_it():
    with fresh_db() as conn:
        movie_id, _ = add_movie(conn, "Back", 5, day(-60), copies=0, pull=day(-1))
        archive.sweep(conn)
        movie = {"id": movie_id, "title": "Back"}
        archive.restore(conn, USER, movie)
        assert archive.sweep(conn) == []
        assert archived_titles(conn) == set()
        archive.archive(conn, USER, movie)
        assert archived_titles(conn) == {"Back"}
        archive.restore(conn, USER, movie)
        archive.archive(conn, USER, movie)
        assert conn.execute("SELECT keep_active FROM movies WHERE id = ?", (movie_id,)).fetchone()["keep_active"] == 0


def test_archived_titles_are_not_suggested_for_the_layout():
    with fresh_db() as conn:
        movie_id, _ = add_movie(conn, "Hidden", 99, day(-10), copies=5)       # still showing, archived by hand
        add_movie(conn, "Visible", 1, day(-10), copies=5)
        archive.archive(conn, USER, {"id": movie_id, "title": "Hidden"})
        layout_id = layouts.suggest(conn, layouts.week_start_of(day(0)))
        used = {r["title"] for r in conn.execute(
            """SELECT m.title FROM layout_slots s JOIN poster_variants v ON v.id = s.variant_id
               JOIN movies m ON m.id = v.movie_id WHERE s.layout_id = ?""", (layout_id,))}
        assert used == {"Visible"}


def test_old_database_gets_the_new_columns():
    with fresh_db() as conn:
        conn.executescript("ALTER TABLE movies DROP COLUMN archived_at; ALTER TABLE movies DROP COLUMN keep_active;")
    init_db()
    with db() as conn:
        add_movie(conn, "Late", 1, day(-60), copies=0, pull=day(-1))
        assert len(archive.sweep(conn)) == 1


# ---- notices and voiding ----
from app import poster_requests


def movie_row(conn, movie_id):
    return dict(conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone())


def test_notice_for_pulled_or_open_title_with_nothing_in_stock():
    with fresh_db() as conn:
        pulled, _ = add_movie(conn, "Pulled", 1, day(-60), copies=0, pull=day(-1))
        opened, _ = add_movie(conn, "Opened", 1, day(-5), copies=0)
        soon, _ = add_movie(conn, "Soon", 1, day(20), copies=0)
        today, _ = add_movie(conn, "Today", 1, day(0), copies=0)
        for movie_id in (pulled, opened):
            assert poster_requests.request_notice(conn, movie_row(conn, movie_id), "one_sheet") == poster_requests.NOTICE_NO_STOCK
        for movie_id in (soon, today):
            assert poster_requests.request_notice(conn, movie_row(conn, movie_id), "one_sheet") is None
        # a kind with no designs at all counts as no stock
        assert poster_requests.request_notice(conn, movie_row(conn, opened), "banner") == poster_requests.NOTICE_NO_STOCK


def test_busy_notice_only_when_requests_pass_the_stock():
    with fresh_db() as conn:
        movie_id, _ = add_movie(conn, "Busy", 1, day(-5), copies=2)
        movie = movie_row(conn, movie_id)
        conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES ('cy','cy','crew','x')")
        users = [r["id"] for r in conn.execute("SELECT id FROM users")]
        for number, user_id in enumerate(users, start=1):
            poster_requests.add_request(conn, movie_id, user_id, "one_sheet")
            expected = poster_requests.NOTICE_BUSY if number > 2 else None
            assert poster_requests.request_notice(conn, movie, "one_sheet") == expected
        assert len(users) == 3


def test_void_only_when_the_kind_was_never_stocked():
    with fresh_db() as conn:
        never, _ = add_movie(conn, "Never", 1, day(-5), copies=0)
        had, variant = add_movie(conn, "Had", 1, day(-5), copies=3)
        conn.execute("UPDATE poster_variants SET copies = 0 WHERE id = ?", (variant,))      # sold out, still in history
        a = poster_requests.add_request(conn, never, 1, "one_sheet")
        b = poster_requests.add_request(conn, had, 1, "one_sheet")
        assert poster_requests.ever_stocked(conn, had, "one_sheet") and not poster_requests.ever_stocked(conn, never, "one_sheet")
        poster_requests.void(conn, a)
        row = conn.execute("SELECT status, voided_at FROM poster_requests WHERE id = ?", (a,)).fetchone()
        assert row["status"] == "cancelled" and row["voided_at"]
        try:
            poster_requests.void(conn, b)
            assert False
        except poster_requests.RequestError:
            pass


def test_history_is_rebuilt_for_old_data_and_follows_later_counts():
    with fresh_db() as conn:
        movie_id, variant = add_movie(conn, "Late stock", 1, day(-5), copies=0)
        assert not poster_requests.ever_stocked(conn, movie_id, "one_sheet")
        conn.execute("UPDATE poster_variants SET copies = 1 WHERE id = ?", (variant,))
        assert poster_requests.ever_stocked(conn, movie_id, "one_sheet")
        conn.execute("DELETE FROM stocked_history")
    init_db()
    with db() as conn:
        assert poster_requests.ever_stocked(conn, 1, "one_sheet")


# ---- closing as no stock, and the give guard ----
def two_designs(conn):
    movie_id, a = add_movie(conn, "Pair", 1, day(-30), copies=1, pull=day(-1))
    b = conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (?, 'B', 'one_sheet', 1)", (movie_id,)).lastrowid
    return movie_id, a, b


def test_giving_a_design_that_a_specific_requester_needs_is_refused():
    with fresh_db() as conn:
        movie_id, a, b = two_designs(conn)
        first = poster_requests.add_request(conn, movie_id, 1, "one_sheet", None, "2026-01-01 09:00:00")
        poster_requests.add_request(conn, movie_id, 2, "one_sheet", a, "2026-01-02 09:00:00")
        try:
            poster_requests.give(conn, first, a)
            assert False
        except poster_requests.RequestError as err:
            assert "asked for it by name" in str(err)


def test_giving_the_spare_design_is_allowed():
    with fresh_db() as conn:
        movie_id, a, b = two_designs(conn)
        first = poster_requests.add_request(conn, movie_id, 1, "one_sheet", None, "2026-01-01 09:00:00")
        poster_requests.add_request(conn, movie_id, 2, "one_sheet", a, "2026-01-02 09:00:00")
        try:
            poster_requests.give(conn, first, a)
            assert False
        except poster_requests.RequestError:
            pass
        poster_requests.give(conn, first, b)


def test_closing_as_no_stock_tells_the_person_until_they_dismiss_it():
    with fresh_db() as conn:
        movie_id, a, b = two_designs(conn)
        request_id = poster_requests.add_request(conn, movie_id, 2, "one_sheet")
        poster_requests.close_no_stock(conn, request_id)
        row = conn.execute("SELECT status FROM poster_requests WHERE id = ?", (request_id,)).fetchone()
        assert row["status"] == "cancelled"
        news = poster_requests.notifications_for(conn, 2)
        assert [n["id"] for n in news["closed"]] == [request_id]
        assert news["closed_message"].startswith("We're sorry, but there were more requests ahead of you")
        assert poster_requests.notifications_for(conn, 1)["closed"] == []
        try:
            poster_requests.dismiss_closed(conn, request_id, 1)
            assert False
        except poster_requests.RequestError:
            pass
        poster_requests.dismiss_closed(conn, request_id, 2)
        assert poster_requests.notifications_for(conn, 2)["closed"] == []
        try:
            poster_requests.close_no_stock(conn, request_id)
            assert False
        except poster_requests.RequestError:
            pass


def test_the_archive_lists_every_request_and_how_it_ended():
    with fresh_db() as conn:
        for n in range(2, 8):
            conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, 'crew', 'x')", (f"u{n}", f"Person {n}", ))
        movie_id, variant_id = add_movie(conn, "Old Film", 5, day(-60), copies=0, pull=day(-1))
        rows = [  # user, status, extra columns
            (1, "given", "given_variant_id = {v}, received_at = '2026-01-02'"),
            (2, "given", "given_variant_id = {v}"),
            (3, "cancelled", "no_stock_at = '2026-01-03'"),
            (4, "cancelled", "voided_at = '2026-01-03'"),
            (5, "cancelled", "resolved_at = '2026-01-03'"),
            (6, "waiting", "id = id"),
        ]
        for n, (user_id, status, extra) in enumerate(rows):
            conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind, status, created_at) VALUES (?, ?, 'one_sheet', ?, ?)",
                         (movie_id, user_id, status, f"2026-01-0{n + 1} 09:00:00"))
            conn.execute(f"UPDATE poster_requests SET {extra.format(v=variant_id)} WHERE id = last_insert_rowid()")
        archive.sweep(conn)
        history = archive.request_history(conn, [movie_id])[movie_id]
    assert (history["given"], history["short"], history["cancelled"]) == (2, 3, 1)
    outcomes = [e["outcome"] for e in history["entries"]]
    assert outcomes[0].startswith("Given") and outcomes[0].endswith("received")
    assert outcomes[1].endswith("waiting for the person to confirm")
    assert outcomes[2] == "Short: no stock remaining" and outcomes[3].startswith("Short: voided")
    assert outcomes[4] == "Cancelled" and outcomes[5].startswith("Short: still waiting")
    assert [e["person"] for e in history["entries"]][:2] == ["ann", "bo"]            # in line order


def test_a_title_with_no_requests_has_an_empty_history():
    with fresh_db() as conn:
        movie_id, _ = add_movie(conn, "Quiet", 5, day(-60), copies=0, pull=day(-1))
        assert archive.request_history(conn, [movie_id])[movie_id] == {"entries": [], "given": 0, "short": 0, "cancelled": 0}
        assert archive.request_history(conn, []) == {}
