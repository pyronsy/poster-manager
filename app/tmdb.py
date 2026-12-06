"""Movie search through The Movie Database (TMDB). Standard library only."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.themoviedb.org/3"


class TMDBError(Exception):
    """Raised with a message that is safe to show to the user."""


def configured() -> bool:
    return bool(os.environ.get("TMDB_API_KEY", "").strip())


def search_movies(query: str) -> list:
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if not key:
        raise TMDBError("Movie search isn't set up yet: add TMDB_API_KEY to the .env file. "
                        "You can still add a movie by typing it in below.")
    params = {"query": query, "include_adult": "false"}
    headers = {"Accept": "application/json"}
    if key.startswith("eyJ"):                 # the long "Read Access Token" style key
        headers["Authorization"] = f"Bearer {key}"
    else:                                     # the short "API Key" style key
        params["api_key"] = key
    request = urllib.request.Request(f"{API}/search/movie?{urllib.parse.urlencode(params)}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as err:
        if err.code == 401:
            raise TMDBError("TMDB rejected the API key. Check TMDB_API_KEY in the .env file.")
        raise TMDBError(f"TMDB returned an error ({err.code}). Try again in a minute.")
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise TMDBError("Couldn't reach TMDB. Check the internet connection and try again.")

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
