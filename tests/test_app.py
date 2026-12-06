import re

from app import tmdb


def test_health(client):
    assert client.get("/health").json() == {"ok": True}


def test_first_visit_goes_to_setup(client):
    response = client.get("/login")
    assert response.status_code == 303 and response.headers["location"] == "/setup"


def test_setup_creates_manager_and_signs_in(client):
    response = client.post("/setup", data={"username": "boss", "display_name": "Boss", "password": "longenough1"})
    assert response.status_code == 303
    assert client.get("/").status_code == 200
    # Setup only works once.
    again = client.post("/setup", data={"username": "other", "display_name": "", "password": "longenough1"})
    assert again.headers["location"] == "/login"


def test_setup_rejects_short_password(client):
    response = client.post("/setup", data={"username": "boss", "display_name": "", "password": "short"})
    assert response.status_code == 400
    assert "at least 8" in response.text


def test_signed_out_users_are_sent_to_login(manager):
    manager.post("/logout")
    response = manager.get("/")
    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_wrong_password(manager):
    manager.post("/logout")
    response = manager.post("/login", data={"username": "boss", "password": "nope"})
    assert response.status_code == 401


def test_crew_must_choose_password_on_first_login(manager, client):
    created = manager.post("/users", data={"username": "sam", "display_name": "Sam", "role": "crew"})
    assert created.status_code == 303
    temp = re.search(r"Temporary password: (\w+)", manager.get("/users").text).group(1)

    manager.post("/logout")
    assert manager.post("/login", data={"username": "sam", "password": temp}).status_code == 303
    assert manager.get("/").headers["location"] == "/password"

    changed = manager.post("/password", data={"current": temp, "new": "my-own-pass", "confirm": "my-own-pass"})
    assert changed.status_code == 303
    assert manager.get("/").status_code == 200


def test_crew_cannot_manage_users(manager):
    manager.post("/users", data={"username": "sam", "display_name": "Sam", "role": "crew"})
    temp = re.search(r"Temporary password: (\w+)", manager.get("/users").text).group(1)
    manager.post("/logout")
    manager.post("/login", data={"username": "sam", "password": temp})
    manager.post("/password", data={"current": temp, "new": "my-own-pass", "confirm": "my-own-pass"})
    assert manager.get("/users").status_code == 403
    assert manager.get("/activity").status_code == 403


def test_duplicate_username_is_refused(manager):
    manager.post("/users", data={"username": "sam", "display_name": "", "role": "crew"})
    manager.post("/users", data={"username": "SAM", "display_name": "", "role": "crew"})
    assert "already taken" in manager.get("/users").text


def add_movie(client, title="Test Movie", release="2026-11-20"):
    response = client.post("/movies/add", data={"title": title, "release_date": release})
    return int(response.headers["location"].rsplit("/", 1)[1])


def test_add_movie_and_count_posters(manager):
    movie_id = add_movie(manager)
    assert "Awaiting stock" in manager.get("/").text

    response = manager.post(f"/movies/{movie_id}/variants", data={"name": "Teaser", "kind": "one_sheet", "copies": "5"})
    variant_id = int(response.headers["location"].split("#v")[1])
    assert "5 in stock" in manager.get(f"/movies/{movie_id}").text
    assert "Awaiting stock" not in manager.get("/").text

    manager.post(f"/variants/{variant_id}/adjust", data={"delta": "-1"})
    assert "4 in stock" in manager.get(f"/movies/{movie_id}").text

    manager.post(f"/variants/{variant_id}/adjust", data={"delta": "-99"})   # can't go below zero
    assert "0 in stock" in manager.get(f"/movies/{movie_id}").text


def test_rotation_toggle(manager):
    movie_id = add_movie(manager)
    response = manager.post(f"/movies/{movie_id}/variants", data={"name": "Final", "kind": "bus_shelter", "copies": "2"})
    variant_id = int(response.headers["location"].split("#v")[1])
    manager.post(f"/variants/{variant_id}/rotation")
    assert "Out of case rotation" in manager.get(f"/movies/{movie_id}").text


def test_bad_date_is_refused(manager):
    movie_id = add_movie(manager)
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "tomorrow", "pull_date": ""})
    assert "isn't a valid date" in manager.get(f"/movies/{movie_id}").text


def test_search_without_api_key_explains_what_to_do(manager):
    assert "TMDB_API_KEY" in manager.get("/movies/add?q=dune").text


def test_search_results_can_be_added(manager, monkeypatch):
    monkeypatch.setattr(tmdb, "search_movies", lambda q: [
        {"tmdb_id": 42, "title": "Found Movie", "release_date": "2027-01-01", "popularity": 9.5, "poster_path": "/x.jpg"}])
    assert "Found Movie" in manager.get("/movies/add?q=found").text
    response = manager.post("/movies/add", data={"tmdb_id": "42", "title": "Found Movie",
                                                  "release_date": "2027-01-01", "popularity": "9.5", "poster_path": "/x.jpg"})
    first = response.headers["location"]
    again = manager.post("/movies/add", data={"tmdb_id": "42", "title": "Found Movie"})
    assert again.headers["location"] == first      # no duplicate


def test_activity_log_records_changes(manager):
    add_movie(manager, title="Logged Movie")
    page = manager.get("/activity").text
    assert "Logged Movie" in page and "boss" in page


def test_only_managers_delete_movies(manager):
    movie_id = add_movie(manager)
    assert manager.post(f"/movies/{movie_id}/delete").status_code == 303
    assert manager.get(f"/movies/{movie_id}").status_code == 404
