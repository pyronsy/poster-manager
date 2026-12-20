"""The archive: titles that have been pulled and have nothing left to do are moved out of the inventory.

A title is moved automatically when its pull date has come and either
  * it has no posters left in stock (a count of 0), or
  * it still has posters but nobody is waiting for one (no waiting request, and no given poster still to be confirmed).
Someone can also move a title by hand, and bring any title back. A title that was brought back is left alone by the
automatic move, so it stays in the inventory until someone archives it again."""
from .db import log
from .status import run_status

SYSTEM = {"id": None, "username": "system"}


def candidates(conn, today=None) -> list:
    """Titles in the inventory that the rules say should be archived: [{"id", "title", "total", "why"}]."""
    rows = conn.execute(
        """SELECT m.id, m.title, m.release_date, m.pull_date,
                  COALESCE((SELECT SUM(copies) FROM poster_variants WHERE movie_id = m.id), 0) AS total,
                  (SELECT COUNT(*) FROM poster_requests r WHERE r.movie_id = m.id
                    AND (r.status = 'waiting' OR (r.status = 'given' AND r.received_at IS NULL))) AS open_requests
           FROM movies m WHERE m.archived_at IS NULL AND m.keep_active = 0""").fetchall()
    found = []
    for row in rows:
        if run_status(row["release_date"], row["pull_date"], today) != "pull_now":
            continue
        if row["total"] == 0:
            why = "pulled, none in stock"
        elif row["open_requests"] == 0:
            why = "pulled, no requests"
        else:
            continue
        found.append({"id": row["id"], "title": row["title"], "total": row["total"], "why": why})
    return found


def sweep(conn, today=None) -> list:
    """Archive every title that qualifies. Returns what was moved."""
    moved = candidates(conn, today)
    for item in moved:
        conn.execute("UPDATE movies SET archived_at = datetime('now') WHERE id = ?", (item["id"],))
        log(conn, SYSTEM, "archive_movie", f"{item['title']}: {item['why']}")
    return moved


def archive(conn, user, movie) -> None:
    """Move one title to the archive by hand."""
    conn.execute("UPDATE movies SET archived_at = datetime('now'), keep_active = 0 WHERE id = ?", (movie["id"],))
    log(conn, user, "archive_movie", f"{movie['title']}: moved by hand")


def restore(conn, user, movie) -> None:
    """Bring a title back to the inventory and stop the automatic move for it."""
    conn.execute("UPDATE movies SET archived_at = NULL, keep_active = 1 WHERE id = ?", (movie["id"],))
    log(conn, user, "restore_movie", movie["title"])


def archived(conn) -> list:
    rows = conn.execute(
        """SELECT m.*, COALESCE(SUM(v.copies), 0) AS total FROM movies m
           LEFT JOIN poster_variants v ON v.movie_id = m.id
           WHERE m.archived_at IS NOT NULL GROUP BY m.id
           ORDER BY m.archived_at DESC, m.title COLLATE NOCASE""").fetchall()
    return [dict(r) for r in rows]
