"""Where a movie is in its run. Change the two numbers below to change the labels."""
from datetime import date

UPCOMING_DAYS = 14      # "upcoming" starts this many days before opening day
LEAVING_SOON_DAYS = 7   # "leaving soon" starts this many days before the pull date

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
        if release and (release - today).days <= UPCOMING_DAYS:
            return "upcoming"
        return "later"
    if pull and (pull - today).days <= LEAVING_SOON_DAYS:
        return "leaving_soon"
    return "showing"
