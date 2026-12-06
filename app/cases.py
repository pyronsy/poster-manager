"""Poster cases: how many there are in each area, and their nicknames."""
from .db import delete_setting, save_setting

AREAS = ("inside", "outdoor")
DEFAULT_NAMES = {"inside": "Inside", "outdoor": "Outdoor"}
DEFAULT_COUNTS = {"inside": 19, "outdoor": 12}   # starting suggestions for the setup wizard
MAX_CASES = 60
MAX_TEXT = 40


def area_name(conn, area: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (f"area_name_{area}",)).fetchone()
    return row["value"] if row and row["value"] else DEFAULT_NAMES[area]


def list_cases(conn, area: str) -> list:
    rows = conn.execute("SELECT id, position, nickname FROM cases WHERE area = ? ORDER BY position", (area,))
    return [dict(r) for r in rows]


def is_configured(conn) -> bool:
    return conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0] > 0


def overview(conn, prefill_defaults: bool = False) -> list:
    """Everything the Settings and wizard pages need: each area's name, count and cases."""
    use_defaults = prefill_defaults and not is_configured(conn)
    areas = []
    for area in AREAS:
        found = list_cases(conn, area)
        areas.append({
            "key": area,
            "name": area_name(conn, area),
            "cases": found,
            "count": DEFAULT_COUNTS[area] if use_defaults else len(found),
        })
    return areas


def save_area(conn, area: str, name: str, count: int, nicknames=()) -> None:
    """Rename the area, add or remove cases to reach `count`, and set nicknames by position.

    Lowering the count removes the highest-numbered cases. Raising it adds blank ones.
    Nicknames are matched to cases by order (first nickname = case 1)."""
    name = name.strip()[:MAX_TEXT]
    if name:
        save_setting(conn, f"area_name_{area}", name)
    else:
        delete_setting(conn, f"area_name_{area}")

    existing = conn.execute("SELECT COUNT(*) FROM cases WHERE area = ?", (area,)).fetchone()[0]
    if count < existing:
        conn.execute("DELETE FROM cases WHERE area = ? AND position > ?", (area, count))
    for position in range(existing + 1, count + 1):
        conn.execute("INSERT INTO cases (area, position) VALUES (?, ?)", (area, position))
    for position, nickname in enumerate(nicknames, start=1):
        if position <= count:
            conn.execute("UPDATE cases SET nickname = ? WHERE area = ? AND position = ?",
                         (nickname.strip()[:MAX_TEXT], area, position))
