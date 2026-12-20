from contextlib import contextmanager

from app import cases, config, poster_requests as pr
from app.db import db, db_path, init_db


def only_ready_and_confirm(news):
    return {"ready": news["ready"], "confirm": news["confirm"]}


def entry(request_id, asked, **extra):
    return {"id": request_id, "created_at": asked, **extra}


def test_line_is_ordered_only_by_when_people_asked():
    line = pr.rank([entry(1, "2026-12-01 09:00:00"), entry(2, "2026-12-03 09:00:00"),
                    entry(3, "2026-12-01 08:00:00"), entry(4, "2026-12-01 09:00:00")], {1: 10})
    assert [r["id"] for r in line] == [3, 1, 4, 2]                 # earliest first; a tie goes to the lower id
    assert [r["position"] for r in line] == [1, 2, 3, 4]


def test_only_as_many_people_as_there_are_copies_get_one():
    line = pr.rank([entry(n, f"2026-12-0{n} 09:00:00") for n in (1, 2, 3, 4)], {1: 2})
    assert [r["gets"] for r in line] == [True, True, False, False]
    assert not any(r["gets"] for r in pr.rank([entry(1, "2026-12-01 09:00:00")], {1: 0}))
    assert not any(r["gets"] for r in pr.rank([entry(1, "2026-12-01 09:00:00")], {}))
    assert pr.rank([], {1: 3}) == []


def test_ranking_does_not_change_the_input():
    original = [entry(2, "b"), entry(1, "a")]
    pr.rank(original, {1: 1})
    assert [r["id"] for r in original] == [2, 1]


def test_a_specific_design_only_gets_a_copy_of_that_design():
    line = pr.rank([entry(1, "a", variant_id=1), entry(2, "b", variant_id=1), entry(3, "c", variant_id=2)],
                   {1: 1, 2: 1})
    # two copies, so only the first two in line are guaranteed one; the third is past that point and is Short
    assert [(r["gets"], r["gets_variant_id"]) for r in line] == [(True, 1), (False, None), (False, None)]


def test_a_specific_design_that_is_sold_out_is_short_even_if_others_remain():
    line = pr.rank([entry(1, "a", variant_id=1)], {1: 0, 2: 5})
    assert line[0]["gets"] is False


def test_any_design_avoids_a_design_someone_behind_them_asked_for():
    # Ann takes any; Bo wants design 1 by name. One copy of each: Ann must be steered to design 2.
    line = pr.rank([entry(1, "a", variant_id=None), entry(2, "b", variant_id=1)], {1: 1, 2: 1})
    assert [(r["gets"], r["gets_variant_id"]) for r in line] == [(True, 2), (True, 1)]


def test_any_design_takes_what_is_left_when_nothing_else_is_free():
    line = pr.rank([entry(1, "a", variant_id=None), entry(2, "b", variant_id=1)], {1: 1})
    assert [(r["gets"], r["gets_variant_id"]) for r in line] == [(False, None), (True, 1)] or \
           [(r["gets"]) for r in line] == [True, False]
    # whichever is chosen, exactly one copy is handed out and nobody gets a design with no stock
    assert sum(r["gets"] for r in line) == 1


def test_the_earlier_request_gets_a_contested_design():
    line = pr.rank([entry(2, "z", variant_id=1), entry(1, "a", variant_id=1)], {1: 1})
    assert [(r["id"], r["gets"]) for r in line] == [(1, True), (2, False)]


@contextmanager
def fresh_db():
    """Empty database: movie 1 with a one-sheet (3 copies) and a bus shelter (1 copy), and three crew members."""
    for path in (db_path(), config.config_path()):
        if path.exists():
            path.unlink()
    init_db()
    with db() as conn:
        for name in ("ann", "bo", "cy"):
            conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, 'crew', 'x')",
                         (name, name.title()))
        conn.execute("INSERT INTO movies (title, pull_date) VALUES ('Big Movie', '2000-01-01')")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Teaser', 'one_sheet', 3)")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Final', 'one_sheet', 0)")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'Huge', 'bus_shelter', 1)")
        yield conn


def expect_error(action, words):
    try:
        action()
    except pr.RequestError as err:
        assert words in str(err), str(err)
        return
    raise AssertionError("no error was raised")


def test_the_two_kinds_have_separate_lines_and_stock():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet")
        pr.add_request(conn, 1, 2, "bus_shelter")
        pr.add_request(conn, 1, 1, "bus_shelter")
        queues = pr.queues_for(conn, 1)
        assert queues[(1, "one_sheet")]["stock"] == 3 and len(queues[(1, "one_sheet")]["waiting"]) == 1
        shelter = queues[(1, "bus_shelter")]
        assert shelter["stock"] == 1 and [r["gets"] for r in shelter["waiting"]] == [True, False]
        assert [r["display_name"] for r in shelter["waiting"]] == ["Bo", "Ann"]   # Bo asked first


def test_asking_first_decides_the_order_for_everyone():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 3, "bus_shelter")      # Cy asks first
        pr.add_request(conn, 1, 1, "bus_shelter")      # Ann asks later
        line = pr.queues_for(conn, 1)[(1, "bus_shelter")]["waiting"]
        assert [r["display_name"] for r in line] == ["Cy", "Ann"] and [r["gets"] for r in line] == [True, False]
        conn.execute("UPDATE poster_requests SET created_at = '2020-01-01 00:00:00' WHERE user_id = 1")
        line = pr.queues_for(conn, 1)[(1, "bus_shelter")]["waiting"]
        assert [r["display_name"] for r in line] == ["Ann", "Cy"]            # only the time matters



def test_one_request_per_person_movie_and_kind():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet")
        expect_error(lambda: pr.add_request(conn, 1, 1, "one_sheet"), "Already asked")
        expect_error(lambda: pr.add_request(conn, 1, 1, "poster"), "Choose")
        pr.add_request(conn, 1, 1, "bus_shelter")      # a different kind is fine
        pr.add_request(conn, 1, 2, "one_sheet")        # and so is another person


def test_giving_a_poster_takes_one_copy_out_of_stock_and_undo_returns_it():
    with fresh_db() as conn:
        request_id = pr.add_request(conn, 1, 1, "one_sheet")
        row, variant = pr.give(conn, request_id, 1)
        assert variant["name"] == "Teaser"
        assert conn.execute("SELECT copies FROM poster_variants WHERE id = 1").fetchone()[0] == 2
        queues = pr.queues_for(conn, 1)[(1, "one_sheet")]
        assert queues["waiting"] == [] and [r["display_name"] for r in queues["given"]] == ["Ann"]
        expect_error(lambda: pr.add_request(conn, 1, 1, "one_sheet"), "Already got")
        expect_error(lambda: pr.give(conn, request_id, 1), "isn't waiting")

        assert pr.undo_give(conn, request_id) is True
        assert conn.execute("SELECT copies FROM poster_variants WHERE id = 1").fetchone()[0] == 3
        assert len(pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]) == 1
        expect_error(lambda: pr.undo_give(conn, request_id), "wasn't marked")


def test_giving_checks_the_poster_and_the_stock():
    with fresh_db() as conn:
        request_id = pr.add_request(conn, 1, 1, "one_sheet")
        expect_error(lambda: pr.give(conn, request_id, 3), "one-sheet")      # a bus shelter can't fill a one-sheet request
        expect_error(lambda: pr.give(conn, request_id, 2), "no copies")      # Final has none left
        expect_error(lambda: pr.give(conn, request_id, 99), "Pick one")
        assert conn.execute("SELECT SUM(copies) FROM poster_variants").fetchone()[0] == 4   # nothing changed


def test_undo_after_the_poster_was_deleted_still_puts_them_back_in_line():
    with fresh_db() as conn:
        request_id = pr.add_request(conn, 1, 1, "bus_shelter")
        pr.give(conn, request_id, 3)
        conn.execute("DELETE FROM poster_variants WHERE id = 3")
        assert pr.undo_give(conn, request_id) is False
        assert len(pr.queues_for(conn, 1)[(1, "bus_shelter")]["waiting"]) == 1


def test_cancelling_and_asking_again():
    with fresh_db() as conn:
        request_id = pr.add_request(conn, 1, 1, "one_sheet")
        pr.cancel(conn, request_id)
        expect_error(lambda: pr.cancel(conn, request_id), "isn't waiting")
        assert pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"] == []
        pr.add_request(conn, 1, 1, "one_sheet")                              # a cancelled request doesn't block a new one


def test_deactivated_people_leave_every_line_and_deleting_a_movie_removes_its_requests():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet")
        pr.add_request(conn, 1, 1, "bus_shelter")
        kept = pr.add_request(conn, 1, 2, "one_sheet")
        assert pr.cancel_waiting_for_user(conn, 1) == 2
        assert [r["id"] for r in pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]] == [kept]
        conn.execute("DELETE FROM movies")
        assert conn.execute("SELECT COUNT(*) FROM poster_requests").fetchone()[0] == 0


def test_the_overview_covers_every_movie_in_one_pass():
    with fresh_db() as conn:
        conn.execute("INSERT INTO movies (title) VALUES ('Other')")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (2, 'Only', 'one_sheet', 1)")
        pr.add_request(conn, 1, 1, "one_sheet")
        pr.add_request(conn, 2, 2, "one_sheet")
        pr.add_request(conn, 2, 3, "one_sheet")
        queues = pr.queues_for(conn)
        assert {key for key, q in queues.items() if q["waiting"]} == {(1, "one_sheet"), (2, "one_sheet")}
        assert [r["gets"] for r in queues[(2, "one_sheet")]["waiting"]] == [True, False]   # Bo asked first, takes the only copy


def test_requests_remember_their_design_and_the_design_must_fit():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet", 1)
        pr.add_request(conn, 1, 2, "one_sheet")                                   # any design
        line = pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]
        assert [r["variant_id"] for r in line] == [1, None]
        expect_error(lambda: pr.add_request(conn, 1, 3, "one_sheet", 3), "isn't one of")   # a bus shelter design
        expect_error(lambda: pr.add_request(conn, 1, 3, "one_sheet", 99), "isn't one of")
        assert pr.check_design(conn, 1, "one_sheet", None) is None


def test_a_sold_out_design_can_still_be_asked_for_but_is_marked_short():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet", 2)                                # Final has 0 copies
        pr.add_request(conn, 1, 2, "one_sheet")
        line = pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]
        assert [r["gets"] for r in line] == [False, True]


def test_changing_the_design_keeps_the_place_in_line():
    with fresh_db() as conn:
        first = pr.add_request(conn, 1, 1, "one_sheet", 2)
        pr.add_request(conn, 1, 2, "one_sheet")
        pr.set_design(conn, first, 1)
        line = pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]
        assert [r["display_name"] for r in line] == ["Ann", "Bo"] and line[0]["variant_id"] == 1 and line[0]["gets"]
        pr.set_design(conn, first, None)
        assert pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"][0]["variant_id"] is None
        expect_error(lambda: pr.set_design(conn, first, 3), "isn't one of")
        pr.cancel(conn, first)
        expect_error(lambda: pr.set_design(conn, first, 1), "isn't waiting")


def test_deleting_a_design_turns_its_requests_into_any_design():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet", 1)
        conn.execute("DELETE FROM poster_variants WHERE id = 1")
        assert conn.execute("SELECT variant_id FROM poster_requests").fetchone()[0] is None
        assert len(pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]) == 1


def test_per_design_stock_is_reported():
    with fresh_db() as conn:
        queue = pr.queues_for(conn, 1)[(1, "one_sheet")]
        assert queue["stocks"] == {1: 3, 2: 0} and queue["stock"] == 3


def test_listings_for_active_history_and_former_crew():
    with fresh_db() as conn:
        waiting = pr.add_request(conn, 1, 1, "one_sheet", 1)
        given = pr.add_request(conn, 1, 2, "one_sheet")
        pr.give(conn, given, 1)
        gone = pr.add_request(conn, 1, 3, "bus_shelter")
        cancelled = pr.add_request(conn, 1, 2, "bus_shelter")
        pr.cancel(conn, cancelled)
        assert [r["id"] for r in pr.listing(conn, ("waiting",))] == [waiting, gone]
        assert [(r["display_name"], r["given_name"]) for r in pr.listing(conn, ("given",))] == [("Bo", "Teaser")]
        conn.execute("UPDATE users SET active = 0 WHERE id = 3")
        pr.cancel_waiting_for_user(conn, 3)
        former = pr.listing(conn, ("waiting", "given", "cancelled"), user_active=False)
        assert [(r["id"], r["status"]) for r in former] == [(gone, "cancelled")]


def test_title_requests_need_no_movie_and_leave_with_the_person():
    with fresh_db() as conn:
        pr.add_title_request(conn, 1, "  Some  New Film ", "one_sheet")
        assert conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0] == 1          # still only Big Movie
        assert [(r["title"], r["kind_label"]) for r in pr.waiting_titles(conn)] == [("Some New Film", "One-sheet")]
        expect_error(lambda: pr.add_title_request(conn, 1, "some new film", "one_sheet"), "Already asked")
        expect_error(lambda: pr.add_title_request(conn, 2, "big movie", "one_sheet"), "already in the inventory")
        expect_error(lambda: pr.add_title_request(conn, 2, "   ", "one_sheet"), "Enter the title")
        expect_error(lambda: pr.add_title_request(conn, 2, "X", "poster"), "Choose")
        pr.add_title_request(conn, 2, "Some New Film", "bus_shelter")               # another person or kind is fine
        assert pr.cancel_waiting_for_user(conn, 1) == 1
        assert [r["display_name"] for r in pr.waiting_titles(conn)] == ["Bo"]
        request_id = pr.waiting_titles(conn)[0]["id"]
        pr.cancel_title_request(conn, request_id)
        expect_error(lambda: pr.cancel_title_request(conn, request_id), "isn't waiting")


def test_adding_a_title_connects_waiting_requests_for_any_design():
    with fresh_db() as conn:
        first = pr.add_title_request(conn, 1, "Matched Film", "one_sheet", tmdb_id=500, release_date="2027-01-01")
        pr.add_title_request(conn, 2, "Matched Film", "bus_shelter", tmdb_id=500)
        pr.add_title_request(conn, 3, "matched film", "one_sheet")                 # typed by hand, matches by title
        pr.add_title_request(conn, 3, "Other Film", "one_sheet", tmdb_id=600)      # a different title is left alone
        expect_error(lambda: pr.add_title_request(conn, 1, "Matched Film (2027)", "one_sheet", tmdb_id=500), "Already asked")
        conn.execute("INSERT INTO movies (tmdb_id, title) VALUES (500, 'Matched Film')")
        movie_id = conn.execute("SELECT id FROM movies WHERE tmdb_id = 500").fetchone()[0]
        asked_at = conn.execute("SELECT created_at FROM title_requests WHERE id = ?", (first,)).fetchone()[0]
        assert pr.adopt_title_requests(conn, movie_id, "Matched Film", 500) == 3
        rows = conn.execute("SELECT user_id, kind, variant_id, status, created_at FROM poster_requests WHERE movie_id = ? ORDER BY user_id",
                            (movie_id,)).fetchall()
        assert [(r["user_id"], r["kind"], r["variant_id"], r["status"]) for r in rows] == [
            (1, "one_sheet", None, "waiting"), (2, "bus_shelter", None, "waiting"), (3, "one_sheet", None, "waiting")]
        assert rows[0]["created_at"] == asked_at                                  # keeps their original place in line
        assert [t["title"] for t in pr.waiting_titles(conn)] == ["Other Film"]
        expect_error(lambda: pr.add_title_request(conn, 1, "Matched Film", "one_sheet", tmdb_id=500), "already in the inventory")


def test_connecting_skips_people_who_already_asked_for_the_movie():
    with fresh_db() as conn:
        pr.add_title_request(conn, 1, "Late Film", "one_sheet", tmdb_id=7)
        conn.execute("INSERT INTO movies (tmdb_id, title) VALUES (7, 'Late Film')")
        movie_id = conn.execute("SELECT id FROM movies WHERE tmdb_id = 7").fetchone()[0]
        conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind) VALUES (?, 1, 'one_sheet')", (movie_id,))
        assert pr.adopt_title_requests(conn, movie_id, "Late Film", 7) == 0
        assert pr.waiting_titles(conn) == []
        assert conn.execute("SELECT COUNT(*) FROM poster_requests WHERE movie_id = ?", (movie_id,)).fetchone()[0] == 1


def test_listing_can_be_limited_to_one_person():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet")
        pr.add_request(conn, 1, 2, "one_sheet")
        mine = pr.listing(conn, ("waiting", "given", "cancelled"), user_id=2)
        assert [r["display_name"] for r in mine] == ["Bo"]


def test_an_older_request_date_moves_a_request_up_the_line():
    db_path().unlink(missing_ok=True)
    init_db()
    with db() as conn:
        for name in ("a", "b"):
            conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, 'crew', 'x')", (name, name))
        conn.execute("INSERT INTO movies (title) VALUES ('Movie')")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (1, 'v', 'one_sheet', 1)")
        pr.add_request(conn, 1, 1, "one_sheet")                                   # asked today, through the app
        pr.add_request(conn, 1, 2, "one_sheet", None, "2025-03-01 10:00:00")      # asked on paper last year
        line = pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]
        assert [r["user_id"] for r in line] == [2, 1] and [r["gets"] for r in line] == [True, False]
        pr.add_title_request(conn, 1, "Not Here Yet", "one_sheet", None, None, None, "2024-01-02 09:00:00")
        assert conn.execute("SELECT created_at FROM title_requests").fetchone()[0] == "2024-01-02 09:00:00"
        conn.execute("INSERT INTO movies (title) VALUES ('Not Here Yet')")
        assert pr.adopt_title_requests(conn, 2, "Not Here Yet") == 1
        assert conn.execute("SELECT created_at FROM poster_requests WHERE movie_id = 2").fetchone()[0] == "2024-01-02 09:00:00"


def test_posters_are_only_given_on_or_after_the_pull_date():
    from datetime import date, timedelta
    with fresh_db() as conn:
        request_id = pr.add_request(conn, 1, 1, "one_sheet")
        today, tomorrow = date.today(), date.today() + timedelta(days=1)
        conn.execute("UPDATE movies SET pull_date = NULL WHERE id = 1")
        expect_error(lambda: pr.give(conn, request_id, 1), "No pull date")
        conn.execute("UPDATE movies SET pull_date = ? WHERE id = 1", (tomorrow.isoformat(),))
        expect_error(lambda: pr.give(conn, request_id, 1), f"on or after the pull date ({tomorrow.isoformat()})")
        assert conn.execute("SELECT copies FROM poster_variants WHERE id = 1").fetchone()[0] == 3     # nothing changed
        conn.execute("UPDATE movies SET pull_date = ? WHERE id = 1", (today.isoformat(),))
        pr.give(conn, request_id, 1)                                                                    # the pull date itself is allowed
        assert conn.execute("SELECT copies FROM poster_variants WHERE id = 1").fetchone()[0] == 2
    assert pr.give_block("2000-01-01") is None and "No pull date" in pr.give_block("") and "No pull date" in pr.give_block("junk")


def test_a_title_that_leaves_the_locked_layouts_gets_its_pull_date():
    from app import layouts
    from datetime import date
    with fresh_db() as conn:
        conn.execute("UPDATE movies SET release_date = '2026-01-01', pull_date = NULL WHERE id = 1")
        case = conn.execute("SELECT id FROM cases LIMIT 1").fetchone()
        if case is None:
            conn.execute("INSERT INTO cases (area, position) VALUES ('inside', 1)")
            case = conn.execute("SELECT id FROM cases LIMIT 1").fetchone()
        def week(start, locked, variant):
            lid = conn.execute("INSERT INTO layouts (week_start, locked) VALUES (?, ?)", (start, locked)).lastrowid
            conn.execute("INSERT INTO layout_slots (layout_id, case_id, variant_id) VALUES (?, ?, ?)", (lid, case["id"], variant))
        week("2026-02-02", 1, 1)       # on the layout
        week("2026-02-09", 1, 1)       # still on it
        today = date(2026, 3, 1)
        assert layouts.auto_pull_dates(conn, today) == []                         # nothing has dropped off yet
        week("2026-02-16", 0, None)    # a draft week without it doesn't count
        assert layouts.auto_pull_dates(conn, today) == []
        conn.execute("UPDATE layouts SET locked = 1 WHERE week_start = '2026-02-16'")
        week("2026-02-23", 1, None)
        assert layouts.auto_pull_dates(conn, today) == [(1, "Big Movie", "2026-02-16")]
        assert conn.execute("SELECT pull_date FROM movies WHERE id = 1").fetchone()[0] == "2026-02-16"
        assert layouts.auto_pull_dates(conn, today) == []                         # done once
        assert "auto_pull_date" in conn.execute("SELECT group_concat(action) FROM audit_log").fetchone()[0]
        # a date a person set is never replaced
        conn.execute("UPDATE movies SET pull_date = '2026-05-05' WHERE id = 1")
        assert layouts.auto_pull_dates(conn, today) == [] and conn.execute("SELECT pull_date FROM movies").fetchone()[0] == "2026-05-05"


def test_the_pull_date_waits_for_the_opening_date_and_for_a_later_week():
    from app import layouts
    from datetime import date
    with fresh_db() as conn:
        conn.execute("INSERT INTO cases (area, position) VALUES ('inside', 1)")
        case = conn.execute("SELECT id FROM cases LIMIT 1").fetchone()
        def week(start, variant):
            lid = conn.execute("INSERT INTO layouts (week_start, locked) VALUES (?, 1)", (start,)).lastrowid
            conn.execute("INSERT INTO layout_slots (layout_id, case_id, variant_id) VALUES (?, ?, ?)", (lid, case["id"], variant))
        week("2026-02-02", 1); week("2026-02-09", None)
        conn.execute("UPDATE movies SET release_date = '2026-03-20', pull_date = NULL WHERE id = 1")      # opens after it left the layouts
        assert layouts.auto_pull_dates(conn, date(2026, 4, 1)) == []
        conn.execute("UPDATE movies SET release_date = '2026-02-05'")
        assert layouts.auto_pull_dates(conn, date(2026, 2, 8)) == []                                     # the week it leaves hasn't started
        assert layouts.auto_pull_dates(conn, date(2026, 2, 9)) == [(1, "Big Movie", "2026-02-09")]


def test_notifications_follow_a_poster_from_ready_to_received():
    from datetime import date, timedelta
    with fresh_db() as conn:
        first = pr.add_request(conn, 1, 1, "one_sheet")
        second = pr.add_request(conn, 1, 2, "one_sheet")
        conn.execute("UPDATE poster_variants SET copies = 1 WHERE id = 1")
        conn.execute("UPDATE movies SET pull_date = ? WHERE id = 1", ((date.today() + timedelta(days=3)).isoformat(),))
        assert only_ready_and_confirm(pr.notifications_for(conn, 1)) == {"ready": [], "confirm": []}                  # before the pull date nothing is ready
        conn.execute("UPDATE movies SET pull_date = ? WHERE id = 1", (date.today().isoformat(),))
        mine = pr.notifications_for(conn, 1)
        assert [n["id"] for n in mine["ready"]] == [first] and mine["ready"][0]["design"] == "Teaser"
        assert only_ready_and_confirm(pr.notifications_for(conn, 2)) == {"ready": [], "confirm": []}                  # second in line, only one copy: short
        pr.give(conn, first, 1)
        after = pr.notifications_for(conn, 1)
        assert after["ready"] == [] and [n["id"] for n in after["confirm"]] == [first]
        expect_error(lambda: pr.receive(conn, first, 2), "belongs to someone else")
        expect_error(lambda: pr.receive(conn, second, 2), "hasn't been marked as given")
        pr.receive(conn, first, 1)
        assert only_ready_and_confirm(pr.notifications_for(conn, 1)) == {"ready": [], "confirm": []}
        expect_error(lambda: pr.receive(conn, first, 1), "already confirmed")
        expect_error(lambda: pr.undo_give(conn, first), "can't be undone")
        archive = [r for r in pr.listing(conn, ("given",)) if r["received_at"]]
        assert [r["id"] for r in archive] == [first]


def test_posters_given_before_confirmations_existed_go_to_the_archive():
    import sqlite3
    db_path().unlink(missing_ok=True)
    init_db()
    with db() as conn:
        conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES ('a', 'A', 'crew', 'x')")
        conn.execute("INSERT INTO movies (title) VALUES ('Old')")
        conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind, status, resolved_at) VALUES (1, 1, 'one_sheet', 'given', '2025-01-01 10:00:00')")
        conn.execute("ALTER TABLE poster_requests DROP COLUMN received_at")
    init_db()                                                         # the upgrade adds the column and archives what was already given
    with db() as conn:
        assert conn.execute("SELECT received_at FROM poster_requests").fetchone()[0] == "2025-01-01 10:00:00"
        assert only_ready_and_confirm(pr.notifications_for(conn, 1)) == {"ready": [], "confirm": []}


# ---- reserving copies for people who asked by name ----
def test_only_as_many_people_as_copies_are_guaranteed_then_specific_designs_are_assigned_first():
    waiting = [{"id": 1, "created_at": "1", "variant_id": None},
               {"id": 2, "created_at": "2", "variant_id": 10},
               {"id": 3, "created_at": "3", "variant_id": 11}]
    ranked = pr.rank(waiting, {10: 1, 11: 1})
    assert [r["gets"] for r in ranked] == [True, True, False]        # two copies: the third person is past the point and Short
    assert [r["gets_variant_id"] for r in ranked] == [11, 10, None]  # the specific design is kept; the any-design person gets what is left
    assert ranked[0]["open_designs"] == [11] and ranked[1]["open_designs"] == [10] and ranked[2]["open_designs"] == []


def test_any_design_dropdown_lists_only_designs_with_copies_left_after_specifics():
    waiting = [{"id": 1, "created_at": "1", "variant_id": None},
               {"id": 2, "created_at": "2", "variant_id": 10},
               {"id": 3, "created_at": "3", "variant_id": 10}]
    ranked = pr.rank(waiting, {10: 2, 11: 1, 12: 1})                 # four copies, everyone is guaranteed one
    assert ranked[0]["open_designs"] == [11, 12]
    assert all(r["gets"] for r in ranked)


def test_a_person_inside_the_guaranteed_group_whose_design_ran_out_can_swap_or_cancel():
    # two copies each of A (1) and B (2): V wants A, W any, X wants A, Y wants A, Z wants B
    line = [{"id": 1, "created_at": "1", "variant_id": 1}, {"id": 2, "created_at": "2", "variant_id": None},
            {"id": 3, "created_at": "3", "variant_id": 1}, {"id": 4, "created_at": "4", "variant_id": 1},
            {"id": 5, "created_at": "5", "variant_id": 2}]
    ranked = pr.rank(line, {1: 2, 2: 2})
    got = {r["id"]: (r["gets"], r["gets_variant_id"]) for r in ranked}
    assert got == {1: (True, 1), 2: (True, 2), 3: (True, 1), 4: (False, None), 5: (False, None)}
    y, z = ranked[3], ranked[4]
    assert y["design_gone"] and y["swap_designs"] == [2]            # inside the group: may change to B or cancel
    assert not z.get("design_gone")                                   # past the guaranteed count: plain Short
    # Y changes to B: stock is used up and Z gets nothing
    line[3]["variant_id"] = 2
    changed = {r["id"]: r["gets"] for r in pr.rank(line, {1: 2, 2: 2})}
    assert changed == {1: True, 2: True, 3: True, 4: True, 5: False}
    # Y cancels: Z moves inside the group and gets B
    cancelled = {r["id"]: (r["gets"], r["gets_variant_id"]) for r in pr.rank([e for e in line if e["id"] != 4], {1: 2, 2: 2})}
    assert cancelled == {1: (True, 1), 2: (True, 2), 3: (True, 1), 5: (True, 2)}


def test_a_person_can_switch_only_to_a_design_with_more_copies_than_requests():
    with fresh_db() as conn:
        pr.add_request(conn, 1, 1, "one_sheet", 1)                                # Ann asks for design 1
        mover = pr.add_request(conn, 1, 2, "one_sheet")
        copies = conn.execute("SELECT copies FROM poster_variants WHERE id = 1").fetchone()["copies"]
        conn.execute("UPDATE poster_variants SET copies = 1 WHERE id = 1")       # one copy, already asked for once
        expect_error(lambda: pr.set_design(conn, mover, 1), "more copies than people")
        conn.execute("UPDATE poster_variants SET copies = 2 WHERE id = 1")       # now two copies for one request
        pr.set_design(conn, mover, 1)
        pr.set_design(conn, mover, None)                                          # Any design is always fine


def test_cancelled_request_keeps_its_place_only_if_asked_again_within_thirty_minutes():
    with fresh_db() as conn:
        first = pr.add_request(conn, 1, 1, "one_sheet", None, "2026-01-01 09:00:00")
        pr.add_request(conn, 1, 2, "one_sheet", None, "2026-01-01 10:00:00")
        pr.cancel(conn, first)
        again = pr.add_request(conn, 1, 1, "one_sheet")
        assert conn.execute("SELECT created_at FROM poster_requests WHERE id = ?", (again,)).fetchone()["created_at"] == "2026-01-01 09:00:00"
        assert [r["display_name"] for r in pr.queues_for(conn, 1)[(1, "one_sheet")]["waiting"]] == ["Ann", "Bo"]
        pr.cancel(conn, again)
        conn.execute("UPDATE poster_requests SET resolved_at = datetime('now', '-31 minutes') WHERE status = 'cancelled'")
        late = pr.add_request(conn, 1, 1, "one_sheet")
        assert conn.execute("SELECT created_at FROM poster_requests WHERE id = ?", (late,)).fetchone()["created_at"] > "2026-01-02"


def test_a_request_closed_by_management_does_not_keep_its_place():
    with fresh_db() as conn:
        first = pr.add_request(conn, 1, 1, "one_sheet", None, "2026-01-01 09:00:00")
        pr.close_no_stock(conn, first)
        again = pr.add_request(conn, 1, 1, "one_sheet")
        assert conn.execute("SELECT created_at FROM poster_requests WHERE id = ?", (again,)).fetchone()["created_at"] > "2026-01-02"


def test_busy_notice_for_a_design_chosen_more_times_than_it_has_copies():
    with fresh_db() as conn:
        movie = dict(conn.execute("SELECT * FROM movies WHERE id = 1").fetchone())
        conn.execute("UPDATE poster_variants SET copies = 1 WHERE id = 1")
        pr.add_request(conn, 1, 1, "one_sheet", 1)
        assert pr.request_notice(conn, movie, "one_sheet", variant_id=1) is None
        pr.add_request(conn, 1, 2, "one_sheet", 1)
        assert pr.request_notice(conn, movie, "one_sheet", variant_id=1) == pr.NOTICE_BUSY
