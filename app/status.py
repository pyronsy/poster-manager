"""Where a movie is in its run. The two day counts are settings (see config.py)."""
from datetime import date

from . import config

# Most urgent first. This is the order movies appear on the inventory screen.
STATUS_ORDER = ["pull_now", "leaving_soon", "showing", "upcoming", "later"]
LABELS = {
    "pull_now": "Pull now",
    "leaving_soon": "Leaving soon",
    "showing": "Showing",
    "upcoming": "Upcoming",
    "later": "Later release",
}


def parse_date(value):
    """Turn '2026-12-25' into a date. Returns None for blank or invalid text."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def run_status(release_date, pull_date, today=None) -> str:
    today = today or date.today()
    release = parse_date(release_date)
    pull = parse_date(pull_date)

    if pull and today >= pull:
        return "pull_now"
    if release is None or today < release:
        if release and (release - today).days <= config.get("upcoming_days"):
            return "upcoming"
        return "later"
    if pull and (pull - today).days <= config.get("leaving_soon_days"):
        return "leaving_soon"
    return "showing"
