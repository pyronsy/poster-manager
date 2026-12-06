"""Movie search through The Movie Database (TMDB). Standard library only."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from .db import get_setting

API = "https://api.themoviedb.org/3"


class TMDBError(Exception):
    """Carries a message that is safe to show to the user."""

    def __init__(self, message: str, unreachable: bool = False):
        super().__init__(message)
        self.unreachable = unreachable   # True when TMDB couldn't be contacted at all


def get_key() -> str:
    """The key saved in the web interface wins; TMDB_API_KEY in .env is the fallback."""
    return (get_setting("tmdb_api_key") or os.environ.get("TMDB_API_KEY", "")).strip()


def key_source():
    if get_setting("tmdb_api_key"):
        return "saved"
    if os.environ.get("TMDB_API_KEY", "").strip():
        return "env"
    return None


def key_hint() -> str:
    """Last four characters only, so the full key is never shown again."""
    key = get_key()
    return "\u2022\u2022\u2022\u2022" + key[-4:] if len(key) > 8 else "\u2022\u2022\u2022\u2022"


def configured() -> bool:
    return bool(get_key())


def _get(path: str, params: dict, key: str) -> dict:
    params = dict(params)
    headers = {"Accept": "application/json"}
    if key.startswith("eyJ"):                 # the long "API Read Access Token" style
        headers["Authorization"] = f"Bearer {key}"
    else:                                     # the short "API Key" style
        params["api_key"] = key
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as err:
        if err.code == 401:
            raise TMDBError("TMDB didn't accept that key. Copy it again from your TMDB account "
                            "(Settings, then API) and make sure nothing is cut off.")
        raise TMDBError(f"TMDB returned an error ({err.code}). Try again in a minute.")
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise TMDBError("Couldn't reach TMDB. Check the internet connection and try again.", unreachable=True)


def check_key(key: str) -> None:
    """Ask TMDB if the key works. Raises TMDBError if not."""
    _get("/configuration", {}, key)


def search_movies(query: str) -> list:
    key = get_key()
    if not key:
        raise TMDBError("Movie search isn't set up yet. A manager can add the TMDB key in Settings. "
                        "You can still add a movie by typing it in below.")
    payload = _get("/search/movie", {"query": query, "include_adult": "false"}, key)
    return [
        {
            "tmdb_id": item["id"],
            "title": item.get("title", ""),
            "release_date": item.get("release_date") or "",
            "popularity": item.get("popularity") or 0,
            "poster_path": item.get("poster_path") or "",
        }
        for item in payload.get("results", [])[:12]
    ]
