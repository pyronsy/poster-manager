import pytest

from app import config, tmdb, vision
from app.db import db, init_db, db_path

WEB = {
    "bestGuessLabels": [{"label": "avengers endgame poster"}],
    "webEntities": [{"description": "Avengers: Endgame", "score": 9.1}, {"description": "Marvel Cinematic Universe", "score": 4.0},
                    {"description": "Poster", "score": 3.0}],
    "pagesWithMatchingImages": [{"pageTitle": "<b>Avengers: Endgame</b> (2019) - IMDb"},
                                {"pageTitle": "Avengers Endgame Movie Poster | Etsy"}],
}


def fresh():
    db_path().unlink(missing_ok=True)
    init_db()
    config.save(vision_api_key="", vision_monthly_limit=900)


def test_titles_are_pulled_out_of_googles_phrases():
    assert vision.clean_titles("<b>Avengers: Endgame</b> (2019) - IMDb") == ["Avengers: Endgame"]
    assert vision.clean_titles("Avengers Endgame Movie Poster | Etsy") == ["Avengers Endgame"]
    assert vision.clean_titles("poster") == [] and vision.clean_titles("Rotten Tomatoes") == []
    assert vision.clean_titles("x" * 80) == []


def test_the_best_guess_comes_first():
    titles = vision.candidate_titles(WEB)
    assert titles[0].lower().startswith("avengers") and "Marvel Cinematic Universe" in titles
    assert all("poster" not in t.lower() and "imdb" not in t.lower() for t in titles)
    assert vision.candidate_titles({}) == []


def test_movies_are_ranked_by_how_well_they_match(monkeypatch):
    movies = {"Avengers Endgame": [{"tmdb_id": 2, "title": "Avengers: Endgame Making Of", "popularity": 90, "release_date": "", "poster_path": ""},
                                   {"tmdb_id": 1, "title": "Avengers Endgame", "popularity": 10, "release_date": "", "poster_path": ""}],
              "Other": [{"tmdb_id": 3, "title": "Unrelated", "popularity": 99, "release_date": "", "poster_path": ""}]}
    monkeypatch.setattr(tmdb, "search_movies", lambda q: movies.get(q, []))
    ranked = vision.match_movies(["Avengers Endgame", "Other"])
    assert [m["tmdb_id"] for m in ranked][0] == 1 and len(ranked) == 3


def test_the_monthly_limit_stops_photos_before_google_is_called(monkeypatch):
    fresh()
    config.save(vision_api_key="K" * 30, vision_monthly_limit=2)
    calls = []
    monkeypatch.setattr(vision, "ask_google", lambda data: calls.append(1) or WEB)
    monkeypatch.setattr(tmdb, "search_movies", lambda q: [])
    vision.identify(b"x"); vision.identify(b"x")
    assert vision.used() == 2
    with pytest.raises(vision.VisionError, match="limit"):
        vision.identify(b"x")
    assert len(calls) == 2 and vision.used() == 2
    config.save(vision_monthly_limit=3)
    vision.identify(b"x")
    assert vision.used() == 3


def test_google_errors_become_readable_messages(monkeypatch):
    import io, json, urllib.error
    fresh(); config.save(vision_api_key="K" * 30)
    def failing(code, message):
        def fake(request, timeout=0):
            raise urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps({"error": {"message": message}}).encode()))
        return fake
    for code, message, words in ((400, "API key not valid", "didn't accept"), (403, "Cloud Vision API has not been used", "enabled"), (429, "quota", "too many")):
        monkeypatch.setattr("urllib.request.urlopen", failing(code, message))
        with pytest.raises(vision.VisionError, match=words):
            vision.ask_google(b"x")
    config.save(vision_api_key="")
    with pytest.raises(vision.VisionError, match="isn't set up"):
        vision.ask_google(b"x")


def test_matching_pictures_come_from_googles_answer():
    web = {"fullMatchingImages": [{"url": "https://a.example/full.jpg"}, {"url": "javascript:alert(1)"}, {"url": "https://a.example/full.jpg"}],
           "partialMatchingImages": [{"url": "http://b.example/part.png"}, {"url": "https://c.example/x y.jpg"}, {"url": "https://d.example/4.jpg"}]}
    assert vision.matching_images(web) == ["https://a.example/full.jpg", "http://b.example/part.png", "https://d.example/4.jpg"]
    assert vision.matching_images({}) == []
