"""Poster cases: how many there are in each area, and their nicknames."""
from . import config

AREAS = ("inside", "outdoor")
DEFAULT_NAMES = {"inside": "Inside", "outdoor": "Outdoor"}
DEFAULT_COUNTS = {"inside": 19, "outdoor": 12}   # starting suggestions for the setup wizard
MAX_CASES = 60
MAX_TEXT = 40


def area_name(area: str) -> str:
    return config.get(f"area_name_{area}").strip() or DEFAULT_NAMES[area]


def list_cases(conn, area: str) -> list:
    rows = conn.execute("SELECT id, position, nickname, stars FROM cases WHERE area = ? ORDER BY position", (area,))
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
            "name": area_name(area),
            "cases": found,
            "count": DEFAULT_COUNTS[area] if use_defaults else len(found),
        })
    return areas


def save_area(conn, area: str, name: str, count: int, nicknames=(), stars=None) -> None:
    """Rename the area, add or remove cases to reach `count`, and set nicknames by position.

    Lowering the count removes the highest-numbered cases. Raising it adds blank ones.
    Nicknames and star ratings are matched to cases by order (first = case 1). Leave `stars` out to keep the
    current ratings. A rating stays exactly as set until an admin changes it."""
    name = name.strip()[:MAX_TEXT]
    config.save(**{f"area_name_{area}": name or DEFAULT_NAMES[area]})

    existing = conn.execute("SELECT COUNT(*) FROM cases WHERE area = ?", (area,)).fetchone()[0]
    if count < existing:
        conn.execute("DELETE FROM cases WHERE area = ? AND position > ?", (area, count))
    for position in range(existing + 1, count + 1):
        conn.execute("INSERT INTO cases (area, position) VALUES (?, ?)", (area, position))
    for position, nickname in enumerate(nicknames, start=1):
        if position <= count:
            conn.execute("UPDATE cases SET nickname = ? WHERE area = ? AND position = ?",
                         (nickname.strip()[:MAX_TEXT], area, position))
    if stars is not None:
        for position, value in enumerate(stars, start=1):
            if position <= count:
                conn.execute("UPDATE cases SET stars = ? WHERE area = ? AND position = ?", (clean_stars(value), area, position))


# ---------- case ratings (set by an admin in Settings) ----------

STAR_CHOICES = [1 + step / 2 for step in range(9)]        # 1, 1.5, 2 ... 5


def clean_stars(value):
    """A rating from 1 to 5 in half-star steps, or None (not rated) for blank or invalid input."""
    try:
        number = round(float(str(value).strip()) * 2) / 2
    except ValueError:
        return None
    return number if 1 <= number <= 5 else None


def rating_summary(conn) -> dict:
    """{case_id: (stars, 1)} for every case that has a rating."""
    rows = conn.execute("SELECT id, stars FROM cases WHERE stars IS NOT NULL")
    return {r["id"]: (r["stars"], 1) for r in rows}
