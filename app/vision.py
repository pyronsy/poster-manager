"""Find a movie from a photo of its poster: Google Cloud Vision "web detection" (reverse image search) names what the
picture is, then TMDB turns those names into real movies. Standard library only.

Cost control: Google gives a free allowance of 1,000 web-detection units a month. Every photo sent counts one unit here,
and sending stops at a limit an admin sets (900 by default) so the free allowance is never passed by accident.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.request
from collections import Counter

from . import config, tmdb
from .db import db

API = "https://vision.googleapis.com/v1/images:annotate"
MAX_PHOTO = 7 * 1024 * 1024        # raw bytes; Google's whole request may be 10 MB and base64 adds a third


class VisionError(Exception):
    """A message that is safe to show to the person."""


def get_key() -> str:
    return (config.get("vision_api_key") or os.environ.get("GOOGLE_VISION_API_KEY", "")).strip()


def key_source():
    if config.get("vision_api_key"):
        return "saved"
    return "env" if os.environ.get("GOOGLE_VISION_API_KEY", "").strip() else None


def key_hint() -> str:
    key = get_key()
    return "••••" + key[-4:] if len(key) > 8 else "••••"


def configured() -> bool:
    return bool(get_key())


def limit() -> int:
    try:
        return max(0, int(config.get("vision_monthly_limit")))
    except (TypeError, ValueError):
        return 900


def month() -> str:
    with db() as conn:
        return conn.execute("SELECT strftime('%Y-%m', 'now')").fetchone()[0]


def used() -> int:
    with db() as conn:
        row = conn.execute("SELECT count FROM vision_usage WHERE month = strftime('%Y-%m', 'now')").fetchone()
    return row["count"] if row else 0


def reserve() -> None:
    """Count one photo against this month, or refuse when the limit is reached. Done before sending, so a failure can't be used to dodge it."""
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO vision_usage (month, count) VALUES (strftime('%Y-%m', 'now'), 0)")
        changed = conn.execute("UPDATE vision_usage SET count = count + 1 WHERE month = strftime('%Y-%m', 'now') AND count < ?",
                               (limit(),)).rowcount
    if not changed:
        raise VisionError(f"This month's photo search limit ({limit()}) is used up. Search by title instead, "
                          "or an admin can raise the limit in Settings. The count starts again next month.")


def ask_google(data: bytes) -> dict:
    """Send one photo to Google's web detection and return its raw answer."""
    key = get_key()
    if not key:
        raise VisionError("Photo search isn't set up yet. An admin can add a Google Cloud Vision key in Settings.")
    body = json.dumps({"requests": [{"image": {"content": base64.b64encode(data).decode()},
                                     "features": [{"type": "WEB_DETECTION", "maxResults": 10}]}]}).encode()
    request = urllib.request.Request(API, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Goog-Api-Key": key})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as err:
        try:
            detail = json.load(err).get("error", {}).get("message", "")
        except (ValueError, OSError):
            detail = ""
        if err.code in (400, 403) and ("API key" in detail or "not valid" in detail):
            raise VisionError("Google didn't accept the Vision key. Check it in Settings.")
        if err.code == 403:
            raise VisionError("Google refused the request. In Google Cloud, make sure the Cloud Vision API is enabled "
                              "for the project and billing is turned on (the free allowance still applies).")
        if err.code == 429:
            raise VisionError("Google says too many photos were sent. Try again in a minute.")
        raise VisionError(f"Google returned an error ({err.code}). Try again in a minute.")
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise VisionError("Couldn't reach Google. Check the internet connection and try again.")
    answer = (payload.get("responses") or [{}])[0]
    if answer.get("error"):
        raise VisionError("Google couldn't read that photo. Try a clearer, straight-on picture of the whole poster.")
    return answer.get("webDetection") or {}


# ---------- turning Google's answer into movie titles ----------

NOISE_SEGMENTS = {"imdb", "rotten tomatoes", "wikipedia", "amazon", "amazoncom", "etsy", "ebay", "pinterest", "facebook",
                  "youtube", "google", "the movie database", "themoviedb", "tmdb", "letterboxd", "fandango", "imp awards",
                  "impawards", "reddit", "instagram", "walmart", "target", "redbubble", "alamy", "getty images", "shutterstock",
                  "movie poster", "poster", "posters", "trailer", "official trailer", "film", "movie", "wallpaper", "photo", "image"}
NOISE_WORDS = re.compile(r"\b(official|movie poster|film poster|poster|posters|one sheet|teaser|trailer|wallpaper|hd|4k|"
                         r"full movie|watch online|streaming|cast|reviews?)\b", re.I)


def normal(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def clean_titles(text: str) -> list:
    """The possible movie titles inside one phrase from Google, like 'Avengers: Endgame (2019) - IMDb'."""
    text = re.sub(r"<[^>]+>", "", text or "")
    found = []
    for part in re.split(r"\s+[-–—|·]\s+|\s*\|\s*", text):
        part = re.sub(r"\(\s*(19|20)\d\d\s*\)|\b(19|20)\d\d\b\s*$", "", part)        # a trailing or bracketed year
        part = NOISE_WORDS.sub(" ", part)
        part = re.sub(r"\s+", " ", part).strip(" -:,.'\"")
        n = normal(part)
        if 2 <= len(part) <= 60 and len(part.split()) <= 8 and n and n not in NOISE_SEGMENTS:
            found.append(part)
    return found


def candidate_titles(web: dict, limit_to: int = 5) -> list:
    """The most likely titles from Google's answer, best first. Its own best guess counts most, then entities, then page titles."""
    weight = Counter()
    shown = {}
    def add(text, points):
        for title in clean_titles(text):
            key = normal(title)
            weight[key] += points
            shown.setdefault(key, title)
    for label in web.get("bestGuessLabels") or []:
        add(label.get("label", ""), 6)
    for entity in sorted(web.get("webEntities") or [], key=lambda e: -(e.get("score") or 0))[:8]:
        add(entity.get("description", ""), 3 + min(2, (entity.get("score") or 0) / 5))
    for page in (web.get("pagesWithMatchingImages") or [])[:8]:
        add(page.get("pageTitle", ""), 1)
    return [shown[key] for key, _ in weight.most_common(limit_to)]


def match_movies(titles: list) -> list:
    """Look every guess up in TMDB and rank the movies: a title that equals a guess beats one that merely contains it."""
    scores, movies = Counter(), {}
    for rank, title in enumerate(titles):
        wanted = normal(title)
        for position, movie in enumerate(tmdb.search_movies(title)[:6]):
            found = normal(movie["title"])
            points = (10 if found == wanted else 4 if wanted in found or found in wanted else 0.5) * (1 - rank * 0.1) - position * 0.2
            scores[movie["tmdb_id"]] += max(points, 0.1)
            movies.setdefault(movie["tmdb_id"], movie)
    ranked = sorted(movies.values(), key=lambda m: (-scores[m["tmdb_id"]], -(m["popularity"] or 0)))
    return ranked[:6]


def matching_images(web: dict, limit_to: int = 3) -> list:
    """Links to pictures Google found that match the photo: exact copies first, then partial ones. Web links only."""
    links = []
    for group in ("fullMatchingImages", "partialMatchingImages"):
        for item in web.get(group) or []:
            url = (item.get("url") or "").strip()
            if re.fullmatch(r"https?://[^\s]{1,490}", url) and url not in links:
                links.append(url)
    return links[:limit_to]


def identify(data: bytes) -> dict:
    """Photo in, {'guesses': [...], 'movies': [...]} out. Counts one use of the monthly allowance."""
    reserve()
    web = ask_google(data)
    guesses = candidate_titles(web)
    movies = match_movies(guesses) if guesses else []
    return {"guesses": guesses, "movies": movies, "images": matching_images(web)}
