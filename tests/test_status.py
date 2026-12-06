from datetime import date

import pytest

from app import config
from app.status import run_status

TODAY = date(2026, 12, 5)


@pytest.mark.parametrize("release, pull, expected", [
    ("2027-03-01", None, "later"),            # far in the future
    ("2026-12-19", None, "upcoming"),         # exactly 14 days out
    ("2026-12-20", None, "later"),            # 15 days out
    ("2026-11-20", None, "showing"),          # opened, no pull date set
    ("2026-11-20", "2026-12-12", "leaving_soon"),  # pull in 7 days
    ("2026-11-20", "2026-12-13", "showing"),       # pull in 8 days
    ("2026-11-20", "2026-12-05", "pull_now"),      # pull date is today
    ("2026-11-20", "2026-12-01", "pull_now"),      # pull date passed
    (None, None, "later"),                    # nothing known yet
    ("not-a-date", None, "later"),            # bad data doesn't crash
])
def test_run_status(release, pull, expected):
    if config.config_path().exists():
        config.config_path().unlink()
    assert run_status(release, pull, today=TODAY) == expected
