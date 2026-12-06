"""Settings kept in a plain file: config.json in the settings folder (/config in Docker).

The Settings page reads and writes this file, and you can edit it by hand too: stop the app first,
keep the quotes and commas, then start the app again. Delete the file to go back to the defaults.
"""
import json
import os
import secrets
import sqlite3
import threading

from .db import config_dir, data_dir, db

DEFAULTS = {
    "tmdb_api_key": "",
    "area_name_inside": "Inside",
    "area_name_outdoor": "Outdoor",
    "upcoming_days": 14,             # "Upcoming" starts this many days before opening day
    "leaving_soon_days": 7,          # "Leaving soon" starts this many days before the pull date
    "anticipation_decay_days": 30,   # days from opening at which a title counts half as much as one opening today
    "max_cases_per_title": 2,        # most cases one movie may fill in the same area
    "default_stars": 3.0,            # traffic weight of an inside case nobody has rated
    "allow_signup": True,            # anyone who can reach the site may create their own crew account
    "vision_api_key": "",            # Google Cloud Vision key for searching by photo
    "vision_monthly_limit": 900,     # photos per month; Google's free allowance is 1,000
    "public_url": "",                # the address people use to reach this site; password-reset links are built from it
    "smtp_host": "",                 # the mail server, used only for password-reset emails
    "smtp_port": 587,
    "smtp_security": "starttls",     # starttls, ssl or none
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from": "",
    "allow_private_image_hosts": False,   # true lets image links point at devices on your own network (like a NAS)
}

# The numbers managers can change on the Settings page: (key, label, help, lowest, highest, step)
TUNING = [
    ("upcoming_days", "Show Upcoming this many days before opening",
     "Movies opening within this many days are labeled Upcoming.", 1, 120, 1),
    ("leaving_soon_days", "Show Leaving soon this many days before the pull date",
     "Movies this close to their pull date are labeled Leaving soon.", 1, 60, 1),
    ("anticipation_decay_days", "How fast anticipation fades with distance",
     "Days until opening at which a movie counts half as much as one opening today. "
     "Smaller means next week's openings win. Larger means upcoming titles count more evenly.", 1, 365, 1),
    ("max_cases_per_title", "Most cases one movie can fill in an area",
     "After every title has one case, the planner may give the best ones a second, up to this number.", 1, 10, 1),
    ("default_stars", "Stars for inside cases nobody has rated",
     "Used as the traffic weight until staff rate a case.", 1, 5, 0.5),
]

ABOUT = ("Poster Manager settings. You can edit this file by hand: stop the app first, keep the quotes "
         "and commas, then start it again. Delete the file to go back to the defaults.")
LEGACY_KEYS = ("tmdb_api_key", "area_name_inside", "area_name_outdoor")   # older versions kept these in the database


class ConfigError(Exception):
    """The settings file can't be used; the message says what to do."""


_lock = threading.Lock()
_cache = {}            # {path: {"stamp", "data", "problem"}}, one entry per settings file


def config_path():
    return config_dir() / "config.json"


def reset_cache() -> None:
    with _lock:
        _cache.clear()


def load_secret() -> str:
    """The key that signs login cookies: SECRET_KEY if set, otherwise one created once and kept next to config.json."""
    from_env = os.environ.get("SECRET_KEY", "")
    if from_env:
        return from_env
    path = config_dir() / "secret_key"
    try:
        if not path.exists():
            old = data_dir() / "secret_key"             # earlier versions kept it in the data folder
            key = old.read_text().strip() if old != path and old.exists() else secrets.token_hex(32)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(key)
        return path.read_text().strip()
    except OSError:
        return secrets.token_hex(32)       # can't save it: people sign in again after a restart, but the app still starts


def _stamp(path):
    try:
        info = path.stat()
        return (info.st_mtime_ns, info.st_size)
    except FileNotFoundError:
        return None


def _load() -> dict:
    """Read the file again only when it has changed."""
    path = config_path()
    stamp = _stamp(path)
    with _lock:
        entry = _cache.get(path)
        if entry is not None and entry["stamp"] == stamp:
            return entry
        data, problem = {}, None
        if stamp is not None:
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("it should hold one block of settings")
                data = parsed
            except (OSError, ValueError) as err:
                problem = (f"config.json couldn't be read ({err}). The app is using its default settings "
                           "until the file is fixed or deleted.")
        entry = _cache[path] = {"stamp": stamp, "data": data, "problem": problem}
        return entry


def _coerce(value, default):
    try:
        if isinstance(default, int):
            return int(value)
        if isinstance(default, float):
            return float(value)
        return default if value is None else str(value)
    except (TypeError, ValueError):
        return default


def get(key: str):
    """The current value of a setting. A missing or unusable value falls back to the default."""
    default = DEFAULTS[key]
    return _coerce(_load()["data"].get(key, default), default)


def problem():
    """A message if config.json can't be read, otherwise None."""
    return _load()["problem"]


def _write(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = {"_about": ABOUT}
    for key, default in DEFAULTS.items():
        ordered[key] = data.get(key, default)
    for key, value in data.items():           # keep anything extra someone added by hand
        ordered.setdefault(key, value)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps(ordered, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(temp, 0o600)              # the file can hold the TMDB key
        except OSError:
            pass
        os.replace(temp, path)                 # swap in whole, so a crash can't leave half a file
    except OSError as err:
        raise ConfigError(f"Couldn't save settings to {path}: {err.strerror or err}. "
                          "Check that the settings folder is writable.")
    with _lock:
        _cache[path] = {"stamp": _stamp(path), "data": ordered, "problem": None}


def save(**values) -> None:
    """Change one or more settings and write the file."""
    for key in values:
        if key not in DEFAULTS:
            raise KeyError(key)
    current = _load()
    if current["problem"]:
        raise ConfigError(current["problem"] + " Fix or delete the file, then try again.")
    data = dict(current["data"])
    data.update(values)
    _write(data)


def tuning_problem(values: dict):
    """A message if any tuning number is outside its allowed range, otherwise None."""
    for key, label, _help, lowest, highest, _step in TUNING:
        if key in values and not lowest <= values[key] <= highest:
            return f"{label} must be between {lowest} and {highest}."
    return None


def ensure_file() -> None:
    """Create config.json on first start, carrying over settings older versions kept in the database."""
    if config_path().exists():
        return
    old = data_dir() / "config.json"
    if old != config_path() and old.exists():           # an earlier version kept the file in the data folder
        try:
            carried = json.loads(old.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            carried = {}
        _write(carried if isinstance(carried, dict) else {})
        return
    carried = {}
    try:
        with db() as conn:
            for row in conn.execute("SELECT key, value FROM settings"):
                if row["key"] in LEGACY_KEYS and row["value"]:
                    carried[row["key"]] = row["value"]
    except sqlite3.Error:
        pass
    _write(carried)
