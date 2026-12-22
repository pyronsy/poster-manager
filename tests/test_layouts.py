from contextlib import contextmanager
from datetime import date, timedelta

from app import cases, config, layouts
from app.db import db, db_path, init_db


@contextmanager
def fresh_db():
    """An empty database for one test: three inside cases (ids 1-3), two outdoor cases (ids 4-5), two users."""
    for path in (db_path(), config.config_path()):
        if path.exists():
            path.unlink()
    init_db()
    with db() as conn:
        for name in ("ann", "bo"):
            conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, 'crew', 'x')",
                         (name, name))
        cases.save_area(conn, "inside", "", 3)
        cases.save_area(conn, "outdoor", "", 2)
        yield conn


def day(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def add_movie(conn, title, popularity, opens, copies=5, pull=None):
    movie_id = conn.execute("INSERT INTO movies (title, popularity, release_date, pull_date) VALUES (?, ?, ?, ?)",
                            (title, popularity, opens, pull)).lastrowid
    variant_id = conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (?, 'Standard', 'one_sheet', ?)",
                              (movie_id, copies)).lastrowid
    return movie_id, variant_id


def titles_by_case(conn, layout_id):
    rows = conn.execute("""SELECT s.case_id, m.title FROM layout_slots s
                           JOIN poster_variants v ON v.id = s.variant_id JOIN movies m ON m.id = v.movie_id
                           WHERE s.layout_id = ?""", (layout_id,))
    return {r["case_id"]: r["title"] for r in rows}


def test_weeks_start_on_friday_and_label():
    assert layouts.week_start_of("2026-12-09") == date(2026, 12, 4)       # a Wednesday belongs to the week that began the Friday before
    assert layouts.week_start_of("2026-12-04") == date(2026, 12, 4)       # a Friday starts its own week
    assert layouts.week_start_of("2026-12-10") == date(2026, 12, 4)       # Thursday is the last day of the week
    assert layouts.week_start_of("2026-12-11") == date(2026, 12, 11)
    assert layouts.week_label(date(2026, 12, 4)) == "Week of Fri Dec 4, 2026"
    today = date.today()
    assert layouts.week_start_of("not a date") == today - timedelta(days=(today.weekday() - 4) % 7)


def set_stars(conn, case_id, stars):
    conn.execute("UPDATE cases SET stars = ? WHERE id = ?", (stars, case_id))


def test_suggest_uses_each_cases_fixed_rating():
    with fresh_db() as conn:
        for title, pop in (("A", 100), ("B", 50), ("C", 10)):
            add_movie(conn, title, pop, day(10))
        for case_id, stars in ((1, 1.0), (2, 4.5), (3, 3.0)):
            set_stars(conn, case_id, stars)
        layout_id = layouts.suggest(conn, layouts.week_start_of(None))
        assert titles_by_case(conn, layout_id) == {2: "A", 3: "B", 1: "C"}


def test_unrated_cases_use_the_default_stars_setting():
    with fresh_db() as conn:
        for title, pop in (("A", 100), ("B", 50)):
            add_movie(conn, title, pop, day(10))
        set_stars(conn, 1, 2.0)                     # case 1 rated 2 stars; cases 2 and 3 unrated
        config.save(default_stars=4.0, max_cases_per_title=1)   # unrated cases now outrank case 1
        layout_id = layouts.suggest(conn, layouts.week_start_of(None))
        assert titles_by_case(conn, layout_id) == {2: "A", 3: "B"}


def test_ratings_do_not_depend_on_any_user_and_survive_their_deletion():
    with fresh_db() as conn:
        conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES ('gone', 'Gone', 'crew', 'x')")
        set_stars(conn, 1, 5.0)
        conn.execute("DELETE FROM users")
        assert cases.rating_summary(conn) == {1: (5.0, 1)}


def test_saving_the_cases_keeps_or_changes_ratings_only_when_told_to():
    with fresh_db() as conn:
        cases.save_area(conn, "inside", "Inside", 3, ["a", "b", "c"], ["5", "", "9"])
        assert [c["stars"] for c in cases.list_cases(conn, "inside")] == [5.0, None, None]    # 9 is out of range
        cases.save_area(conn, "inside", "Inside", 3, ["x", "y", "z"])                          # no ratings sent: unchanged
        assert [c["stars"] for c in cases.list_cases(conn, "inside")] == [5.0, None, None]
        cases.save_area(conn, "inside", "Inside", 4, [], ["3.4", "", "", "1"])
        assert [c["stars"] for c in cases.list_cases(conn, "inside")] == [3.5, None, None, 1.0]


def test_suggest_replaces_a_draft_but_never_a_locked_week():
    with fresh_db() as conn:
        add_movie(conn, "A", 100, day(10))
        start = layouts.week_start_of(None)
        first = layouts.suggest(conn, start)
        assert layouts.suggest(conn, start) == first                      # same week, same layout row
        assert conn.execute("SELECT COUNT(*) FROM layouts").fetchone()[0] == 1
        conn.execute("UPDATE layouts SET locked = 1 WHERE id = ?", (first,))
        for action in (lambda: layouts.suggest(conn, start), lambda: layouts.save_slots(conn, first, [(1, "")])):
            try:
                action()
                raise AssertionError("a locked week was changed")
            except layouts.LockedError:
                pass


def test_manual_edits_and_shortage_warning():
    with fresh_db() as conn:
        _, variant_id = add_movie(conn, "Rare", 10, day(-5), copies=1)
        layout_id = layouts.suggest(conn, layouts.week_start_of(None))
        layouts.save_slots(conn, layout_id, [(case_id, "") for case_id in range(1, 6)])   # start from empty
        assert layouts.shortages(conn, layout_id) == []
        layouts.save_slots(conn, layout_id, [(1, str(variant_id)), (2, str(variant_id))])
        found = layouts.shortages(conn, layout_id)
        assert [(s["title"], s["needed"], s["have"]) for s in found] == [("Rare", 2, 1)]
        layouts.save_slots(conn, layout_id, [(2, "")])                    # one copy for one case: fine
        assert layouts.shortages(conn, layout_id) == []
        layouts.save_slots(conn, layout_id, [(3, "999"), (404, str(variant_id)), (4, "abc")])   # junk is ignored
        assert titles_by_case(conn, layout_id) == {1: "Rare"}


def test_view_warns_about_movies_that_should_be_pulled():
    with fresh_db() as conn:
        _, variant_id = add_movie(conn, "Old", 10, day(-40), pull=day(-1))
        layout_id = layouts.suggest(conn, layouts.week_start_of(None))
        layouts.save_slots(conn, layout_id, [(1, str(variant_id))])
        layout = conn.execute("SELECT * FROM layouts WHERE id = ?", (layout_id,)).fetchone()
        view = layouts.build_view(conn, layout, date.today())
        inside = next(a for a in view["areas"] if a["key"] == "inside")
        assert "Pull now" in inside["cases"][0]["warning"] and inside["cases"][1]["warning"] == ""
        assert view["options"][0]["title"] == "Old"


def add_standee(conn, movie_id, copies=5):
    return conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (?, 'Standee', 'bus_shelter', ?)",
                        (movie_id, copies)).lastrowid


def test_only_one_sheets_are_suggested_or_selectable_for_a_layout():
    with fresh_db() as conn:
        movie_id, one_sheet = add_movie(conn, "Both", 100, day(-5))
        standee = add_standee(conn, movie_id)
        only_standee = conn.execute("INSERT INTO movies (title, popularity, release_date) VALUES ('Standee Only', 90, ?)", (day(-5),)).lastrowid
        add_standee(conn, only_standee)
        plain_id, plain_sheet = add_movie(conn, "Plain", 10, day(-5))
        start = layouts.week_start_of(None)
        layout_id = layouts.suggest(conn, start)
        used = {r["variant_id"] for r in conn.execute("SELECT variant_id FROM layout_slots WHERE layout_id = ?", (layout_id,))}
        assert used == {plain_sheet}              # titles with a standee in stock are left out, and no standee is ever placed
        layouts.save_slots(conn, layout_id, [(1, ""), (2, ""), (3, ""), (4, ""), (5, "")])
        layouts.save_slots(conn, layout_id, [(1, str(standee)), (2, str(one_sheet))])
        assert titles_by_case(conn, layout_id) == {2: "Both"}         # the standee choice is refused
        options = layouts.build_view(conn, layouts.find(conn, start), date.today())["options"]
        assert [v["id"] for group in options for v in group["variants"]] == [one_sheet, plain_sheet]   # a title's one-sheet can still be picked by hand
        assert "Standee Only" not in [group["title"] for group in options]


def test_the_include_other_kinds_option_suggests_standee_titles_and_is_off_by_default():
    with fresh_db() as conn:
        both, one_sheet = add_movie(conn, "Both", 100, day(-5), copies=1)
        standee = add_standee(conn, both, copies=9)                       # more standee copies than one-sheets
        only = conn.execute("INSERT INTO movies (title, popularity, release_date) VALUES ('Standee Only', 90, ?)", (day(-5),)).lastrowid
        only_standee = add_standee(conn, only)
        plain_id, plain_sheet = add_movie(conn, "Plain", 10, day(-5), copies=1)
        start = layouts.week_start_of(None)

        def used(layout_id):
            return {r["variant_id"] for r in conn.execute("SELECT variant_id FROM layout_slots WHERE layout_id = ?", (layout_id,))}

        plain = layouts.suggest(conn, start)
        assert used(plain) == {plain_sheet} and layouts.find(conn, start)["other_kinds"] == 0      # "Both" has a standee in stock, so it is left out
        assert layouts.suggest(conn, start, other_kinds=True) == plain      # same week, same row, now with the option on
        assert layouts.find(conn, start)["other_kinds"] == 1
        assert used(plain) >= {one_sheet, standee, only_standee}            # the title's one-sheet is used first; its second case needs the standee
        view = layouts.build_view(conn, layouts.find(conn, start), date.today())
        assert {v["id"] for g in view["options"] for v in g["variants"]} == {one_sheet, standee, only_standee, plain_sheet}
        layouts.save_slots(conn, plain, [(1, str(standee))])                # allowed for a layout suggested with the option
        assert used(plain) >= {standee}
        layouts.suggest(conn, start)                                        # suggesting again without it goes back to one-sheets
        assert used(plain) == {plain_sheet}
        layouts.save_slots(conn, plain, [(1, str(standee))])
        assert standee not in used(plain)
