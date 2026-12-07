"""Crew poster requests: who is in line for a poster of a movie, and who comes up short.

Every movie has one line per kind of poster (one-sheets, standees, bus shelters and banners are counted separately).
The line is ordered only by when each person asked (earliest first). Everyone is treated equally.
A request names one specific design (a poster variant), or "any design".

Who gets a copy: the line is walked from the front. Someone who asked for a specific design gets one if that
design still has a copy left; someone who asked for any design takes a copy of whichever design is least wanted by
the people still behind them in line (so they don't use up a design someone else asked for by name). Anyone who
finds nothing left is marked short. When a manager hands a poster over, that copy is taken out of stock.
"""
from collections import Counter
from datetime import date

from .status import parse_date

# The kinds of poster. "bus_shelter" is the original second kind and is still labelled Standee, so existing data keeps its meaning;
# "shelter" is the Bus shelter kind that was added later, and "banner" the Banner kind.
KINDS = ("one_sheet", "bus_shelter", "shelter", "banner")
LABELS = {"one_sheet": "One-sheet", "bus_shelter": "Standee", "shelter": "Bus shelter", "banner": "Banner"}


class RequestError(Exception):
    """Carries a message that is safe to show to the user."""


def rank(waiting: list, stocks: dict) -> list:
    """Order a line and work out who gets a poster.

    waiting: entries with id, created_at and variant_id (None means any design).
    stocks:  {variant_id: copies in stock} for the designs of this kind.
    Each result has position (1, 2, 3...), gets (True or False) and gets_variant_id (the design they would get)."""
    ordered = sorted(waiting, key=lambda r: (r["created_at"], r["id"]))
    remaining = dict(stocks)
    still_wanted = Counter(r.get("variant_id") for r in ordered if r.get("variant_id") in remaining)
    ranked = []
    for place, entry in enumerate(ordered, start=1):
        design = entry.get("variant_id")
        got = None
        if design in remaining:
            still_wanted[design] -= 1
            if remaining[design] > 0:
                got = design
        else:
            choices = [variant for variant, copies in remaining.items() if copies > 0]
            if choices:
                got = max(choices, key=lambda v: (remaining[v] - still_wanted[v], remaining[v], -v))
        if got is not None:
            remaining[got] -= 1
        ranked.append({**entry, "position": place, "gets": got is not None, "gets_variant_id": got})
    return ranked


def queues_for(conn, movie_id=None) -> dict:
    """{(movie_id, kind): {"stock", "stocks", "waiting": ranked entries, "given": entries}} for one movie, or for all."""
    where_r, where_v, args = ("AND r.movie_id = ?", "WHERE movie_id = ?", (movie_id,)) if movie_id else ("", "", ())
    stocks = {}
    for row in conn.execute(f"SELECT id, movie_id, kind, copies FROM poster_variants {where_v}", args):
        stocks.setdefault((row["movie_id"], row["kind"]), {})[row["id"]] = row["copies"]
    rows = conn.execute(
        f"""SELECT r.id, r.movie_id, r.user_id, r.kind, r.variant_id, r.given_variant_id, r.status,
                   r.created_at, r.resolved_at, r.received_at, u.display_name
            FROM poster_requests r JOIN users u ON u.id = r.user_id
            WHERE r.status IN ('waiting', 'given') {where_r}
            ORDER BY r.created_at, r.id""", args).fetchall()

    waiting, given = {}, {}
    for row in rows:
        (waiting if row["status"] == "waiting" else given).setdefault((row["movie_id"], row["kind"]), []).append(dict(row))
    queues = {}
    for key in set(stocks) | set(waiting) | set(given):
        per_design = stocks.get(key, {})
        queues[key] = {"stock": sum(per_design.values()), "stocks": per_design,
                       "waiting": rank(waiting.get(key, []), per_design), "given": given.get(key, [])}
    return queues


def empty_queue(stock: int = 0) -> dict:
    return {"stock": stock, "stocks": {}, "waiting": [], "given": []}


def check_design(conn, movie_id: int, kind: str, variant_id):
    """Make sure the chosen design belongs to this movie and kind. Returns the id, or None for any design."""
    if variant_id is None:
        return None
    row = conn.execute("SELECT movie_id, kind FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
    if row is None or row["movie_id"] != movie_id or row["kind"] != kind:
        raise RequestError(f"That design isn't one of this movie's {LABELS[kind].lower()} posters.")
    return variant_id


def add_request(conn, movie_id: int, user_id: int, kind: str, variant_id=None, created_at=None) -> int:
    if kind not in KINDS:
        raise RequestError("Choose the kind of poster.")
    variant_id = check_design(conn, movie_id, kind, variant_id)
    existing = conn.execute(
        "SELECT status FROM poster_requests WHERE movie_id = ? AND user_id = ? AND kind = ? AND status IN ('waiting', 'given')",
        (movie_id, user_id, kind)).fetchone()
    if existing:
        raise RequestError("Already asked for this poster. It's waiting in line." if existing["status"] == "waiting"
                           else "Already got this poster.")
    # created_at is only given when an admin enters a request that was made before the app was used: it sets the place in line
    return conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind, variant_id, created_at) VALUES (?, ?, ?, ?, COALESCE(?, datetime('now')))",
                        (movie_id, user_id, kind, variant_id, created_at)).lastrowid


def get_request(conn, request_id: int):
    row = conn.execute(
        """SELECT r.*, u.display_name, m.title FROM poster_requests r
           JOIN users u ON u.id = r.user_id JOIN movies m ON m.id = r.movie_id WHERE r.id = ?""", (request_id,)).fetchone()
    if row is None:
        raise RequestError("That request no longer exists.")
    return row


def set_design(conn, request_id: int, variant_id):
    """Change which design a waiting request is for (or None for any design). The place in line is kept."""
    row = get_request(conn, request_id)
    if row["status"] != "waiting":
        raise RequestError("That request isn't waiting any more.")
    variant_id = check_design(conn, row["movie_id"], row["kind"], variant_id)
    conn.execute("UPDATE poster_requests SET variant_id = ? WHERE id = ?", (variant_id, request_id))
    return row


def cancel(conn, request_id: int):
    row = get_request(conn, request_id)
    if row["status"] != "waiting":
        raise RequestError("That request isn't waiting any more.")
    conn.execute("UPDATE poster_requests SET status = 'cancelled', resolved_at = datetime('now') WHERE id = ?", (request_id,))
    return row


def give_block(pull_date, today=None):
    """Why posters can't be handed out yet, or None. Posters are only given on or after the movie's pull date."""
    pull = parse_date(pull_date)
    if pull is None:
        return "No pull date is set for this movie, so its posters can't be given out yet. Set the pull date on the movie page."
    if (today or date.today()) < pull:
        return f"Posters can only be given out on or after the pull date ({pull.isoformat()})."
    return None


def give(conn, request_id: int, variant_id: int):
    """Hand a poster over: takes one copy of the chosen variant out of stock. Returns (request, variant)."""
    row = get_request(conn, request_id)
    if row["status"] != "waiting":
        raise RequestError("That request isn't waiting any more.")
    blocked = give_block(conn.execute("SELECT pull_date FROM movies WHERE id = ?", (row["movie_id"],)).fetchone()["pull_date"])
    if blocked:
        raise RequestError(blocked)
    variant = conn.execute("SELECT * FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
    if variant is None or variant["movie_id"] != row["movie_id"] or variant["kind"] != row["kind"]:
        raise RequestError(f"Pick one of this movie's {LABELS[row['kind']].lower()} posters.")
    if variant["copies"] < 1:
        raise RequestError(f"There are no copies of {variant['name']} left.")
    conn.execute("UPDATE poster_variants SET copies = copies - 1 WHERE id = ?", (variant_id,))
    conn.execute("UPDATE poster_requests SET status = 'given', given_variant_id = ?, resolved_at = datetime('now') WHERE id = ?",
                 (variant_id, request_id))
    return row, variant


def receive(conn, request_id: int, user_id: int):
    """The person confirms they got the poster they were given. That moves the request to the archive."""
    row = get_request(conn, request_id)
    if row["user_id"] != user_id:
        raise RequestError("That request belongs to someone else.")
    if row["status"] != "given":
        raise RequestError("That poster hasn't been marked as given yet.")
    if row["received_at"]:
        raise RequestError("You already confirmed this one.")
    conn.execute("UPDATE poster_requests SET received_at = datetime('now') WHERE id = ?", (request_id,))
    return row


def notifications_for(conn, user_id: int) -> dict:
    """What a person should hear about: {"ready": posters they can pick up now, "confirm": posters given to them to confirm}.
    A poster is ready when the person is far enough up the line to get a copy and the movie's pull date has come."""
    movies = {r["id"]: dict(r) for r in conn.execute("SELECT id, title, pull_date FROM movies")}
    designs = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM poster_variants")}
    ready, confirm = [], []
    for (movie_id, kind), queue in queues_for(conn).items():
        movie = movies.get(movie_id)
        if movie is None:
            continue
        for entry in queue["waiting"]:
            if entry["user_id"] == user_id and entry["gets"] and give_block(movie["pull_date"]) is None:
                ready.append({"id": entry["id"], "movie_id": movie_id, "title": movie["title"], "kind_label": LABELS[kind],
                              "design": designs.get(entry["gets_variant_id"]), "when": movie["pull_date"]})
        for entry in queue["given"]:
            if entry["user_id"] == user_id and not entry["received_at"]:
                confirm.append({"id": entry["id"], "movie_id": movie_id, "title": movie["title"], "kind_label": LABELS[kind],
                                "design": designs.get(entry["given_variant_id"]), "when": (entry["resolved_at"] or "")[:10]})
    ready.sort(key=lambda n: n["title"].lower())
    confirm.sort(key=lambda n: n["when"], reverse=True)
    return {"ready": ready, "confirm": confirm}


def undo_give(conn, request_id: int) -> bool:
    """Put a handed-over request back in line and return the copy to stock. False if that poster was deleted since."""
    row = get_request(conn, request_id)
    if row["status"] != "given":
        raise RequestError("That request wasn't marked as given.")
    if row["received_at"]:
        raise RequestError("The person already confirmed they received it, so it can't be undone.")
    restored = False
    if row["given_variant_id"] is not None:
        restored = conn.execute("UPDATE poster_variants SET copies = copies + 1 WHERE id = ?",
                                (row["given_variant_id"],)).rowcount == 1
    conn.execute("UPDATE poster_requests SET status = 'waiting', given_variant_id = NULL, resolved_at = NULL WHERE id = ?",
                 (request_id,))
    return restored


def add_title_request(conn, user_id: int, title: str, kind: str, tmdb_id=None, release_date=None, poster_path=None,
                      created_at=None) -> int:
    """Ask for a poster of a title that isn't in the inventory. Creates no movie record.
    With a tmdb_id the request is matched to that TMDB title, so it can be connected automatically when the title is added."""
    title = " ".join(title.split())
    if kind not in KINDS:
        raise RequestError("Choose the kind of poster.")
    if not title:
        raise RequestError("Enter the title you're looking for.")
    if len(title) > 200:
        raise RequestError("That title is too long.")
    if conn.execute("SELECT 1 FROM movies WHERE (tmdb_id = ? AND ? IS NOT NULL) OR title = ? COLLATE NOCASE",
                    (tmdb_id, tmdb_id, title)).fetchone():
        raise RequestError(f"{title} is already in the inventory. Choose it from the movie list instead.")
    if conn.execute("""SELECT 1 FROM title_requests WHERE user_id = ? AND kind = ? AND status = 'waiting'
                       AND ((tmdb_id = ? AND ? IS NOT NULL) OR title = ? COLLATE NOCASE)""",
                    (user_id, kind, tmdb_id, tmdb_id, title)).fetchone():
        raise RequestError("Already asked for that title. It's waiting for a manager.")
    return conn.execute("INSERT INTO title_requests (user_id, title, tmdb_id, release_date, poster_path, kind, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, datetime('now')))",
                        (user_id, title, tmdb_id, release_date or None, poster_path or None, kind, created_at)).lastrowid


def adopt_title_requests(conn, movie_id: int, title: str, tmdb_id=None) -> int:
    """A title was added to the inventory: turn the waiting requests for it into normal requests for any design.
    Requests match by TMDB id, or by title when they were typed by hand. People keep their original time in line.
    Returns how many were connected."""
    rows = conn.execute(
        """SELECT t.* FROM title_requests t JOIN users u ON u.id = t.user_id
           WHERE t.status = 'waiting' AND u.active = 1
             AND ((t.tmdb_id IS NOT NULL AND t.tmdb_id = ?) OR (t.tmdb_id IS NULL AND t.title = ? COLLATE NOCASE)
                  OR (? IS NULL AND t.title = ? COLLATE NOCASE))
           ORDER BY t.created_at, t.id""", (tmdb_id, title, tmdb_id, title)).fetchall()
    connected = 0
    for row in rows:
        taken = conn.execute("SELECT 1 FROM poster_requests WHERE movie_id = ? AND user_id = ? AND kind = ? AND status IN ('waiting', 'given')",
                             (movie_id, row["user_id"], row["kind"])).fetchone()
        if not taken:
            conn.execute("INSERT INTO poster_requests (movie_id, user_id, kind, variant_id, created_at) VALUES (?, ?, ?, NULL, ?)",
                         (movie_id, row["user_id"], row["kind"], row["created_at"]))
            connected += 1
        conn.execute("DELETE FROM title_requests WHERE id = ?", (row["id"],))
    return connected


def get_title_request(conn, request_id: int):
    row = conn.execute("SELECT t.*, u.display_name FROM title_requests t JOIN users u ON u.id = t.user_id WHERE t.id = ?",
                       (request_id,)).fetchone()
    if row is None:
        raise RequestError("That request no longer exists.")
    return row


def cancel_title_request(conn, request_id: int):
    row = get_title_request(conn, request_id)
    if row["status"] != "waiting":
        raise RequestError("That request isn't waiting any more.")
    conn.execute("UPDATE title_requests SET status = 'cancelled', resolved_at = datetime('now') WHERE id = ?", (request_id,))
    return row


def waiting_titles(conn, user_id=None) -> list:
    where, args = ("AND t.user_id = ?", (user_id,)) if user_id else ("", ())
    rows = conn.execute(
        f"""SELECT t.id, t.user_id, t.title, t.tmdb_id, t.release_date, t.poster_path, t.kind, t.created_at, u.display_name
            FROM title_requests t JOIN users u ON u.id = t.user_id
            WHERE t.status = 'waiting' {where} ORDER BY t.created_at, t.id""", args).fetchall()
    return [{**dict(r), "kind_label": LABELS[r["kind"]]} for r in rows]


def cancel_waiting_for_user(conn, user_id: int) -> int:
    """Used when someone is deactivated: they shouldn't hold a place in any line."""
    titles = conn.execute("UPDATE title_requests SET status = 'cancelled', resolved_at = datetime('now') "
                          "WHERE user_id = ? AND status = 'waiting'", (user_id,)).rowcount
    return titles + conn.execute("UPDATE poster_requests SET status = 'cancelled', resolved_at = datetime('now') "
                                 "WHERE user_id = ? AND status = 'waiting'", (user_id,)).rowcount


def listing(conn, statuses=("waiting",), user_active=None, order="r.created_at, r.id", user_id=None) -> list:
    """Flat list of requests (with person, movie and design names) for the manager and history pages."""
    marks = ",".join("?" for _ in statuses)
    where = f"r.status IN ({marks})"
    args = list(statuses)
    if user_active is not None:
        where += " AND u.active = ?"
        args.append(1 if user_active else 0)
    if user_id is not None:
        where += " AND r.user_id = ?"
        args.append(user_id)
    rows = conn.execute(
        f"""SELECT r.id, r.movie_id, r.user_id, r.kind, r.status, r.created_at, r.resolved_at, r.received_at,
                   u.display_name, u.active, m.title,
                   asked.name AS design_name, given.name AS given_name
            FROM poster_requests r
            JOIN users u ON u.id = r.user_id
            JOIN movies m ON m.id = r.movie_id
            LEFT JOIN poster_variants asked ON asked.id = r.variant_id
            LEFT JOIN poster_variants given ON given.id = r.given_variant_id
            WHERE {where} ORDER BY {order}""", args).fetchall()
    return [{**dict(r), "kind_label": LABELS[r["kind"]]} for r in rows]
