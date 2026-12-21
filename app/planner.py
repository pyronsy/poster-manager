"""Suggests which poster goes in which case. No database here, so the rules are easy to read and test.

How it decides
1. Outdoor cases show what is playing (showing or leaving soon), most popular first.
2. Inside cases show what is coming soon, most anticipated first. When there are more inside
   cases than coming-soon titles, the rest are filled with what is playing.
3. Anticipation = TMDB popularity, reduced the further away opening day is
   (see `anticipation`). A buzzy movie opening next week outranks an equally buzzy one in three months.
4. Inside cases are ranked by their staff star rating (the average, 1 to 5). The most anticipated
   title goes in the highest-rated case, the second in the second-highest, and so on.
   Pairing two sorted lists like this gives the best total of (case weight x title score).
5. Only released titles (showing or leaving soon) go in outdoor cases or in inside cases rated exactly 5.0 stars (`TOP_STARS`).
   Coming-soon titles only go in inside cases rated below that.
6. A title only takes a case if it has a copy left in a variant that is in the case rotation,
   and no title takes more than `max_cases_per_title` cases in one area.
"""
from . import config
from .status import parse_date, run_status

PLAYING = ("showing", "leaving_soon")
COMING = ("upcoming", "later")

TOP_STARS = 5              # inside cases with exactly this rating only show titles that have already opened
UNKNOWN_DAYS_OUT = 90      # how far away to assume a movie is when it has no opening date
# The other numbers (how fast anticipation fades, cases per title, stars for unrated cases)
# are settings, kept in config.json and editable on the Settings page.


def anticipation(popularity: float, release_date, today) -> float:
    """Buzz (TMDB popularity) divided by how far off opening day is. Higher means more anticipated."""
    release = parse_date(release_date)
    days_out = max(0, (release - today).days) if release else UNKNOWN_DAYS_OUT
    return popularity / (1 + days_out / config.get("anticipation_decay_days"))


def _rank_key(score_of):
    return lambda movie: (-score_of(movie), movie["release_date"] or "9999-12-31", movie["id"])


def _best_variant(movie, stock):
    """The in-rotation variant with the most copies left, or None if none has a copy. A one-sheet always wins over another
    kind of poster, so those are only used for a title that has no one-sheet left."""
    best = None
    for variant in movie["variants"]:
        left = stock.get(variant["id"], 0)
        if left <= 0:
            continue
        key = (variant.get("kind", "one_sheet") == "one_sheet", left)
        if best is None or key > (best.get("kind", "one_sheet") == "one_sheet", stock[best["id"]]):
            best = variant
    return best


def _fill(ordered_case_ids, tiers, stock, assignment, taken=None):
    """Give the best case to the best title, then the next, going around again for second cases."""
    free = [case_id for case_id in ordered_case_ids if case_id not in assignment]
    limit = config.get("max_cases_per_title")
    taken = {} if taken is None else taken
    for tier in tiers:
        progress = True
        while free and progress:
            progress = False
            for movie in tier:
                if not free:
                    break
                if taken.get(movie["id"], 0) >= limit:
                    continue
                variant = _best_variant(movie, stock)
                if variant is None:
                    continue
                assignment[free.pop(0)] = variant["id"]
                stock[variant["id"]] -= 1
                taken[movie["id"]] = taken.get(movie["id"], 0) + 1
                progress = True


def suggest(cases, movies, today) -> dict:
    """Return {case_id: variant_id} for the cases that can be filled.

    cases:  [{"id", "area" ("inside"/"outdoor"), "position", "weight" (average stars)}]
    movies: [{"id", "popularity", "release_date", "pull_date",
              "variants": [{"id", "copies", "in_rotation"}]}]
    """
    stock = {v["id"]: v["copies"] for m in movies for v in m["variants"] if v["in_rotation"]}

    playing, coming = [], []
    for movie in movies:
        status = run_status(movie["release_date"], movie["pull_date"], today)
        if status in PLAYING:
            playing.append(movie)
        elif status in COMING:
            coming.append(movie)       # movies to pull ("pull_now") are never suggested

    playing.sort(key=_rank_key(lambda m: m["popularity"]))
    coming.sort(key=_rank_key(lambda m: anticipation(m["popularity"], m["release_date"], today)))

    # `stock` only holds in-rotation variants, so out-of-rotation posters are never picked
    outdoor = sorted((c for c in cases if c["area"] == "outdoor"), key=lambda c: c["position"])
    inside = sorted((c for c in cases if c["area"] == "inside"), key=lambda c: (-c["weight"], c["position"]))
    top = [c["id"] for c in inside if c["weight"] == TOP_STARS]       # 5-star cases: released titles only
    rest = [c["id"] for c in inside if c["weight"] != TOP_STARS]

    assignment = {}
    _fill([c["id"] for c in outdoor], [playing], stock, assignment)
    inside_taken = {}                                                # one limit per title across all inside cases
    _fill(top, [playing], stock, assignment, inside_taken)
    _fill(rest, [coming, playing], stock, assignment, inside_taken)
    return assignment
