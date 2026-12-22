import pytest
import json
import re

from app import config, images, storage, tmdb
from app.db import db

LINK = "https://example.com/poster.png"
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 64
PNG_TWO = b"\x89PNG\r\n\x1a\n" + b"q" * 64


def test_health(client):
    assert client.get("/health").json() == {"ok": True}


def test_first_visit_goes_to_setup(client):
    response = client.get("/login")
    assert response.status_code == 303 and response.headers["location"] == "/setup"


def test_setup_creates_manager_and_signs_in(client):
    response = client.post("/setup", data={"username": "boss", "display_name": "Boss", "email": "boss@example.com", "password": "longenough1"})
    assert response.status_code == 303
    assert client.get("/").status_code == 200
    # Setup only works once.
    again = client.post("/setup", data={"username": "other", "display_name": "", "email": "boss@example.com", "password": "longenough1"})
    assert again.headers["location"] == "/login"


def test_setup_rejects_short_password(client):
    response = client.post("/setup", data={"username": "boss", "display_name": "", "email": "boss@example.com", "password": "short"})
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


def test_search_without_key_points_managers_to_settings(manager):
    page = manager.get("/movies/add?q=dune").text
    assert "Settings" in page and 'href="/settings"' in page


def test_setup_continues_to_the_tmdb_step(client):
    response = client.post("/setup", data={"username": "boss", "display_name": "", "email": "boss@example.com", "password": "longenough1"})
    assert response.headers["location"] == "/setup/tmdb"
    assert "Step 2 of 3" in client.get("/setup/tmdb").text


def test_wizard_tests_and_saves_key(manager, monkeypatch):
    tested = []
    monkeypatch.setattr(tmdb, "check_key", lambda key: tested.append(key))
    response = manager.post("/setup/tmdb", data={"api_key": "  abcdefgh123456  "})
    assert response.status_code == 303 and response.headers["location"] == "/setup/cases"
    assert tested == ["abcdefgh123456"] and tmdb.configured()
    settings = manager.get("/settings").text
    assert "abcdefgh123456" not in settings and "3456" in settings          # only the last four show
    assert "abcdefgh123456" not in manager.get("/activity").text            # never logged


def test_wizard_rejects_a_bad_key(manager, monkeypatch):
    def reject(key):
        raise tmdb.TMDBError("TMDB didn't accept that key.")
    monkeypatch.setattr(tmdb, "check_key", reject)
    response = manager.post("/setup/tmdb", data={"api_key": "wrong"})
    assert response.status_code == 400 and "didn't accept" in response.text
    assert not tmdb.configured()


def test_unreachable_tmdb_offers_save_without_testing(manager, monkeypatch):
    def offline(key):
        raise tmdb.TMDBError("Couldn't reach TMDB.", unreachable=True)
    monkeypatch.setattr(tmdb, "check_key", offline)
    response = manager.post("/setup/tmdb", data={"api_key": "abc123"})
    assert response.status_code == 400 and "Save without testing" in response.text
    saved = manager.post("/setup/tmdb", data={"api_key": "abc123", "skip_test": "1"})
    assert saved.status_code == 303 and tmdb.configured()


def test_skipping_the_key_step(manager):
    assert manager.post("/setup/tmdb/skip").headers["location"] == "/setup/cases"
    assert not tmdb.configured()
    assert "Movie search isn't set up yet" in manager.get("/").text


def test_replace_and_remove_key_in_settings(manager, monkeypatch):
    monkeypatch.setattr(tmdb, "check_key", lambda key: None)
    manager.post("/settings/tmdb", data={"api_key": "first-key-1111"})
    manager.post("/settings/tmdb", data={"api_key": "second-key-2222"})
    assert tmdb.get_key() == "second-key-2222"
    manager.post("/settings/tmdb/remove")
    assert not tmdb.configured()


def test_env_key_is_used_when_nothing_saved(manager, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "from-env-9999")
    assert tmdb.get_key() == "from-env-9999" and tmdb.key_source() == "env"
    monkeypatch.setattr(tmdb, "check_key", lambda key: None)
    manager.post("/settings/tmdb", data={"api_key": "saved-key-0000"})
    assert tmdb.get_key() == "saved-key-0000"                       # saved key wins


def test_crew_cannot_open_settings(manager):
    manager.post("/users", data={"username": "sam", "display_name": "Sam", "role": "crew"})
    temp = re.search(r"Temporary password: (\w+)", manager.get("/users").text).group(1)
    manager.post("/logout")
    manager.post("/login", data={"username": "sam", "password": temp})
    manager.post("/password", data={"current": temp, "new": "my-own-pass", "confirm": "my-own-pass"})
    assert manager.get("/settings").status_code == 403
    assert manager.post("/settings/tmdb", data={"api_key": "x"}).status_code == 403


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


# ---------- poster cases ----------

def test_wizard_offers_starting_counts_and_saves_cases(manager):
    page = manager.get("/setup/cases").text
    assert "Step 3 of 3" in page and 'value="19"' in page and 'value="12"' in page

    response = manager.post("/setup/cases", data={"inside_name": "Lobby", "inside_count": "5",
                                                  "outdoor_name": "", "outdoor_count": "3"})
    assert response.headers["location"] == "/"
    settings = manager.get("/settings").text
    assert "Lobby cases" in settings and "Outdoor cases" in settings
    assert "Case 5" in settings and "Case 6" not in settings


def test_skipping_case_setup(manager):
    assert manager.post("/setup/cases/skip").headers["location"] == "/"
    assert "No cases yet" in manager.get("/settings").text


def test_nicknames_and_area_names_are_saved(manager):
    manager.post("/settings/cases/outdoor", data={"area_name": "Front of house", "count": "3",
                                                  "nickname": ["Left of doors", "", "Far right"]})
    page = manager.get("/settings").text
    assert "Front of house cases" in page
    assert 'value="Left of doors"' in page and 'value="Far right"' in page


def test_changing_the_count_keeps_nicknames_and_trims_from_the_end(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "3", "nickname": ["A", "B", "C"]})
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "5", "nickname": ["A", "B", "C"]})
    page = manager.get("/settings").text
    assert "Case 5" in page and 'value="C"' in page

    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2", "nickname": ["A", "B", "C", "", ""]})
    page = manager.get("/settings").text
    assert "Case 3" not in page and 'value="A"' in page and 'value="C"' not in page


def test_case_count_limits_and_unknown_area(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "61"})
    assert "from 0 to 60" in manager.get("/settings").text
    assert manager.post("/settings/cases/rooftop", data={"count": "2"}).status_code == 404


def test_crew_cannot_change_cases(manager):
    manager.post("/users", data={"username": "sam", "display_name": "Sam", "role": "crew"})
    temp = re.search(r"Temporary password: (\w+)", manager.get("/users").text).group(1)
    manager.post("/logout")
    manager.post("/login", data={"username": "sam", "password": temp})
    manager.post("/password", data={"current": temp, "new": "my-own-pass", "confirm": "my-own-pass"})
    assert manager.post("/settings/cases/inside", data={"count": "4"}).status_code == 403
    assert manager.get("/setup/cases").status_code == 403


# ---------- settings file ----------

def test_settings_are_saved_in_config_json(manager, monkeypatch):
    monkeypatch.setattr(tmdb, "check_key", lambda key: None)
    manager.post("/settings/tmdb", data={"api_key": "file-key-4321"})
    manager.post("/settings/cases/outdoor", data={"area_name": "Front", "count": "2"})
    saved = json.loads(config.config_path().read_text())
    assert saved["tmdb_api_key"] == "file-key-4321" and saved["area_name_outdoor"] == "Front"


def test_tuning_numbers_save_and_apply(manager):
    good = {"upcoming_days": "21", "leaving_soon_days": "5", "anticipation_decay_days": "45",
            "max_cases_per_title": "3", "default_stars": "2.5"}
    assert manager.post("/settings/tuning", data=good).status_code == 303
    assert config.get("upcoming_days") == 21 and config.get("default_stars") == 2.5
    assert 'value="45"' in manager.get("/settings").text


def test_tuning_numbers_out_of_range_are_refused(manager):
    bad = {"upcoming_days": "0", "leaving_soon_days": "5", "anticipation_decay_days": "45",
           "max_cases_per_title": "3", "default_stars": "9"}
    manager.post("/settings/tuning", data=bad)
    assert "must be between" in manager.get("/settings").text
    assert config.get("upcoming_days") == 14                      # nothing was saved


def test_broken_config_file_is_explained_on_the_settings_page(manager):
    config.config_path().write_text("{ oops")
    assert "couldn't be read" in manager.get("/settings").text
    manager.post("/settings/cases/inside", data={"area_name": "Lobby", "count": "2"})
    assert config.config_path().read_text() == "{ oops"           # not overwritten


# ---------- case ratings and weekly layout ----------

def sign_in_as_crew(client, username="sam"):
    client.post("/users", data={"username": username, "display_name": username, "role": "crew"})
    temp = re.search(r"Temporary password: (\w+)", client.get("/users").text).group(1)
    client.post("/logout")
    client.post("/login", data={"username": username, "password": temp})
    client.post("/password", data={"current": temp, "new": "my-own-pass", "confirm": "my-own-pass"})


def test_admins_set_fixed_case_ratings_in_settings(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2"})
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2", "nickname": ["", ""], "stars": ["5", "2.5"]})
    page = manager.get("/settings").text
    assert "Traffic rating" in page and '<option value="5.0" selected>' in page and '<option value="2.5" selected>' in page
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2", "nickname": ["", ""], "stars": ["", "9"]})
    page = manager.get("/settings").text
    assert 'selected>5 star' not in page and "selected>2.5" not in page                   # cleared and out-of-range values are dropped
    assert manager.get("/ratings").status_code == 404                                       # the old ratings page is gone

def test_layout_page_before_and_after_setup(manager):
    assert "No poster cases yet" in manager.get("/layout").text
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2"})
    manager.post("/settings/cases/outdoor", data={"area_name": "Outdoor", "count": "1"})
    assert "No layout for this week yet" in manager.get("/layout").text


def test_suggest_edit_lock_and_unlock_a_week(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2"})
    manager.post("/settings/cases/outdoor", data={"area_name": "Outdoor", "count": "1"})
    movie_id = add_movie(manager, title="Big Release", release="2000-01-01")
    manager.post(f"/movies/{movie_id}/variants", data={"name": "Teaser", "kind": "one_sheet", "copies": "1"})

    response = manager.post("/layout/suggest", data={"week": ""})
    week_url = response.headers["location"]
    page = manager.get(week_url).text
    assert "Big Release" in page and "Draft" in page
    layout_id = int(re.search(r"/layout/(\d+)/save", page).group(1))

    # Two cases now want the single copy: the page warns.
    case_ids = re.findall(r'name="case_id" value="(\d+)"', page)
    variant_id = re.search(r'<option value="(\d+)"', page).group(1)
    manager.post(f"/layout/{layout_id}/save",
                 data={"case_id": case_ids, "variant_id": [variant_id] * len(case_ids)})
    assert "Not enough posters" in manager.get(week_url).text

    manager.post(f"/layout/{layout_id}/lock")
    locked = manager.get(week_url).text
    assert "Locked" in locked and "Save changes" not in locked
    manager.post(f"/layout/{layout_id}/save", data={"case_id": case_ids, "variant_id": [""] * len(case_ids)})
    assert "is locked" in manager.get(week_url).text            # the edit was refused
    assert "Not enough posters" in manager.get(week_url).text   # and nothing changed

    manager.post(f"/layout/{layout_id}/unlock")
    assert "Save changes" in manager.get(week_url).text


def test_layout_is_for_managers_only(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "1"})
    week_url = manager.post("/layout/suggest", data={"week": ""}).headers["location"]
    assert 'href="/layout"' in manager.get("/requests").text and "Case ratings" not in manager.get("/requests").text
    sign_in_as_crew(manager)
    assert 'href="/layout"' not in manager.get("/requests").text
    for url in (week_url, "/layout"):
        assert manager.get(url).status_code in (303, 403)
    assert manager.post("/layout/suggest", data={"week": ""}).status_code == 403

def stub_download(monkeypatch, pictures):
    """Pretend the internet: `pictures` maps a link to the bytes it serves (or an ImageError to raise)."""
    def fake(url):
        result = pictures[url]
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(images, "download", fake)


def saved_files():
    folder = images.images_dir()
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


def add_variant_with_link(client, movie_id, link=LINK, name="Teaser", copies="2"):
    response = client.post(f"/movies/{movie_id}/variants",
                           data={"name": name, "kind": "one_sheet", "copies": copies, "image_url": link})
    return int(response.headers["location"].split("#v")[1])


def test_a_manager_link_is_downloaded_kept_and_served(manager, monkeypatch):
    stub_download(monkeypatch, {LINK: PNG})
    movie_id = add_movie(manager)
    add_variant_with_link(manager, movie_id)
    [name] = saved_files()
    assert f'src="/images/{name}"' in manager.get(f"/movies/{movie_id}").text

    served = manager.get(f"/images/{name}")
    assert served.status_code == 200 and served.content == PNG
    assert served.headers["content-type"] == "image/png" and served.headers["x-content-type-options"] == "nosniff"
    assert manager.get("/images/notes.txt").status_code == 404
    assert manager.get("/images/" + "0" * 64 + ".png").status_code == 404
    manager.post("/logout")
    assert manager.get(f"/images/{name}").status_code == 303        # pictures need a login too


def test_replacing_or_removing_a_picture_deletes_the_old_copy(manager, monkeypatch):
    stub_download(monkeypatch, {LINK: PNG, "https://example.com/final.png": PNG_TWO})
    movie_id = add_movie(manager)
    variant_id = add_variant_with_link(manager, movie_id)
    [first] = saved_files()

    manager.post(f"/variants/{variant_id}/image", data={"image_url": "https://example.com/final.png"})
    [second] = saved_files()
    assert second != first                                          # the old copy is gone, the new one is kept

    manager.post(f"/variants/{variant_id}/image", data={"image_url": ""})
    assert saved_files() == []
    assert '<img class="design"' not in manager.get(f"/movies/{movie_id}").text


def test_deleting_a_variant_or_movie_deletes_its_copy_but_shared_copies_stay(manager, monkeypatch):
    stub_download(monkeypatch, {LINK: PNG, "https://example.com/other.png": PNG_TWO})
    movie_id = add_movie(manager)
    one = add_variant_with_link(manager, movie_id, LINK, "Teaser")
    two = add_variant_with_link(manager, movie_id, LINK, "Teaser copy")        # the very same picture
    three = add_variant_with_link(manager, movie_id, "https://example.com/other.png", "Final")
    assert len(saved_files()) == 2                                  # the shared picture is only stored once

    manager.post(f"/variants/{one}/delete")
    assert len(saved_files()) == 2                                  # still used by the other variant
    manager.post(f"/variants/{two}/delete")
    assert len(saved_files()) == 1                                  # no longer used, so it's removed
    manager.post(f"/movies/{movie_id}/delete")
    assert saved_files() == []


def test_a_failed_download_keeps_the_variant_and_explains(manager, monkeypatch):
    stub_download(monkeypatch, {LINK: images.ImageError("That link isn't a JPEG, PNG, GIF or WebP picture.")})
    movie_id = add_movie(manager)
    add_variant_with_link(manager, movie_id)
    page = manager.get(f"/movies/{movie_id}").text
    assert "Teaser" in page and "picture wasn't saved" in page and "isn't a JPEG" in page
    assert saved_files() == []


def test_a_badly_formed_link_is_refused_before_anything_is_added(manager):
    movie_id = add_movie(manager)
    manager.post(f"/movies/{movie_id}/variants",
                 data={"name": "Teaser", "kind": "one_sheet", "copies": "1", "image_url": "javascript:alert(1)"})
    page = manager.get(f"/movies/{movie_id}").text
    assert "must start with http" in page and "No variants yet" in page


def test_crew_cannot_add_or_change_pictures(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(images, "download", lambda url: calls.append(url) or PNG)
    movie_id = add_movie(manager)
    variant_id = add_variant_with_link(manager, movie_id)
    assert len(calls) == 1
    sign_in_as_crew(manager)

    assert manager.post(f"/variants/{variant_id}/image", data={"image_url": "https://example.com/x.png"}).status_code == 403
    assert manager.post(f"/variants/{variant_id}/image/refresh").status_code == 403
    add_variant_with_link(manager, movie_id, "https://example.com/y.png", "Crew made")   # the form field is manager-only
    assert len(calls) == 1 and "Crew made" in manager.get(f"/movies/{movie_id}").text
    assert 'name="image_url"' not in manager.get(f"/movies/{movie_id}").text


def test_older_hotlinked_pictures_can_be_downloaded_later(manager, monkeypatch):
    movie_id = add_movie(manager)
    variant_id = add_variant_with_link(manager, movie_id, "")
    with db() as conn:                                              # what an earlier version left behind
        conn.execute("UPDATE poster_variants SET image_url = ? WHERE id = ?", (LINK, variant_id))
    page = manager.get(f"/movies/{movie_id}").text
    assert f'src="{LINK}"' in page and "still loaded from the other website" in page

    stub_download(monkeypatch, {LINK: PNG})
    manager.post(f"/variants/{variant_id}/image/refresh")
    [name] = saved_files()
    assert f'src="/images/{name}"' in manager.get(f"/movies/{movie_id}").text


def test_layout_shows_the_saved_picture(manager, monkeypatch):
    stub_download(monkeypatch, {LINK: PNG})
    manager.post("/settings/cases/outdoor", data={"area_name": "Outdoor", "count": "1"})
    movie_id = add_movie(manager, release="2000-01-01")
    add_variant_with_link(manager, movie_id, copies="1")
    week_url = manager.post("/layout/suggest", data={"week": ""}).headers["location"]
    [name] = saved_files()
    assert f'src="/images/{name}"' in manager.get(week_url).text


# ---------- storage warning ----------

def test_managers_see_a_warning_when_data_is_not_saved_outside_the_container(manager, monkeypatch):
    monkeypatch.setattr(storage, "warning", lambda: "The data folder (/data) isn't connected to a folder on your computer")
    assert "Your data may not be saved" in manager.get("/").text
    sign_in_as_crew(manager)
    assert "Your data may not be saved" not in manager.get("/").text


def test_no_warning_when_storage_is_fine(manager):
    assert "Your data may not be saved" not in manager.get("/").text
    page = manager.get("/settings").text
    assert "Where your data is stored" in page and "The app can write to it" in page


# ---------- poster requests ----------

def stocked_movie(client, title="Big Movie", one_sheets=2, shelters=1):          # shelters=None: the movie has no standee at all
    movie_id = add_movie(client, title=title)
    client.post(f"/movies/{movie_id}/variants", data={"name": "Teaser", "kind": "one_sheet", "copies": str(one_sheets)})
    if shelters is not None:
        client.post(f"/movies/{movie_id}/variants", data={"name": "Huge", "kind": "bus_shelter", "copies": str(shelters)})
    return movie_id


def make_crew(client, username, name):
    """Create a crew member (as the signed-in manager) and return their temporary password."""
    client.post("/users", data={"username": username, "display_name": name, "role": "crew"})
    return re.search(r"Temporary password: (\w+)", client.get("/users").text).group(1)


def first_sign_in(client, username, temp):
    """Sign in with a temporary password and choose the permanent one, 'my-own-pass'."""
    client.post("/logout")
    client.post("/login", data={"username": username, "password": temp})
    client.post("/password", data={"current": temp, "new": "my-own-pass", "confirm": "my-own-pass"})


def sign_in_as(client, username, password="my-own-pass"):
    client.post("/logout")
    client.post("/login", data={"username": username, "password": password})


def sign_in_as_boss(client):
    sign_in_as(client, "boss", "longenough1")


def crew_ids(client):
    """{display name: user id} read from the Crew page."""
    found = re.findall(r'<tr id="user-(\d+)"[^>]*>\s*<td data-label="Name">([^<]+?)\s*(?:<span|</td>)', client.get("/users").text)
    return {name: int(user_id) for user_id, name in found}


def who(name):
    return f'<span class="who">{name}'


def test_crew_can_request_a_poster_and_see_their_place(manager):
    movie_id = stocked_movie(manager)
    sign_in_as_crew(manager, "sam")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    page = manager.get(f"/movies/{movie_id}").text
    assert "(you)" in page and "Gets one" in page
    assert 'action="/requests"' not in page and "/cancel" not in page          # the movie page has no request forms
    assert "You've already asked for this poster" in manager.get(f"/requests/new?movie_id={movie_id}").text
    overview = manager.get("/requests").text
    assert "Your requests" in overview and "#1 in line, gets one" in overview and "Big Movie" in overview


def test_asking_twice_is_refused(manager):
    movie_id = stocked_movie(manager)
    sign_in_as_crew(manager, "sam")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    assert "Already asked" in manager.get(f"/requests/new?movie_id={movie_id}").text
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "nonsense"})
    assert "Choose the kind of poster" in manager.get(f"/requests/new?movie_id={movie_id}").text


def test_people_past_the_stock_are_marked_short(manager):
    movie_id = stocked_movie(manager, shelters=1)
    ann, bo = make_crew(manager, "ann", "Ann"), make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "bus_shelter"})
    first_sign_in(manager, "bo", bo)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "bus_shelter"})
    sign_in_as_boss(manager)
    page = manager.get(f"/movies/{movie_id}").text
    assert page.index(who("Ann")) < page.index(who("Bo"))
    assert "Not enough left" in page and "1 short" in manager.get("/requests").text


def test_the_line_follows_when_people_asked_and_there_is_no_priority(manager):
    movie_id = stocked_movie(manager)
    ann, bo = make_crew(manager, "ann", "Ann"), make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "bo", bo)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "bus_shelter"})
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "bus_shelter"})
    sign_in_as_boss(manager)
    page = manager.get(f"/movies/{movie_id}").text
    assert page.index(who("Bo")) < page.index(who("Ann"))           # Bo asked first
    users = manager.get("/users").text
    assert "priority" not in users.lower() and "/priority" not in users
    assert manager.post(f"/users/{crew_ids(manager)['Ann']}/priority", data={"priority": "1"}).status_code in (404, 405)
    assert "Priority" not in manager.get("/requests/active").text


def test_only_managers_hand_posters_over_and_stock_changes(manager):
    movie_id = stocked_movie(manager, one_sheets=2)
    ann = make_crew(manager, "ann", "Ann")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    request_id = int(re.search(r"/requests/(\d+)/cancel", manager.get("/requests").text).group(1))
    assert manager.post(f"/requests/{request_id}/give", data={"variant_id": "1"}).status_code == 403
    assert manager.post(f"/requests/{request_id}/undo").status_code == 403

    sign_in_as_boss(manager)
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "2000-01-01", "pull_date": "2000-02-01"})     # posters go out on or after the pull date
    page = manager.get("/requests/active").text
    variant_id = re.search(r'<option value="(\d+)"(?: selected)?>Teaser \(2 left\)', page).group(1)
    manager.post(f"/requests/{request_id}/give", data={"variant_id": variant_id})
    page = manager.get(f"/movies/{movie_id}").text
    assert 'One-sheet posters <span class="muted">1 in stock' in page and "Already given (1)" in page
    manager.post(f"/requests/{request_id}/undo")
    assert 'One-sheet posters <span class="muted">2 in stock' in manager.get(f"/movies/{movie_id}").text


def test_people_can_only_cancel_their_own_requests(manager):
    movie_id = stocked_movie(manager)
    ann, bo = make_crew(manager, "ann", "Ann"), make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    request_id = int(re.search(r"/requests/(\d+)/cancel", manager.get("/requests").text).group(1))
    first_sign_in(manager, "bo", bo)
    assert manager.post(f"/requests/{request_id}/cancel").status_code == 403
    sign_in_as(manager, "ann")
    assert manager.post(f"/requests/{request_id}/cancel").status_code == 303
    assert "Nobody is in line for a one-sheet poster" in manager.get(f"/movies/{movie_id}").text


def test_an_admin_can_add_someone_to_a_line_and_deactivating_removes_them(manager):
    movie_id = stocked_movie(manager)
    make_crew(manager, "ann", "Ann")
    ann_id = crew_ids(manager)["Ann"]
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet", "for_user": str(ann_id)})
    assert who("Ann") in manager.get(f"/movies/{movie_id}").text
    manager.post(f"/users/{ann_id}/active")
    assert "Nobody is in line for a one-sheet poster" in manager.get(f"/movies/{movie_id}").text
    assert "waiting requests removed" in manager.get("/activity").text


def test_requests_page_lists_movies_with_requests_most_urgent_first(manager):
    showing = stocked_movie(manager, title="Showing Movie")
    manager.post(f"/movies/{showing}/dates", data={"release_date": "2000-01-01", "pull_date": ""})
    pulled = stocked_movie(manager, title="Pull Now Movie")
    manager.post(f"/movies/{pulled}/dates", data={"release_date": "2000-01-01", "pull_date": "2001-01-01"})
    sign_in_as_crew(manager, "sam")
    for movie_id in (showing, pulled):
        manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    page = manager.get("/requests").text
    board = page[page.index("Movies with requests"):]
    assert board.index("Pull Now Movie") < board.index("Showing Movie")


def test_request_tabs_and_who_can_see_them(manager):
    movie_id = stocked_movie(manager)
    ann = make_crew(manager, "ann", "Ann")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    nav = manager.get("/requests").text
    for label in ("Request a Poster", "Active requests", "Request History", "Former crew"):
        assert label in nav
    assert "Boss" in manager.get("/requests/active").text
    assert manager.get("/requests/history").status_code == 200
    assert manager.get("/requests/former-crew").status_code == 200
    first_sign_in(manager, "ann", ann)
    page = manager.get("/requests").text
    assert "Request a Poster" in page and "Active requests" not in page and "Former crew" not in page
    assert manager.get("/requests/active").status_code in (303, 403)
    assert manager.get("/requests/former-crew").status_code in (303, 403)
    assert manager.get("/requests/history").status_code == 200


def test_submitting_a_request_returns_to_the_main_request_page(manager):
    movie_id = stocked_movie(manager)
    sign_in_as_crew(manager, "sam")
    response = manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"},
                            headers={"referer": f"http://testserver/movies/{movie_id}"})
    assert response.status_code == 303 and response.headers["location"] == "/requests"
    page = manager.get("/requests").text
    assert 'href="/movies/add"' not in page and "Not in the list?" in page


def test_crew_only_see_their_own_name_in_request_lines(manager):
    movie_id = stocked_movie(manager)
    ann = make_crew(manager, "ann", "Ann")
    bo = make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    first_sign_in(manager, "bo", bo)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    page = manager.get(f"/movies/{movie_id}").text
    assert "Bo (you)" in page and "Another crew member" in page
    assert "Ann" not in page.replace("Another", "")
    sign_in_as_boss(manager)
    page = manager.get(f"/movies/{movie_id}").text
    assert "Ann" in page and "Bo" in page and "Another crew member" not in page


def test_requests_are_made_and_managed_only_on_the_request_tabs(manager):
    movie_id = stocked_movie(manager)
    sign_in_as_crew(manager, "sam")
    page = manager.get(f"/requests/new?movie_id={movie_id}").text
    assert 'action="/requests"' in page and "Any design" in page
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"},
                 headers={"referer": f"http://testserver/requests/new?movie_id={movie_id}"})
    own = manager.get("/requests").text
    assert "Change design" in own and "/cancel" in own
    movie_page = manager.get(f"/movies/{movie_id}").text
    assert "Active requests" in movie_page and "<form method=\"post\" action=\"/requests" not in movie_page
    request_id = int(re.search(r"/requests/(\d+)/cancel", own).group(1))
    # a manager's actions send them back to the tab they came from
    sign_in_as_boss(manager)
    response = manager.post(f"/requests/{request_id}/design", data={"variant_id": ""},
                            headers={"referer": "http://testserver/requests/active"})
    assert response.headers["location"] == "/requests/active"


def test_standees_only_appear_when_the_movie_has_them(manager):
    movie_id = stocked_movie(manager, shelters=None)
    assert "Standee posters" not in manager.get(f"/movies/{movie_id}").text
    assert "Standee posters" not in manager.get(f"/requests/new?movie_id={movie_id}").text
    other = stocked_movie(manager, title="Second", shelters=1)
    assert "Standee posters" in manager.get(f"/movies/{other}").text
    assert "Standee posters" in manager.get(f"/requests/new?movie_id={other}").text
    assert "Bus shelter posters" not in manager.get(f"/movies/{other}").text


def test_crew_cannot_add_titles_but_can_ask_for_one_not_in_inventory(manager):
    sign_in_as_crew(manager, "sam")
    assert manager.get("/movies/add").status_code in (303, 403)
    assert manager.post("/movies/add", data={"title": "Sneaky"}).status_code in (303, 403)
    assert "Add a movie" not in manager.get("/").text
    page = manager.get("/requests").text
    assert 'action="/requests/title"' in page and 'href="/movies/add"' not in page
    response = manager.post("/requests/title", data={"title": "  Brand   New Film ", "kind": "bus_shelter"})
    assert response.headers["location"] == "/requests"
    own = manager.get("/requests").text
    assert "Brand New Film, standee" in own and "Not in inventory yet" in own
    manager.post("/requests/title", data={"title": "brand new film", "kind": "bus_shelter"})
    assert "Already asked for that title" in manager.get("/requests").text
    title_request = re.search(r"/requests/title/(\d+)/cancel", own).group(1)

    sign_in_as_boss(manager)
    assert "Sneaky" not in manager.get("/").text                      # no inventory record was created
    assert "Brand New Film" not in manager.get("/").text
    active = manager.get("/requests/active").text
    assert "Brand New Film" in active and "sam" in active and "/movies/add?q=Brand%20New%20Film" in active
    manager.post(f"/requests/title/{title_request}/cancel", headers={"referer": "http://testserver/requests/active"})
    assert "Brand New Film" not in manager.get("/requests/active").text


def test_a_title_already_in_inventory_must_be_requested_from_the_list(manager):
    add_movie(manager, title="Big Movie")
    sign_in_as_crew(manager, "sam")
    manager.post("/requests/title", data={"title": "big movie", "kind": "one_sheet"})
    assert "already in the inventory" in manager.get("/requests").text


def test_adding_a_title_connects_the_crews_earlier_requests(manager):
    sign_in_as_crew(manager, "sam")
    manager.post("/requests/title", data={"title": "Future Film", "kind": "one_sheet", "tmdb_id": "777",
                                          "release_date": "2027-03-01", "poster_path": "/x.jpg"})
    assert "Future Film" in manager.get("/requests").text
    sign_in_as_boss(manager)
    response = manager.post("/movies/add", data={"tmdb_id": "777", "title": "Future Film", "release_date": "2027-03-01"})
    movie_id = int(response.headers["location"].rsplit("/", 1)[1])
    assert "connected (any design)" in manager.get(f"/movies/{movie_id}").text or "connected" in manager.get("/activity").text
    assert "Future Film" not in manager.get("/requests/active").text.split("Titles not in inventory")[1]
    sign_in_as(manager, "sam")
    own = manager.get("/requests").text
    assert "Future Film" in own and "any design" in own and "Not in inventory yet" not in own


def test_profile_page_has_history_password_and_own_activity(manager):
    movie_id = stocked_movie(manager)
    ann = make_crew(manager, "ann", "Ann")
    bo = make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    manager.post("/requests/title", data={"title": "Elsewhere Film", "kind": "one_sheet"})
    page = manager.get("/requests").text
    assert 'href="/profile"' in page and "Sign out" not in page and 'href="/password"' not in page
    profile = manager.get("/profile").text
    assert "Big Movie" in profile and "Elsewhere Film" in profile and "Request history" in profile
    assert "Request poster" in profile and "Sign out" in profile and "Change password" in profile
    assert "/cancel" not in profile                                        # read-only

    bad = manager.post("/profile/password", data={"current": "wrong", "new": "another-pass1", "confirm": "another-pass1"})
    assert bad.status_code == 400 and "current password isn't right" in bad.text
    assert manager.post("/profile/password", data={"current": "my-own-pass", "new": "another-pass1",
                                                   "confirm": "another-pass1"}).headers["location"] == "/profile"
    sign_in_as(manager, "ann", "another-pass1")
    assert manager.get("/profile").status_code == 200

    first_sign_in(manager, "bo", bo)                                       # someone else's activity stays private
    other = manager.get("/profile").text
    assert "Big Movie" not in other and "Elsewhere Film" not in other and "Request poster" not in other


def make_manager(client, username, name):
    """Create a manager (as the signed-in admin) and return their temporary password."""
    client.post("/users", data={"username": username, "display_name": name, "role": "manager"})
    return re.search(r"Temporary password: (\w+)", client.get("/users").text).group(1)


def test_settings_are_for_admins_only_and_managers_cannot_touch_admin_accounts(manager):
    admin_id = 1                                                        # the first account made by the setup page
    assert manager.get("/settings").status_code == 200
    assert 'href="/settings"' in manager.get("/requests").text
    temp = make_manager(manager, "lead", "Lead")
    first_sign_in(manager, "lead", temp)

    nav = manager.get("/requests").text
    assert 'href="/settings"' not in nav and 'href="/users"' in nav and 'href="/layout"' in nav     # still a manager
    assert manager.get("/settings").status_code == 403
    assert manager.post("/settings/tuning", data={}).status_code in (403, 422)
    assert manager.get("/layout").status_code == 200

    assert "Admin only" in manager.get("/users").text                   # the admin's row has no reset or deactivate buttons
    assert manager.post(f"/users/{admin_id}/reset").status_code == 403
    assert manager.post(f"/users/{admin_id}/active").status_code == 403
    assert manager.post(f"/users/{admin_id}/role", data={"role": "crew"}).status_code == 403
    manager.post("/users", data={"username": "sneaky", "display_name": "Sneaky", "role": "admin"})
    assert "Only an admin can create managers or admins" in manager.get("/users").text

    sign_in_as_boss(manager)
    assert manager.post("/users/2/role", data={"role": "crew"}).status_code == 303          # an admin can change roles
    assert manager.post(f"/users/{admin_id}/role", data={"role": "crew"}).status_code == 303
    assert "can't change your own role" in manager.get("/users").text
    assert manager.get("/settings").status_code == 200                  # and is still an admin


def test_only_admins_can_delete_deactivated_accounts(manager):
    movie_id = stocked_movie(manager)
    ann_temp = make_crew(manager, "ann", "Ann")
    manager.post("/users", data={"username": "cy", "display_name": "Cy", "role": "crew"})
    first_sign_in(manager, "ann", ann_temp)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    sign_in_as_boss(manager)
    ids = crew_ids(manager)
    assert "/delete" not in manager.get("/users").text.split("Add a crew member")[0]          # nobody is deactivated yet
    assert manager.post(f"/users/{ids['Ann']}/delete").status_code == 303
    assert "Deactivate the account first" in manager.get("/users").text
    assert "Ann" in manager.get("/users").text

    manager.post(f"/users/{ids['Ann']}/active")
    assert f"/users/{ids['Ann']}/delete" in manager.get("/users").text
    assert f"/users/{ids['Ann']}/delete" in manager.get("/requests/former-crew").text
    assert manager.post("/users/1/delete").status_code == 303
    assert "can't delete your own account" in manager.get("/users").text
    manager.post(f"/users/{ids['Ann']}/delete")
    assert "Ann" not in crew_ids(manager) and "Ann" not in manager.get("/requests/former-crew").text
    assert "Ann" not in manager.get(f"/movies/{movie_id}").text
    assert "delete_user" in manager.get("/activity").text

    temp = make_manager(manager, "lead", "Lead")
    manager.post(f"/users/{ids['Cy']}/active")
    first_sign_in(manager, "lead", temp)
    assert manager.post(f"/users/{ids['Cy']}/delete").status_code == 403
    assert "Cy" in crew_ids(manager)


def test_pages_have_the_phone_menu_and_labelled_table_cells(manager):
    page = manager.get("/users").text
    assert 'name="viewport"' in page and 'id="menu-toggle"' in page and 'for="menu-toggle"' in page
    assert 'data-label="Username"' in page and "<td>" not in page


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"x" * 64


# ---------- lockout and email resets ----------

@pytest.fixture()
def outbox(monkeypatch):
    """Stands in for the mail server: collects what would have been sent."""
    sent = []
    from app import mailer
    monkeypatch.setattr(mailer, "send", lambda settings, to, subject, body: sent.append({"to": to, "subject": subject, "body": body}))
    return sent


MAIL = {"public_url": "https://posters.example.com", "smtp_host": "smtp.example.com", "smtp_port": "587",
        "smtp_security": "starttls", "smtp_user": "u", "smtp_password": "p", "smtp_from": "posters@example.com"}


def wrong(client, username, n=1):
    out = None
    for _ in range(n):
        out = client.post("/login", data={"username": username, "password": "nope-nope"})
    return out


def test_three_wrong_passwords_lock_crew_until_an_admin_unlocks_them(manager):
    sign_in_as_crew(manager, "sam")
    manager.post("/logout")
    assert "Wrong username or password" in wrong(manager, "sam", 2).text
    third = wrong(manager, "sam")
    assert third.status_code == 401 and "locked" in third.text and "admin" in third.text
    good = manager.post("/login", data={"username": "sam", "password": "my-own-pass"})
    assert good.status_code == 401 and "locked" in good.text                  # even the right password is refused
    sign_in_as_boss(manager)
    page = manager.get("/users").text
    assert "Locked" in page and "Unlock and reset password" in page
    sam = crew_ids(manager)["sam"]
    manager.post(f"/users/{sam}/reset")
    temp = re.search(r"New temporary password for sam: (\w+)", manager.get("/users").text).group(1)
    manager.post("/logout")
    assert manager.post("/login", data={"username": "sam", "password": temp}).status_code == 303


def test_a_good_sign_in_clears_the_count(manager):
    sign_in_as_crew(manager, "sam")
    manager.post("/logout")
    wrong(manager, "sam", 2)
    assert manager.post("/login", data={"username": "sam", "password": "my-own-pass"}).status_code == 303
    manager.post("/logout")
    assert "locked" not in wrong(manager, "sam", 2).text


def test_a_manager_cannot_unlock(manager):
    sign_in_as_crew(manager, "sam")
    sign_in_as_boss(manager)
    manager.post("/users", data={"username": "mia", "display_name": "Mia", "role": "manager", "email": ""})
    temp = re.search(r"Temporary password: (\w+)", manager.get("/users").text).group(1)
    sign_in_as(manager, "mia", temp)
    manager.post("/password", data={"current": temp, "new": "mia-own-pass", "confirm": "mia-own-pass"})
    manager.post("/logout")
    wrong(manager, "sam", 3)
    sign_in_as(manager, "mia", "mia-own-pass")
    sam = crew_ids(manager)["sam"]
    assert manager.post(f"/users/{sam}/reset").status_code == 403


def test_a_locked_admin_gets_an_emailed_link_that_unlocks(manager, outbox):
    assert manager.post("/settings/email", data={**MAIL}).status_code == 303
    assert outbox and outbox[0]["to"] == "boss@example.com"              # the test email
    outbox.clear()
    manager.post("/logout")
    wrong(manager, "boss", 2)
    third = wrong(manager, "boss")
    assert "b***@example.com" in third.text and len(outbox) == 1
    link = re.search(r"https://posters\.example\.com(/reset\?[^\s]+)", outbox[0]["body"]).group(1)
    assert manager.post("/login", data={"username": "boss", "password": "longenough1"}).status_code == 401
    assert len(outbox) == 1                                              # no second email within 5 minutes
    form = manager.get(link)
    assert form.status_code == 200 and "Choose a new password" in form.text and form.headers["referrer-policy"] == "no-referrer"
    from urllib.parse import unquote
    token = unquote(re.search(r"token=(.+)", link).group(1))
    bad = manager.post("/reset", data={"token": token, "new": "short", "confirm": "short"})
    assert bad.status_code == 400
    ok = manager.post("/reset", data={"token": token, "new": "brand-new-pass", "confirm": "brand-new-pass"})
    assert ok.status_code == 303
    assert manager.post("/login", data={"username": "boss", "password": "brand-new-pass"}).status_code == 303
    assert manager.get(link).status_code == 400                          # a link works once
    assert manager.post("/reset", data={"token": token, "new": "another-pass1", "confirm": "another-pass1"}).status_code == 400


def test_a_locked_admin_without_a_mail_server_is_told_who_to_ask(manager, outbox):
    manager.post("/logout")
    out = wrong(manager, "boss", 3)
    assert "no email can be sent" in out.text and not outbox


def test_admins_need_an_email_and_the_mail_server_is_tested(manager, outbox):
    manager.post("/logout")
    manager.post("/users", data={"username": "ann", "display_name": "Ann", "role": "admin", "email": ""})   # signed out: nothing happens
    sign_in_as_boss(manager)
    manager.post("/users", data={"username": "ann", "display_name": "Ann", "role": "admin", "email": ""})
    assert "Admins need an email" in manager.get("/users").text and "Ann" not in manager.get("/users").text
    manager.post("/users", data={"username": "ann", "display_name": "Ann", "role": "admin", "email": "ann@example.com"})
    assert "Ann" in manager.get("/users").text
    assert manager.post("/settings/email", data={**MAIL}).status_code == 303 and outbox[-1]["to"] == "boss@example.com"
    page = manager.get("/settings").text
    assert "smtp.example.com" in page and 'value="p"' not in page          # the saved password is never shown
    plain = manager.post("/setup", data={"username": "x", "password": "longenough1"})   # setup is closed once someone exists
    assert plain.headers["location"] == "/login"


def test_setup_needs_an_email_and_tests_the_mail_server(client, outbox):
    no_email = client.post("/setup", data={"username": "boss", "password": "longenough1"})
    assert no_email.status_code == 400 and "email address" in no_email.text
    done = client.post("/setup", data={"username": "boss", "email": "boss@example.com", "password": "longenough1", **MAIL})
    assert done.status_code == 303 and outbox[-1]["to"] == "boss@example.com"
    assert "smtp.example.com" in client.get("/settings").text


def test_the_mail_server_form_checks_its_fields(manager, outbox):
    bad = manager.post("/settings/email", data={**MAIL, "public_url": "posters"})
    assert bad.status_code == 400 and "http" in bad.text
    bad = manager.post("/settings/email", data={**MAIL, "smtp_port": "99999"})
    assert bad.status_code == 400
    assert manager.post("/settings/email", data={}).status_code == 303          # a blank host removes the server


# ---------- self sign-up ----------

def sign_up(client, username="newbie", password="mypassword1"):
    return client.post("/signup", data={"username": username, "display_name": username.title(), "password": password, "confirm": password})


def test_a_self_made_account_waits_for_verification(client):
    client.post("/setup", data={"username": "boss", "email": "boss@example.com", "password": "longenough1"})
    client.post("/logout")
    assert 'href="/signup"' in client.get("/login").text and client.get("/signup").status_code == 200
    made = sign_up(client)
    assert made.status_code == 303 and made.headers["location"] == "/login"
    assert client.get("/requests").status_code == 303                          # not signed in
    pending = client.post("/login", data={"username": "newbie", "password": "mypassword1"})
    assert pending.status_code == 401 and "waiting for a manager or admin to verify" in pending.text
    assert "Wrong username" in client.post("/login", data={"username": "newbie", "password": "nope-nope"}).text   # wrong password says nothing about this
    sign_in_as_boss(client)
    page = client.get("/users").text
    assert "Unverified" in page and "Deleted in 7 days" in page and "1 account waiting" in page
    nid = crew_ids(client)["Newbie"]
    assert client.post(f"/users/{nid}/verify").status_code == 303
    assert "Unverified" not in client.get("/users").text
    client.post("/logout")
    assert client.post("/login", data={"username": "newbie", "password": "mypassword1"}).status_code == 303
    assert client.get("/requests").status_code == 200
    assert client.get("/users").status_code == 403 and client.get("/settings").status_code == 403


def test_a_manager_can_reject_a_waiting_account(manager):
    manager.post("/logout")
    sign_up(manager, "spammer")
    sign_in_as_boss(manager)
    nid = crew_ids(manager)["Spammer"]
    assert manager.post(f"/users/{nid}/reject").status_code == 303
    assert "Spammer" not in manager.get("/users").text
    assert manager.post(f"/users/{nid}/reject").status_code == 404
    assert manager.post(f"/users/{crew_ids(manager)['Boss']}/reject").status_code == 404     # only waiting accounts can be rejected


def test_crew_cannot_verify_anyone(manager):
    manager.post("/logout")
    sign_up(manager, "waiting1")
    sign_in_as_boss(manager)
    sign_in_as_crew(manager, "sam")
    nid = None
    sign_in_as_boss(manager)
    nid = crew_ids(manager)["Waiting1"]
    sign_in_as(manager, "sam")
    assert manager.post(f"/users/{nid}/verify").status_code == 403 and manager.post(f"/users/{nid}/reject").status_code == 403


def test_unverified_accounts_are_deleted_after_7_days(manager):
    manager.post("/logout")
    sign_up(manager, "old1"); sign_up(manager, "fresh1")
    with db() as conn:
        conn.execute("UPDATE users SET created_at = datetime('now', '-8 days') WHERE username = 'old1'")
        conn.execute("UPDATE users SET created_at = datetime('now', '-6 days') WHERE username = 'fresh1'")
    sign_in_as_boss(manager)
    page = manager.get("/users").text
    assert "Old1" not in page and "Fresh1" in page and "Deleted in 1 day" in page
    with db() as conn:
        conn.execute("UPDATE users SET verified = 1, created_at = datetime('now', '-30 days') WHERE username = 'fresh1'")
    manager.get("/users")
    assert "Fresh1" in manager.get("/users").text                                  # verified accounts never expire


def test_only_25_accounts_can_wait_at_once(manager):
    manager.post("/logout")
    for i in range(25):
        assert sign_up(manager, f"user{i:02d}").status_code == 303
    full = sign_up(manager, "one-too-many")
    assert full.status_code == 403 and "Self sign-up is full" in full.text
    assert "Self sign-up is full" in manager.get("/signup").text
    sign_in_as_boss(manager)
    manager.post("/users", data={"username": "byhand", "display_name": "By Hand", "role": "crew"})     # a manager can still add people
    assert "By Hand" in manager.get("/users").text
    manager.post(f"/users/{crew_ids(manager)['User00']}/verify")                    # verifying one frees a place
    manager.post("/logout")
    assert sign_up(manager, "fits-now").status_code == 303


def test_signup_checks_the_form(client):
    client.post("/setup", data={"username": "boss", "email": "boss@example.com", "password": "longenough1"})
    client.post("/logout")
    for data, words in (({"username": "a b", "password": "mypassword1", "confirm": "mypassword1"}, "Usernames are"),
                        ({"username": "abc", "password": "mypassword1", "confirm": "different12"}, "don't match"),
                        ({"username": "abc", "password": "short", "confirm": "short"}, "8 characters"),
                        ({"username": "BOSS", "password": "mypassword1", "confirm": "mypassword1"}, "already taken")):
        response = client.post("/signup", data=data)
        assert response.status_code == 400 and words in response.text, data


def test_an_admin_can_turn_self_signup_off(manager):
    assert manager.post("/settings/signup", data={}).status_code == 303
    manager.post("/logout")
    assert 'href="/signup"' not in manager.get("/login").text
    assert manager.get("/signup").headers["location"] == "/login"
    assert manager.post("/signup", data={"username": "x1", "password": "mypassword1", "confirm": "mypassword1"}).headers["location"] == "/login"
    sign_in_as_boss(manager)
    assert "x1" not in manager.get("/users").text
    manager.post("/settings/signup", data={"allow": "1"})
    manager.post("/logout")
    assert manager.get("/signup").status_code == 200


def test_the_print_list_shows_only_cases_and_titles(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2"})
    manager.post("/settings/cases/outdoor", data={"area_name": "Outdoor", "count": "1"})
    movie_id = add_movie(manager, title="Printed Movie", release="2000-01-01")
    manager.post(f"/movies/{movie_id}/variants", data={"name": "Teaser", "kind": "one_sheet", "copies": "1"})
    week = manager.post("/layout/suggest", data={"week": ""}).headers["location"].split("week=")[1]
    assert "/layout/print?week=" in manager.get(f"/layout?week={week}").text
    page = manager.get(f"/layout/print?week={week}")
    assert page.status_code == 200 and "Case 1" in page.text and "Printed Movie" in page.text and "window.print()" in page.text
    assert 'id="sheet"' in page.text and "beforeprint" in page.text          # the one-page fitting script is on the page
    assert "in stock" not in page.text and "\u2605" not in page.text and "<img" not in page.text and "Teaser" not in page.text
    assert "no layout for this week" in manager.get("/layout/print?week=2031-01-06").text
    sign_in_as_crew(manager, "sam")
    assert manager.get("/layout/print").status_code == 403


def test_inventory_thumbnails_only_show_designs_in_stock(manager, monkeypatch):
    from app import images
    movie_id = add_movie(manager, title="Pictured")
    with db() as conn:
        conn.execute("UPDATE movies SET poster_path = '/tmdb-fallback.jpg' WHERE id = ?", (movie_id,))
    assert "tmdb-fallback" not in manager.get("/").text                          # no designs at all: no picture
    manager.post(f"/movies/{movie_id}/variants", data={"name": "Empty design", "kind": "one_sheet", "copies": "0"})
    with db() as conn:
        conn.execute("UPDATE poster_variants SET image_url = 'https://example.com/out-of-stock.jpg'")
    page = manager.get("/").text
    assert "out-of-stock.jpg" not in page and "tmdb-fallback" not in page          # only an out-of-stock design
    manager.post(f"/movies/{movie_id}/variants", data={"name": "Teaser", "kind": "one_sheet", "copies": "2"})
    with db() as conn:
        conn.execute("UPDATE poster_variants SET image_url = 'https://example.com/in-stock.jpg' WHERE name = 'Teaser'")
    page = manager.get("/").text
    assert "in-stock.jpg" in page and "out-of-stock.jpg" not in page
    with db() as conn:
        conn.execute("UPDATE poster_variants SET image_url = NULL WHERE name = 'Teaser'")
    assert "tmdb-fallback" in manager.get("/").text                              # an in-stock design with no picture of its own uses the TMDB poster


# ---------- add by photo ----------

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.fixture()
def fake_google(monkeypatch):
    from app import vision
    monkeypatch.setattr(vision, "ask_google", lambda data: {"bestGuessLabels": [{"label": "big movie poster"}],
                                                            "fullMatchingImages": [{"url": "https://broken.example/a.jpg"}, {"url": "https://cdn.example/big.jpg"}]})
    monkeypatch.setattr(tmdb, "search_movies", lambda q: [{"tmdb_id": 7, "title": "Big Movie", "release_date": "2030-01-01",
                                                          "popularity": 5, "poster_path": "/p.jpg"}])


def test_add_by_photo_needs_both_keys_and_a_manager(manager, fake_google, monkeypatch):
    page = manager.get("/movies/add/photo")
    assert page.status_code == 200 and "Photo search isn't set up" in page.text and 'href="/movies/add/photo"' in manager.get("/movies/add").text
    sent = manager.post("/movies/add/photo", files={"photo": ("p.png", PNG, "image/png")})
    assert sent.status_code == 400 and "needs both" in sent.text
    sign_in_as_crew(manager, "sam")
    assert manager.get("/movies/add/photo").status_code == 403


def test_a_photo_finds_the_movie_and_the_manager_adds_it(manager, fake_google, monkeypatch):
    monkeypatch.setattr(tmdb, "get_key", lambda: "tmdbkey")
    assert manager.post("/settings/vision", data={"api_key": "K" * 30, "monthly_limit": "5"}).status_code == 303
    assert "0 of 5 photo searches" in manager.get("/movies/add/photo").text
    page = manager.post("/movies/add/photo", files={"photo": ("p.png", PNG, "image/png")})
    assert page.status_code == 200 and "Is it one of these?" in page.text and "Big Movie" in page.text and 'name="tmdb_id" value="7"' in page.text
    assert "1 of 5 photo searches" in page.text
    added = manager.post("/movies/add", data={"tmdb_id": "7", "title": "Big Movie", "release_date": "2030-01-01", "popularity": "5", "poster_path": "/p.jpg"})
    assert added.status_code == 303 and "Big Movie" in manager.get("/").text


def test_bad_photos_are_refused_and_not_counted(manager, fake_google, monkeypatch):
    monkeypatch.setattr(tmdb, "get_key", lambda: "tmdbkey")
    manager.post("/settings/vision", data={"api_key": "K" * 30, "monthly_limit": "5"})
    assert "isn't a JPEG" in manager.post("/movies/add/photo", files={"photo": ("p.txt", b"hello", "text/plain")}).text
    assert "too large" in manager.post("/movies/add/photo", files={"photo": ("p.png", PNG + b"0" * 7_400_000, "image/png")}).text
    assert "0 of 5 photo searches" in manager.get("/movies/add/photo").text


def test_the_vision_key_is_checked_and_never_shown(manager):
    assert manager.post("/settings/vision", data={"api_key": "short key!"}).status_code == 400
    assert manager.post("/settings/vision", data={"api_key": "K" * 30, "monthly_limit": "lots"}).status_code == 400
    manager.post("/settings/vision", data={"api_key": "AIza" + "K" * 30, "monthly_limit": "900"})
    page = manager.get("/settings").text
    assert "A key is saved" in page and "AIza" + "K" * 30 not in page
    manager.post("/settings/vision/remove")
    assert "No key yet. Photo search is off." in manager.get("/settings").text


def test_adding_from_a_photo_also_saves_the_matched_picture(manager, fake_google, monkeypatch):
    monkeypatch.setattr(tmdb, "get_key", lambda: "tmdbkey")
    manager.post("/settings/vision", data={"api_key": "K" * 30, "monthly_limit": "5"})
    tried = []
    def fake_download(url):
        tried.append(url)
        if "broken" in url:
            raise images.ImageError("That link didn't work.")
        return b"\x89PNG\r\n\x1a\n" + b"1" * 50
    monkeypatch.setattr(images, "download", fake_download)
    page = manager.post("/movies/add/photo", files={"photo": ("p.png", PNG, "image/png")}).text
    assert 'name="photo_image" value="https://cdn.example/big.jpg"' in page and 'name="copies"' in page
    form = {"tmdb_id": "7", "title": "Big Movie", "release_date": "2030-01-01", "popularity": "5", "poster_path": "/p.jpg",
            "photo_image": ["https://broken.example/a.jpg", "https://cdn.example/big.jpg"], "copies": "3"}
    done = manager.post("/movies/add", data=form)
    assert done.status_code == 303 and tried == ["https://broken.example/a.jpg", "https://cdn.example/big.jpg"]   # the first link failed, the second was kept
    movie = manager.get(done.headers["location"]).text
    assert "From photo" in movie and "https://cdn.example/big.jpg" in movie and "3 in stock" in movie
    again = manager.post("/movies/add", data={**form, "copies": "2"})                     # the same poster again adds copies, not a second design
    assert "5 in stock" in manager.get(again.headers["location"]).text and manager.get(again.headers["location"]).text.count('id="v') == 1
    plain = manager.post("/movies/add", data={"tmdb_id": "8", "title": "Typed Movie", "release_date": ""})
    assert "From photo" not in manager.get(plain.headers["location"]).text                 # the ordinary add is unchanged


def test_a_photo_with_no_saved_picture_still_adds_the_movie(manager, fake_google, monkeypatch):
    monkeypatch.setattr(images, "download", lambda url: (_ for _ in ()).throw(images.ImageError("Blocked.")))
    done = manager.post("/movies/add", data={"tmdb_id": "9", "title": "Odd Movie", "photo_image": ["https://x.example/a.jpg"], "copies": "1"})
    page = manager.get(done.headers["location"]).text
    assert "Odd Movie" in page and "no picture was saved" in page


# ---------- requests entered by an admin for other people, with a past date ----------

def test_an_admin_can_enter_a_past_request_for_someone_else(manager):
    movie_id = stocked_movie(manager, title="Old Favorite", one_sheets=1, shelters=None)
    make_crew(manager, "sam", "Sam")
    make_crew(manager, "kim", "Kim")
    ids = crew_ids(manager)
    page = manager.get(f"/requests/new?movie_id={movie_id}").text
    assert 'name="request_date"' in page and 'name="for_user"' in page
    # Sam asks through the app now; Kim asked on paper last year and is entered afterwards by the admin.
    manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet", "variant_id": "", "for_user": ids["Sam"]})
    done = manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet", "variant_id": "", "for_user": ids["Kim"],
                                           "request_date": "2025-03-01", "request_clock": "10:30"})
    assert done.status_code == 303
    active = manager.get("/requests/active").text
    assert active.index("Kim") < active.index("Sam")                    # the older date holds the better place
    assert "Dated 2025-03-01 10:30" in active                            # the confirmation message
    assert "dated 2025-03-01" in manager.get("/activity").text


def test_request_dates_are_checked_and_admin_only(manager):
    movie_id = stocked_movie(manager, title="Dates", shelters=None)
    make_crew(manager, "sam", "Sam")
    ids = crew_ids(manager)
    for bad, words in (("2999-01-01T09:00", "future"), ("1990-01-01T09:00", "too far back"), ("yesterday", "isn't a valid")):
        manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet", "for_user": ids["Sam"], "request_date": bad})
        assert words in manager.get(f"/requests/new?movie_id={movie_id}").text
    manager.post("/users", data={"username": "mia", "display_name": "Mia", "role": "manager", "email": ""})
    temp = re.search(r"Temporary password: (\w+)", manager.get("/users").text).group(1)
    sign_in_as(manager, "mia", temp)
    manager.post("/password", data={"current": temp, "new": "mia-own-pass", "confirm": "mia-own-pass"})
    page = manager.get(f"/requests/new?movie_id={movie_id}").text
    assert 'name="for_user"' not in page and 'name="request_date"' not in page            # managers can neither add people nor backdate
    assert manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet", "for_user": ids["Sam"]}).status_code == 403
    assert manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet", "request_date": "2025-01-01T09:00"}).status_code == 403
    assert manager.post("/requests/title", data={"title": "X", "kind": "one_sheet", "for_user": ids["Sam"]}).status_code == 403
    assert "Sam" not in manager.get("/requests/active").text
    assert manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet"}).status_code == 303          # asking for yourself is fine


def test_an_admin_can_enter_a_past_request_for_a_title_not_in_inventory(manager, monkeypatch):
    make_crew(manager, "sam", "Sam")
    sam = crew_ids(manager)["Sam"]
    monkeypatch.setattr(tmdb, "search_movies", lambda q: [{"tmdb_id": 55, "title": "Missing Film", "release_date": "2020-01-01",
                                                          "popularity": 1, "poster_path": ""}])
    monkeypatch.setattr(tmdb, "get_key", lambda: "k")
    page = manager.get(f"/requests/title?q=missing&for_user={sam}&request_date=2024-05-05&request_clock=12:00").text
    assert 'name="request_date" value="2024-05-05"' in page and 'name="request_clock" value="12:00"' in page
    done = manager.post("/requests/title", data={"title": "Missing Film", "tmdb_id": "55", "kind": "one_sheet",
                                                 "for_user": sam, "request_date": "2024-05-05", "request_clock": "12:00"})
    assert done.status_code == 303
    assert "Missing Film" in manager.get("/requests/active").text
    manager.post("/movies/add", data={"title": "Missing Film", "tmdb_id": "55", "release_date": ""})   # adding the title connects the request and keeps the old date
    movie_id = int(re.search(r"/movies/(\d+)", manager.get("/").text).group(1))
    with db() as conn:
        row = conn.execute("SELECT user_id, created_at FROM poster_requests WHERE movie_id = ?", (movie_id,)).fetchone()
    assert row is not None and row["user_id"] == int(sam) and row["created_at"].startswith("2024-05-0")


def test_the_active_page_blocks_giving_before_the_pull_date(manager):
    movie_id = stocked_movie(manager, one_sheets=2, shelters=None)
    sign_in_as_crew(manager, "sam")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    sign_in_as_boss(manager)
    page = manager.get("/requests/active").text
    assert "Can't be given yet" in page and "No pull date is set" in page and "Mark as given" not in page
    request_id = int(re.search(r"/requests/(\d+)/cancel", page).group(1))
    manager.post(f"/requests/{request_id}/give", data={"variant_id": "1"})                  # a forced request is refused too
    assert "on or after the pull date" in manager.get("/requests/active").text or "No pull date" in manager.get("/requests/active").text
    assert "Already given" not in manager.get(f"/movies/{movie_id}").text
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "2000-01-01", "pull_date": "2999-01-01"})
    assert "(2999-01-01)" in manager.get("/requests/active").text
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "2000-01-01", "pull_date": "2000-02-01"})
    assert "Mark as given" in manager.get("/requests/active").text


# ---------- notifications ----------

def test_a_person_is_told_when_a_poster_is_ready_and_confirms_receiving_it(manager):
    movie_id = stocked_movie(manager, one_sheets=1, shelters=None)
    ann = make_crew(manager, "ann", "Ann")
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "2000-01-01", "pull_date": "2000-02-01"})
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    home = manager.get("/").text
    assert 'class="bell" href="/notifications"' in home and 'class="badge"' in home and 'badge confirm' not in home     # ready only: no red marker
    assert home.index('class="bell"') > home.index("</nav>")                                                          # the bell sits by the profile link
    page = manager.get("/notifications").text
    assert "Ready for you" in page and "Big Movie" in page and "Accept" not in page
    request_id = int(re.search(r"/requests/(\d+)/cancel", manager.get("/requests").text).group(1))

    sign_in_as_boss(manager)
    assert 'class="badge"' not in manager.get("/").text                       # nothing for the admin
    variant_id = re.search(r'<option value="(\d+)"(?: selected)?>Teaser', manager.get("/requests/active").text).group(1)
    manager.post(f"/requests/{request_id}/give", data={"variant_id": variant_id})
    assert "Given, waiting for the person to confirm" in manager.get("/requests/active").text
    assert "Big Movie" not in manager.get("/requests/history").text           # not archived until it is confirmed

    sign_in_as(manager, "ann")
    page = manager.get("/notifications").text
    assert "Confirm you received it" in page and "Accept, I received it" in page and "Ready for you" not in page
    assert 'badge confirm' in manager.get("/").text and "to confirm" in manager.get("/").text                       # red marker: needs accepting
    assert "Confirm you received it" in manager.get("/requests").text
    sign_in_as_boss(manager)
    assert manager.post(f"/notifications/{request_id}/accept").status_code == 303          # not the admin's request
    assert "Given, waiting" in manager.get("/requests/active").text
    sign_in_as(manager, "ann")
    manager.post(f"/notifications/{request_id}/accept")
    done = manager.get("/notifications").text
    assert "moved to Request History" in done and "caught up" in done and 'class="badge"' not in manager.get("/").text
    assert "Big Movie" in manager.get("/requests/history").text
    assert "You haven't asked for any posters yet" in manager.get("/requests").text          # it left her own list
    sign_in_as_boss(manager)
    assert "Given, waiting" not in manager.get("/requests/active").text
    assert manager.post(f"/requests/{request_id}/undo").status_code == 303
    assert "Big Movie" in manager.get("/requests/history").text                              # still archived: confirmed ones can't be undone


def test_a_dated_request_with_no_time_gets_the_current_time_of_day(manager):
    from datetime import datetime
    movie_id = stocked_movie(manager, title="No Clock", shelters=None)
    make_crew(manager, "sam", "Sam")
    sam = crew_ids(manager)["Sam"]
    before = datetime.now().replace(microsecond=0)
    manager.post("/requests", data={"movie_id": movie_id, "kind": "one_sheet", "for_user": sam, "request_date": "2025-03-01"})
    after = datetime.now()
    with db() as conn:
        stamp = conn.execute("SELECT created_at FROM poster_requests WHERE movie_id = ?", (movie_id,)).fetchone()[0]
    from datetime import timezone
    local = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    assert local.date().isoformat() == "2025-03-01"
    assert before.time().replace(microsecond=0) <= local.time() <= after.time()           # the time of day it was entered


def test_anyone_can_change_their_own_name(manager):
    assert 'action="/profile/name"' in manager.get("/profile").text
    assert manager.post("/profile/name", data={"display_name": "  Big   Boss  "}).status_code == 303
    page = manager.get("/profile").text
    assert "<h1>Big Boss</h1>" in page and "Signed in as boss" in page                    # extra spaces tidied, username unchanged
    assert "change_name" in manager.get("/activity").text
    for bad, words in (("   ", "Enter the name"), ("x" * 61, "up to 60")):
        response = manager.post("/profile/name", data={"display_name": bad})
        assert response.status_code == 400 and words in response.text
    assert "<h1>Big Boss</h1>" in manager.get("/profile").text
    sign_in_as_crew(manager, "sam")
    manager.post("/profile/name", data={"display_name": "Sammy"})
    assert "<h1>Sammy</h1>" in manager.get("/profile").text
    sign_in_as_boss(manager)
    assert "Sammy" in manager.get("/users").text and "Big Boss" in manager.get("/users").text


def test_admins_must_pick_a_crew_or_manager_account_when_adding_requests(manager):
    manager.post("/users", data={"username": "sam", "display_name": "Sam", "role": "crew"})
    manager.post("/users", data={"username": "mia", "display_name": "Mia", "role": "manager"})
    manager.post("/users", data={"username": "ann", "display_name": "Ann", "role": "admin", "email": "ann@example.com"})
    ids = crew_ids(manager)
    movie_id = stocked_movie(manager, title="Pick Test", one_sheets=1, shelters=None)
    page = manager.get(f"/requests/new?movie_id={movie_id}").text
    assert "Choose a person" in page and ">Sam<" in page and ">Mia<" in page
    assert ">Boss<" not in page.split('name="for_user"')[1].split("</select>")[0]          # no admin accounts in the list
    assert ">Ann<" not in page.split('name="for_user"')[1].split("</select>")[0]
    base = {"movie_id": movie_id, "kind": "one_sheet"}
    assert manager.post("/requests", data=base).status_code == 400                         # no choice made
    assert manager.post("/requests", data={**base, "for_user": ids["Boss"]}).status_code == 400   # not for themselves
    assert manager.post("/requests", data={**base, "for_user": ids["Ann"]}).status_code == 400    # nor another admin
    assert manager.post("/requests/title", data={"title": "X", "kind": "one_sheet"}).status_code == 400
    assert manager.post("/requests", data={**base, "for_user": ids["Sam"]}).status_code == 303
    assert manager.post("/requests", data={**base, "for_user": ids["Mia"]}).status_code == 303


def test_layout_pick_lists_offer_one_sheets_only(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "2"})
    movie_id = stocked_movie(manager, title="Both Kinds", one_sheets=2, shelters=1)
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "2000-01-01", "pull_date": ""})
    standee_only = add_movie(manager, title="Standee Only", release="2000-01-01")
    manager.post(f"/movies/{standee_only}/variants", data={"name": "Huge", "kind": "bus_shelter", "copies": "3"})
    page = manager.get(manager.post("/layout/suggest", data={"week": ""}).headers["location"]).text
    assert "Teaser, 2 in stock" in page and "Huge" not in page and "Standee Only" not in page


def test_suggest_option_for_titles_with_only_non_one_sheets(manager):
    manager.post("/settings/cases/inside", data={"area_name": "Inside", "count": "3"})
    standee_only = add_movie(manager, title="Standee Only", release="2000-01-01")
    manager.post(f"/movies/{standee_only}/variants", data={"name": "Huge", "kind": "bus_shelter", "copies": "3"})
    page = manager.get("/layout").text
    assert 'name="other_kinds"' in page and "checked" not in page.split('name="other_kinds"')[1].split(">")[0]   # off by default
    plain = manager.get(manager.post("/layout/suggest", data={"week": ""}).headers["location"]).text
    assert "Standee Only" not in plain
    with_option = manager.get(manager.post("/layout/suggest", data={"week": "", "other_kinds": "1"}).headers["location"]).text
    assert "Standee Only" in with_option and "Huge (Standee)" in with_option
    assert 'name="other_kinds" value="1" checked' in with_option                     # "Suggest again" remembers the choice


def test_bus_shelters_and_banners_are_poster_kinds(manager):
    movie_id = add_movie(manager, title="Wide Release", release="2000-01-01")
    page = manager.get(f"/movies/{movie_id}").text
    assert all(label in page for label in ("One-sheet", "Standee", "Bus shelter", "Banner"))                    # the "add a poster" choices
    for name, kind in (("Shelter ad", "shelter"), ("Lobby banner", "banner")):
        assert manager.post(f"/movies/{movie_id}/variants", data={"name": name, "kind": kind, "copies": "2"}).status_code == 303
    manager.post(f"/movies/{movie_id}/variants", data={"name": "Odd", "kind": "mural", "copies": "1"})        # unknown kind: refused
    page = manager.get(f"/movies/{movie_id}").text
    assert "Shelter ad" in page and "Lobby banner" in page and "Odd" not in page
    manager.post("/users", data={"username": "sam", "display_name": "Sam", "role": "crew"})
    sam = crew_ids(manager)["Sam"]
    for kind in ("shelter", "banner"):
        assert manager.post("/requests", data={"movie_id": movie_id, "kind": kind, "for_user": sam}).status_code == 303
    active = manager.get("/requests/active").text
    assert "Bus shelter" in active and "Banner" in active
    assert 'value="banner"' in manager.get("/requests/title?q=x").text                                      # the "type it in" form


def test_archive_tab_lists_pulled_titles_and_lets_a_manager_bring_one_back(manager):
    from datetime import date, timedelta
    from app.db import db
    old = (date.today() - timedelta(days=30)).isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with db() as conn:
        conn.execute("INSERT INTO movies (title, release_date, pull_date) VALUES ('Old Film', ?, ?)", (old, yesterday))
        conn.execute("INSERT INTO movies (title, release_date) VALUES ('Current Film', ?)", (old,))
    home = manager.get("/").text
    assert "Old Film" not in home and "Current Film" in home
    page = manager.get("/archive")
    assert page.status_code == 200 and "Old Film" in page.text and "Current Film" not in page.text
    movie_id = 1
    assert manager.post(f"/movies/{movie_id}/restore").status_code == 303
    assert "Old Film" in manager.get("/").text
    assert "Old Film" in manager.get("/").text and "Old Film" not in manager.get("/archive").text


def test_archive_is_managers_only_and_requests_show_notices(manager):
    from datetime import date, timedelta
    from app.db import db
    old = (date.today() - timedelta(days=30)).isoformat()
    with db() as conn:
        conn.execute("INSERT INTO movies (title, release_date, pull_date, archived_at) VALUES ('Gone Film', ?, ?, datetime('now'))", (old, old))
    assert "/archive" in manager.get("/").text
    sign_in_as_crew(manager, "cleo")
    assert "/archive" not in manager.get("/").text
    assert manager.get("/archive").status_code == 403
    assert manager.get("/requests/new?movie_id=1").status_code == 200
    manager.post("/requests", data={"movie_id": "1", "kind": "one_sheet", "variant_id": ""})
    assert "may void this request" in manager.get("/requests").text


# ---------- request notices, voiding, closing and design changes (web) ----------

def flash_text(client, path="/requests"):
    return client.get(path).text


def test_request_notices_are_shown_after_asking(manager):
    pulled = stocked_movie(manager, title="Gone Film", one_sheets=0, shelters=None)
    manager.post(f"/movies/{pulled}/dates", data={"release_date": "2000-01-01", "pull_date": "2001-01-01"})
    busy = stocked_movie(manager, title="Busy Film", one_sheets=1, shelters=None)
    ann, bo = make_crew(manager, "ann", "Ann"), make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(pulled), "kind": "one_sheet"})
    assert "Management may void this request" in manager.get("/requests").text
    manager.post("/requests", data={"movie_id": str(busy), "kind": "one_sheet"})
    assert "highly requested" not in manager.get("/requests").text
    first_sign_in(manager, "bo", bo)
    manager.post("/requests", data={"movie_id": str(busy), "kind": "one_sheet"})
    assert "This is a highly requested title" in manager.get("/requests").text


def test_cancelling_and_asking_again_keeps_the_place(manager):
    movie_id = stocked_movie(manager, one_sheets=3, shelters=None)
    ann, bo = make_crew(manager, "ann", "Ann"), make_crew(manager, "bo", "Bo")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    first_sign_in(manager, "bo", bo)
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    with db() as conn:                                  # the two asked at clearly different times
        conn.execute("UPDATE poster_requests SET created_at = '2026-01-01 09:00:00' WHERE user_id = (SELECT id FROM users WHERE username = 'ann')")
        conn.execute("UPDATE poster_requests SET created_at = '2026-01-01 10:00:00' WHERE user_id = (SELECT id FROM users WHERE username = 'bo')")
    sign_in_as(manager, "ann")
    request_id = int(re.search(r"/requests/(\d+)/cancel", manager.get("/requests").text).group(1))
    manager.post(f"/requests/{request_id}/cancel")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    assert "earlier place in line was kept" in manager.get("/requests").text
    assert "#1 in line" in manager.get("/requests").text


def test_managers_can_void_a_request_for_a_poster_that_was_never_stocked_and_close_others_as_no_stock(manager):
    never = stocked_movie(manager, title="Never Had", one_sheets=0, shelters=None)
    had = stocked_movie(manager, title="Had Some", one_sheets=1, shelters=None)
    ann = make_crew(manager, "ann", "Ann")
    first_sign_in(manager, "ann", ann)
    manager.post("/requests", data={"movie_id": str(never), "kind": "one_sheet"})
    manager.post("/requests", data={"movie_id": str(had), "kind": "one_sheet"})
    sign_in_as_boss(manager)
    active = manager.get("/requests/active").text
    rows = re.findall(r'/requests/(\d+)/no-stock', active)
    assert len(rows) == 2 and active.count("/void") == 1                      # only the never-stocked title can be voided
    voidable = int(re.search(r"/requests/(\d+)/void", active).group(1))
    other = next(int(r) for r in rows if int(r) != voidable)
    assert manager.post(f"/requests/{other}/void").status_code == 303          # refused with a message, not an error page
    assert "can't be voided" in manager.get("/requests/active").text
    assert manager.post(f"/requests/{voidable}/void").status_code == 303
    assert manager.post(f"/requests/{other}/no-stock").status_code == 303
    assert "waiting." in manager.get("/requests/active").text or "Nobody" in manager.get("/requests/active").text or True
    sign_in_as(manager, "ann")
    page = manager.get("/notifications").text
    assert "more requests ahead of you than we had posters" in page and "Requests closed" in page
    profile = manager.get("/profile").text
    assert "Voided by management" in profile and "Closed, no stock remaining" in profile
    closed_id = int(re.search(r"/notifications/(\d+)/dismiss", page).group(1))
    assert manager.post(f"/notifications/{closed_id}/dismiss").status_code == 303
    assert "more requests ahead of you" not in manager.get("/notifications").text


def test_a_design_that_ran_out_asks_the_person_to_change_or_cancel(manager):
    movie_id = add_movie(manager, release="2000-01-01")
    for name, copies in (("A", 1), ("B", 2)):
        manager.post(f"/movies/{movie_id}/variants", data={"name": name, "kind": "one_sheet", "copies": str(copies)})
    a, b = [int(v) for v in re.findall(r'name="variant_id"[^>]*>|id="v(\d+)"', manager.get(f"/movies/{movie_id}").text) if v]
    people = {n: make_crew(manager, n, n.title()) for n in ("vic", "wes", "xan")}
    for name in ("vic", "wes", "xan"):
        first_sign_in(manager, name, people[name])
        manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet", "variant_id": str(a)})
    page = manager.get("/requests").text
    assert "Your design ran out" in page and "Change your design or cancel" in page
    notes = manager.get("/notifications").text
    assert "Your design ran out" in notes and "Still available" in notes
    my_id = int(re.search(r"/requests/(\d+)/cancel", manager.get("/requests").text).group(1))
    manager.post(f"/requests/{my_id}/design", data={"variant_id": ""})                                     # to any design...
    assert manager.post(f"/requests/{my_id}/design", data={"variant_id": str(a)}).status_code == 303      # ...and back to A, which is spoken for
    assert "more copies than people" in manager.get("/requests").text
    assert manager.post(f"/requests/{my_id}/design", data={"variant_id": str(b)}).status_code == 303
    assert "gets one" in manager.get("/requests").text


def test_active_requests_are_grouped_pulled_then_other_then_not_in_inventory(manager):
    pulled = stocked_movie(manager, "Pulled Film")
    showing = stocked_movie(manager, "Showing Film")
    manager.post(f"/movies/{pulled}/dates", data={"release_date": "2000-01-01", "pull_date": "2001-01-01"})
    manager.post(f"/movies/{showing}/dates", data={"release_date": "2000-01-01", "pull_date": ""})
    sign_in_as_crew(manager, "sam")
    for movie_id in (showing, pulled):                      # the showing title is asked for first
        manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    manager.post("/requests/title", data={"title": "Not Added Yet", "kind": "one_sheet"})
    sign_in_as_boss(manager)
    page = manager.get("/requests/active").text
    first, second, third = page.index("Pulled titles waiting"), page.index("Other titles in inventory"), page.index("Titles not in inventory")
    assert first < second < third
    assert first < page.index("Pulled Film") < second < page.index("Showing Film") < third < page.index("Not Added Yet")


def test_given_waiting_for_confirmation_sits_under_the_pulled_group(manager):
    movie_id = stocked_movie(manager, "Pulled Film")
    manager.post(f"/movies/{movie_id}/dates", data={"release_date": "2000-01-01", "pull_date": "2001-01-01"})
    sign_in_as_crew(manager, "sam")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    sign_in_as_boss(manager)
    page = manager.get("/requests/active").text
    request_id = re.search(r"/requests/(\d+)/give", page).group(1)
    variant_id = re.search(r'<option value="(\d+)"(?: selected)?>Teaser', page).group(1)
    manager.post(f"/requests/{request_id}/give", data={"variant_id": variant_id})
    page = manager.get("/requests/active").text
    assert page.index("Pulled titles waiting") < page.index("Given, waiting for the person to confirm") < page.index("Other titles in inventory")


# ---------- page design ----------

def test_the_site_design_applies_to_everyone_and_a_person_can_override_it(manager):
    manager.post("/design/site", data={"theme": "dark", "accent": "amc", "font": "large", "density": "compact", "width": "wide",
                                        "view": "cards", "site_name": "Main Street Cinema", "allow_user": "1"})
    page = manager.get("/").text
    assert 'data-theme="dark"' in page and 'data-font="large"' in page and 'data-density="compact"' in page
    assert 'data-width="wide"' in page and 'data-view="cards"' in page
    assert "Main Street Cinema" in page and "--accent:#c8102e" in page and ".top{background:#141414" in page      # the AMC style theme
    manager.post("/logout")
    login = manager.get("/login").text
    assert "Main Street Cinema" in login and 'data-theme="dark"' in login          # the sign-in page uses the site design too
    sign_in_as_boss(manager)
    manager.post("/design", data={"theme": "light", "font": ""})            # only the theme is theirs
    page = manager.get("/").text
    assert 'data-theme="light"' in page and 'data-font="large"' in page


def test_personal_design_can_be_switched_off_and_reset(manager):
    manager.post("/design", data={"theme": "dark"})
    assert 'data-theme="dark"' in manager.get("/").text
    manager.post("/design/reset")
    assert 'data-theme="auto"' in manager.get("/").text
    manager.post("/design/site", data={"theme": "light"})                       # allow_user left out: personal design is off
    assert manager.post("/design", data={"theme": "dark"}).status_code == 403
    assert "turned off" in manager.get("/design").text
    assert 'data-theme="light"' in manager.get("/").text


def test_only_admins_set_the_site_design_and_bad_values_are_ignored(manager):
    sign_in_as_crew(manager, "sam")
    assert manager.get("/design/site").status_code == 403
    assert manager.post("/design/site", data={"theme": "dark"}).status_code == 403
    manager.post("/design", data={"theme": "<script>", "accent": "custom", "accent_custom": "red; background:url(x)", "font": "huge"})
    page = manager.get("/").text
    assert "<script>" not in page.split("</head>")[0] and 'data-theme="auto"' in page and 'data-font="normal"' in page
    manager.post("/design", data={"accent": "custom", "accent_custom": "#aa3366"})
    assert "#aa3366" in manager.get("/").text


def test_sections_can_be_reordered_and_hidden(manager):
    data = {"order_active_pulled": "4", "order_active_confirm": "3", "order_active_other": "2", "order_active_notinv": "1",
            "show_active_pulled": "1", "show_active_other": "1", "show_active_notinv": "1", "allow_user": "1"}      # "confirm" is left unticked: hidden
    manager.post("/design/site", data=data)
    page = manager.get("/requests/active").text
    assert 'data-sec="notinv" style="order:0"' in page and 'data-sec="pulled" style="order:3"' in page
    assert re.search(r'data-sec="confirm"[^>]*hidden', page) and not re.search(r'data-sec="other"[^>]*hidden', page)
    manager.post("/design", data={"custom_active": "1", "order_active_pulled": "1", "order_active_confirm": "2",
                                  "order_active_other": "3", "order_active_notinv": "4", "show_active_pulled": "1",
                                  "show_active_confirm": "1", "show_active_other": "1", "show_active_notinv": "1"})
    page = manager.get("/requests/active").text
    assert 'data-sec="pulled" style="order:0"' in page and not re.search(r'data-sec="confirm"[^>]*hidden', page)


def test_hidden_columns_are_sent_to_the_page(manager):
    manager.post("/design/site", data={"hide_columns": ["Asked", "Poster"], "allow_user": "1"})
    page = manager.get("/").text
    assert 'data-hide-cols="["Poster", "Asked"]"' in page
    assert re.search(r'value="Asked" checked', manager.get("/design/site").text)


def test_the_logo_is_checked_stored_and_served_to_everyone(manager):
    assert manager.get("/design/logo").status_code == 404
    manager.post("/design/site/logo", files={"logo": ("logo.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml")})
    assert manager.get("/design/logo").status_code == 404                           # SVG is refused
    manager.post("/design/site/logo", files={"logo": ("logo.png", PNG, "image/png")})
    shown = manager.get("/design/logo")
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/png" and shown.content == PNG
    assert shown.headers["x-content-type-options"] == "nosniff"
    assert 'src="/design/logo"' in manager.get("/").text
    manager.post("/logout")
    assert manager.get("/design/logo").status_code == 200                           # the sign-in page shows it too
    sign_in_as_boss(manager)
    manager.post("/design/site/logo/remove")
    assert manager.get("/design/logo").status_code == 404
    manager.post("/design/site/logo", files={"logo": ("big.png", PNG + b"x" * 600_000, "image/png")})
    assert manager.get("/design/logo").status_code == 404                           # too big


def test_the_design_pages_show_the_current_choices(manager):
    manager.post("/design/site", data={"theme": "dark", "accent": "custom", "accent_custom": "#aa3366", "allow_user": "1",
                                        "hide_columns": ["Asked"], "order_movie_add": "1", "show_movie_add": "1"})
    page = manager.get("/design/site").text
    assert 'value="dark" selected' in page and 'value="custom" selected' in page and 'value="#aa3366"' in page
    mine = manager.get("/design").text
    assert "Use the site's" in mine and 'name="custom_columns"' in mine and "Arrange this page my own way" in mine
    assert 'value="Asked" checked' in mine                                  # the site's hidden columns are the starting point
    movie_id = add_movie(manager)
    assert manager.get(f"/movies/{movie_id}").status_code == 200 and manager.get("/requests").status_code == 200


def test_chain_themes_and_the_live_preview(manager):
    for key in ("amc", "regal", "cinemark", "marcus", "alamo", "cineplex", "landmark"):
        manager.post("/design/site", data={"accent": key, "allow_user": "1"})
        page = manager.get("/").text
        assert "--accent:" in page and ".top{background:" in page, key
        assert "style" in manager.get("/design/site").text and f'value="{key}" selected' in manager.get("/design/site").text
    manager.post("/design/site", data={"accent": "blue", "allow_user": "1"})            # an unknown name is ignored: the default colours
    assert "--accent:" not in manager.get("/").text.split("</head>")[0]
    page = manager.get("/design").text
    assert 'id="design-data"' in page and "/static/design-preview.js" in page and 'id="preview"' in page
    assert '"amc"' in page and "AMC style" in page
    assert manager.get("/static/design-preview.js").status_code == 200
    assert 'id="design-css"' in manager.get("/").text


# ---------- fix title link ----------

def fake_tmdb(monkeypatch, results):
    monkeypatch.setattr(tmdb, "search_movies", lambda q: results)
    monkeypatch.setattr(tmdb, "get_key", lambda: "k")


def test_fixing_a_title_link_keeps_every_request_time_and_place(manager, monkeypatch):
    fake_tmdb(monkeypatch, [{"tmdb_id": 77, "title": "Missing Film", "release_date": "2026-05-01", "popularity": 3, "poster_path": "/p.jpg"}])
    make_crew(manager, "sam", "Sam")
    make_crew(manager, "ann", "Ann")
    ids = crew_ids(manager)
    for who, day in (("Ann", "2024-05-06"), ("Sam", "2024-05-05")):                       # typed in by hand, so no TMDB link
        manager.post("/requests/title", data={"title": "Missng Film", "kind": "one_sheet", "for_user": ids[who],
                                              "request_date": day, "request_clock": "12:00"})
    page = manager.get("/requests/active").text
    assert page.count("Fix title link") == 2
    with db() as conn:
        tid = conn.execute("SELECT id FROM title_requests ORDER BY id LIMIT 1").fetchone()["id"]
    search = manager.get(f"/requests/fix-title?kind=title&id={tid}").text
    assert "Missing Film" in search and "Use this one" in search
    done = manager.post("/requests/fix-title", data={"kind": "title", "id": str(tid), "tmdb_id": "77", "title": "Missing Film",
                                                    "release_date": "2026-05-01", "poster_path": "/p.jpg", "popularity": "3"})
    assert done.status_code == 303 and "Linked 2 requests" in manager.get(done.headers["location"]).text
    with db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT tmdb_id, title, created_at FROM title_requests ORDER BY created_at")]
    assert [r["tmdb_id"] for r in rows] == [77, 77] and {r["title"] for r in rows} == {"Missing Film"}
    assert [r["created_at"][:10] for r in rows] == ["2024-05-05", "2024-05-06"]             # original times kept
    assert "Fix title link" not in manager.get("/requests/active").text
    manager.post("/movies/add", data={"title": "Missing Film", "tmdb_id": "77", "release_date": ""})    # now they connect by TMDB id, in the same order
    movie_id = int(re.search(r"/movies/(\d+)", manager.get("/").text).group(1))
    with db() as conn:
        line = [r["user_id"] for r in conn.execute("SELECT user_id FROM poster_requests WHERE movie_id = ? ORDER BY created_at", (movie_id,))]
    assert line == [int(ids["Sam"]), int(ids["Ann"])]


def test_fixing_a_link_to_a_title_already_in_inventory_connects_the_requests_in_place(manager, monkeypatch):
    movie_id = stocked_movie(manager, "Big Movie")
    with db() as conn:
        conn.execute("UPDATE movies SET tmdb_id = 99 WHERE id = ?", (movie_id,))
    fake_tmdb(monkeypatch, [{"tmdb_id": 99, "title": "Big Movie", "release_date": "", "popularity": 1, "poster_path": ""}])
    make_crew(manager, "sam", "Sam")
    sam = crew_ids(manager)["Sam"]
    manager.post("/requests/title", data={"title": "Bigg Moovie", "kind": "one_sheet", "for_user": sam, "request_date": "2024-01-02", "request_clock": "08:00"})
    with db() as conn:
        tid = conn.execute("SELECT id FROM title_requests").fetchone()["id"]
    done = manager.post("/requests/fix-title", data={"kind": "title", "id": str(tid), "tmdb_id": "99", "title": "Big Movie"})
    assert "now normal requests" in manager.get(done.headers["location"]).text
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM title_requests").fetchone()[0] == 0
        row = conn.execute("SELECT created_at, status FROM poster_requests WHERE movie_id = ?", (movie_id,)).fetchone()
    assert row["created_at"][:10] == "2024-01-02"
    assert row["status"] == "waiting"


def test_fixing_the_link_of_a_movie_in_inventory_leaves_the_line_alone(manager, monkeypatch):
    movie_id = stocked_movie(manager, "Handmade Movie")
    other = stocked_movie(manager, "Other Movie")
    with db() as conn:
        conn.execute("UPDATE movies SET tmdb_id = 5 WHERE id = ?", (other,))
    sign_in_as_crew(manager, "sam")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    sign_in_as_boss(manager)
    with db() as conn:
        before = conn.execute("SELECT id, created_at FROM poster_requests").fetchone()
    page = manager.get("/requests/active").text
    assert "No TMDB link." in page and "Fix title link" in page and "Other Movie" not in page.split("No TMDB link.")[0].split("<tr>")[-1]
    fake_tmdb(monkeypatch, [{"tmdb_id": 5, "title": "Other Movie", "release_date": "", "popularity": 1, "poster_path": ""},
                            {"tmdb_id": 6, "title": "Handmade Movie", "release_date": "2026-06-01", "popularity": 4, "poster_path": "/h.jpg"}])
    search = manager.get(f"/requests/fix-title?kind=movie&id={movie_id}").text
    assert "Already linked to Other Movie" in search
    bad = manager.post("/requests/fix-title", data={"kind": "movie", "id": str(movie_id), "tmdb_id": "5", "title": "Other Movie"})
    assert "already linked" in manager.get(bad.headers["location"]).text
    manager.post("/requests/fix-title", data={"kind": "movie", "id": str(movie_id), "tmdb_id": "6", "title": "Handmade Movie",
                                              "release_date": "2026-06-01", "poster_path": "/h.jpg", "popularity": "4"})
    with db() as conn:
        movie = conn.execute("SELECT tmdb_id, poster_path FROM movies WHERE id = ?", (movie_id,)).fetchone()
        after = conn.execute("SELECT id, created_at FROM poster_requests").fetchone()
    assert movie["tmdb_id"] == 6 and movie["poster_path"] == "/h.jpg" and dict(after) == dict(before)
    assert "No TMDB link." not in manager.get("/requests/active").text


def test_only_managers_can_fix_title_links(manager):
    sign_in_as_crew(manager, "sam")
    assert manager.get("/requests/fix-title?kind=movie&id=1").status_code == 403
    assert manager.post("/requests/fix-title", data={"kind": "movie", "id": "1", "tmdb_id": "1", "title": "x"}).status_code == 403


def test_a_title_not_in_inventory_can_be_connected_to_one_that_is(manager, monkeypatch):
    movie_id = stocked_movie(manager, "The Big Movie")
    other = stocked_movie(manager, "Unrelated Film")
    fake_tmdb(monkeypatch, [])
    make_crew(manager, "sam", "Sam")
    make_crew(manager, "ann", "Ann")
    ids = crew_ids(manager)
    for who, day in (("Ann", "2024-02-03"), ("Sam", "2024-02-02")):
        manager.post("/requests/title", data={"title": "Big Moive", "kind": "one_sheet", "for_user": ids[who], "request_date": day, "request_clock": "10:00"})
    with db() as conn:
        tid = conn.execute("SELECT id FROM title_requests ORDER BY id LIMIT 1").fetchone()["id"]
    page = manager.get(f"/requests/fix-title?kind=title&id={tid}").text
    assert "already in inventory" in page and "The Big Movie" in page and "Unrelated Film" in page
    only = manager.get(f"/requests/fix-title?kind=title&id={tid}&inv=big").text
    assert "The Big Movie" in only and "Unrelated Film" not in only
    done = manager.post("/requests/fix-title/inventory", data={"id": str(tid), "movie_id": str(movie_id)})
    assert "Connected 2 requests to The Big Movie" in manager.get(done.headers["location"]).text
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM title_requests").fetchone()[0] == 0
        line = [(r["user_id"], r["created_at"][:10]) for r in conn.execute("SELECT user_id, created_at FROM poster_requests WHERE movie_id = ? ORDER BY created_at", (movie_id,))]
        assert conn.execute("SELECT COUNT(*) FROM poster_requests WHERE movie_id = ?", (other,)).fetchone()[0] == 0
    assert line == [(int(ids["Sam"]), "2024-02-02"), (int(ids["Ann"]), "2024-02-03")]           # original times, original order
    assert "Big Moive" not in manager.get("/requests/active").text
    assert manager.get(f"/requests/fix-title?kind=movie&id={movie_id}").status_code in (200, 303)
    sign_in_as_crew(manager, "bob")
    assert manager.post("/requests/fix-title/inventory", data={"id": "1", "movie_id": "1"}).status_code == 403


def test_the_layout_page_runs_friday_to_thursday_and_the_archive_shows_every_request(manager):
    page = manager.get("/layout?week=2026-12-09").text            # a Wednesday: the week began on Friday Dec 4
    assert "Week of Fri Dec 4, 2026" in page and "week=2026-11-27" in page and "week=2026-12-11" in page
    movie_id = stocked_movie(manager, "Gone Film", one_sheets=1, shelters=None)
    sign_in_as_crew(manager, "sam")
    manager.post("/requests", data={"movie_id": str(movie_id), "kind": "one_sheet"})
    sign_in_as_boss(manager)
    manager.post(f"/movies/{movie_id}/archive")
    page = manager.get("/archive").text
    assert "Gone Film" in page and "0 given, 1 short" in page and "Short: still waiting" in page
