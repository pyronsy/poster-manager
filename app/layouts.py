"""Weekly layouts: build, save and read the plan for each week. The suggesting itself is in planner.py."""
from datetime import date, timedelta

from . import cases, config, planner
from .db import log
from .status import parse_date, run_status


class LockedError(Exception):
    """The week's layout is locked and can't be changed."""


WEEK_STARTS_ON = 4            # Friday (Monday is 0), the day new movies open


def week_start_of(value=None) -> date:
    """The Friday that starts the layout week containing `value` (a 'YYYY-MM-DD' text). Defaults to this week.
    A week runs Friday to Thursday so it lines up with release dates."""
    day = parse_date(value) if isinstance(value, str) else None
    day = day or date.today()
    return day - timedelta(days=(day.weekday() - WEEK_STARTS_ON) % 7)


def week_label(start: date) -> str:
    return f"Week of Fri {start:%b} {start.day}, {start.year}"


LAYOUT_KIND = "one_sheet"        # layouts hold one-sheets only, unless a layout was suggested with "include other kinds" switched on


def find(conn, start: date):
    return conn.execute("SELECT * FROM layouts WHERE week_start = ?", (start.isoformat(),)).fetchone()


def _planner_movies(conn, other_kinds: bool = False) -> list:
    movies = {r["id"]: {**dict(r), "variants": []} for r in conn.execute(
        "SELECT id, release_date, pull_date, popularity FROM movies WHERE archived_at IS NULL")}
    for v in conn.execute("SELECT id, movie_id, copies, in_rotation, kind FROM poster_variants WHERE kind = ? OR ?",
                          (LAYOUT_KIND, 1 if other_kinds else 0)):
        if v["movie_id"] not in movies:          # an archived title
            continue
        movies[v["movie_id"]]["variants"].append(dict(v))
    if not other_kinds:
        # A title that also has a standee, bus shelter or banner in stock is left out of the automatic suggestion.
        extras = {r["movie_id"] for r in conn.execute(
            "SELECT DISTINCT movie_id FROM poster_variants WHERE kind != ? AND copies > 0", (LAYOUT_KIND,))}
        return [m for m in movies.values() if m["id"] not in extras]
    return list(movies.values())


def suggest(conn, start: date, other_kinds: bool = False) -> int:
    """Create (or replace) the week's layout with a fresh suggestion. Returns the layout id.

    Only one-sheets are suggested, and a title that also has a standee, bus shelter or banner in stock is left out. With
    `other_kinds` on, those titles are suggested too, as are titles that only have such posters (a one-sheet is still preferred). The choice is kept on the layout,
    so the pick lists and manual edits for that week follow it."""
    layout = find(conn, start)
    if layout and layout["locked"]:
        raise LockedError()
    if layout:
        layout_id = layout["id"]
        conn.execute("DELETE FROM layout_slots WHERE layout_id = ?", (layout_id,))
        conn.execute("UPDATE layouts SET other_kinds = ? WHERE id = ?", (1 if other_kinds else 0, layout_id))
    else:
        layout_id = conn.execute("INSERT INTO layouts (week_start, other_kinds) VALUES (?, ?)",
                                 (start.isoformat(), 1 if other_kinds else 0)).lastrowid

    ratings = cases.rating_summary(conn)
    case_rows = []
    for area in cases.AREAS:
        for case in cases.list_cases(conn, area):
            average = ratings.get(case["id"], (None, 0))[0]
            case_rows.append({"id": case["id"], "area": area, "position": case["position"],
                              "weight": average if average is not None else config.get("default_stars")})

    # Judge each title as of the week being planned (or today, if that week has already started).
    reference = max(date.today(), start)
    assignment = planner.suggest(case_rows, _planner_movies(conn, other_kinds), reference)
    for case_id, variant_id in assignment.items():
        conn.execute("INSERT INTO layout_slots (layout_id, case_id, variant_id) VALUES (?, ?, ?)",
                     (layout_id, case_id, variant_id))
    return layout_id


def save_slots(conn, layout_id: int, pairs) -> None:
    """Apply manual edits. `pairs` is [(case_id, variant_id text)]; blank text empties the case."""
    layout = conn.execute("SELECT locked, other_kinds FROM layouts WHERE id = ?", (layout_id,)).fetchone()
    if layout["locked"]:
        raise LockedError()
    valid_cases = {r["id"] for r in conn.execute("SELECT id FROM cases")}
    valid_variants = {r["id"] for r in conn.execute("SELECT id FROM poster_variants WHERE kind = ? OR ?",
                                                    (LAYOUT_KIND, layout["other_kinds"]))}
    for case_id, variant_text in pairs:
        if case_id not in valid_cases:
            continue
        variant_text = variant_text.strip()
        if variant_text.isdigit() and int(variant_text) in valid_variants:
            conn.execute(
                "INSERT INTO layout_slots (layout_id, case_id, variant_id) VALUES (?, ?, ?) "
                "ON CONFLICT(layout_id, case_id) DO UPDATE SET variant_id = excluded.variant_id",
                (layout_id, case_id, int(variant_text)))
        else:
            conn.execute("DELETE FROM layout_slots WHERE layout_id = ? AND case_id = ?", (layout_id, case_id))


def shortages(conn, layout_id: int) -> list:
    """Variants the plan uses more often than there are copies in stock right now."""
    rows = conn.execute(
        """SELECT m.title, v.name AS variant, v.copies AS have, COUNT(*) AS needed
           FROM layout_slots s
           JOIN poster_variants v ON v.id = s.variant_id
           JOIN movies m ON m.id = v.movie_id
           WHERE s.layout_id = ?
           GROUP BY v.id HAVING COUNT(*) > v.copies
           ORDER BY m.title""", (layout_id,))
    return [dict(r) for r in rows]


def auto_pull_dates(conn, today=None) -> list:
    """Set the pull date of a movie that has opened and has dropped off the layouts.

    A movie with no pull date, whose opening date has come, and that was on a locked layout, gets as its pull date the first
    locked week after that where it isn't on the layout any more (that week's Friday), as long as this is on or after
    its opening date. Dates a person has set are never changed. Returns [(movie_id, title, pull_date)] for what changed."""
    today = (today or date.today()).isoformat()
    changed = []
    for movie in conn.execute(
            "SELECT id, title, release_date FROM movies WHERE pull_date IS NULL AND release_date IS NOT NULL AND release_date <= ?",
            (today,)).fetchall():
        last = conn.execute(
            """SELECT MAX(l.week_start) FROM layouts l JOIN layout_slots s ON s.layout_id = l.id
               JOIN poster_variants v ON v.id = s.variant_id
               WHERE v.movie_id = ? AND l.locked = 1 AND l.week_start <= ?""", (movie["id"], today)).fetchone()[0]
        if last is None:
            continue
        gone = conn.execute("SELECT MIN(week_start) FROM layouts WHERE locked = 1 AND week_start > ? AND week_start <= ?",
                            (last, today)).fetchone()[0]
        if gone is None or gone < movie["release_date"]:
            continue
        conn.execute("UPDATE movies SET pull_date = ? WHERE id = ? AND pull_date IS NULL", (gone, movie["id"]))
        log(conn, {"id": None, "username": "system"}, "auto_pull_date",
            f"{movie['title']}: pull date set to {gone}, the first locked week it was no longer on the layout")
        changed.append((movie["id"], movie["title"], gone))
    return changed


def build_view(conn, layout, reference: date) -> dict:
    """Everything the layout page shows: each area's cases with their poster, the choices, and warnings."""
    ratings = cases.rating_summary(conn)
    slots = {r["case_id"]: r["variant_id"] for r in conn.execute(
        "SELECT case_id, variant_id FROM layout_slots WHERE layout_id = ?", (layout["id"],))}

    variants = {}
    for r in conn.execute(
            """SELECT v.id, v.name, v.kind, v.copies, v.in_rotation, v.image_url, v.image_file,
                      m.id AS movie_id, m.poster_path, m.title, m.release_date, m.pull_date
               FROM poster_variants v JOIN movies m ON m.id = v.movie_id
               ORDER BY m.title COLLATE NOCASE, v.kind, v.name"""):
        variant = dict(r)
        variant["status"] = run_status(variant["release_date"], variant["pull_date"], reference)
        variants[variant["id"]] = variant

    options = []                      # the pickable posters grouped by movie (one-sheets, unless this layout allows other kinds)
    for variant in variants.values():
        if variant["kind"] != LAYOUT_KIND and not layout["other_kinds"]:
            continue
        if not options or options[-1]["movie_id"] != variant["movie_id"]:
            options.append({"movie_id": variant["movie_id"], "title": variant["title"], "variants": []})
        options[-1]["variants"].append(variant)

    areas = []
    for area in cases.AREAS:
        rows = []
        for case in cases.list_cases(conn, area):
            variant_id = slots.get(case["id"])
            variant = variants.get(variant_id) if variant_id else None
            average, count = ratings.get(case["id"], (None, 0))
            rows.append({**case, "variant_id": variant_id, "variant": variant, "avg": average, "ratings": count,
                         "warning": "Pull now: this movie should come out of the cases."
                                    if variant and variant["status"] == "pull_now" else ""})
        areas.append({"key": area, "name": cases.area_name(area), "cases": rows})

    return {"areas": areas, "options": options, "shortages": shortages(conn, layout["id"])}
