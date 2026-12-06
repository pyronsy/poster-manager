import json

import pytest

from app import config
from app.db import db, db_path, init_db


def setup_function(_):
    if config.config_path().exists():
        config.config_path().unlink()


def read_file():
    return json.loads(config.config_path().read_text())


def test_defaults_when_there_is_no_file():
    assert config.get("upcoming_days") == 14 and config.get("area_name_inside") == "Inside"
    assert config.get("default_stars") == 3.0 and config.problem() is None


def test_save_writes_a_readable_file_with_every_setting():
    config.save(tmdb_api_key="abc", upcoming_days=21)
    saved = read_file()
    assert saved["tmdb_api_key"] == "abc" and saved["upcoming_days"] == 21
    assert set(config.DEFAULTS) <= set(saved)                    # the whole file is there to edit by hand
    assert config.get("upcoming_days") == 21


def test_hand_edits_are_picked_up_without_restarting():
    config.save(upcoming_days=21)
    edited = read_file()
    edited["upcoming_days"] = 30
    edited["something_extra"] = "kept"
    config.config_path().write_text(json.dumps(edited, indent=4))   # different size, so a new "version" of the file
    assert config.get("upcoming_days") == 30
    config.save(leaving_soon_days=3)
    assert read_file()["something_extra"] == "kept"               # extra keys survive a save


def test_broken_file_falls_back_to_defaults_and_refuses_to_overwrite():
    config.config_path().write_text("{ not valid json")
    assert config.get("upcoming_days") == 14
    assert "couldn't be read" in config.problem()
    with pytest.raises(config.ConfigError):
        config.save(upcoming_days=5)
    assert config.config_path().read_text() == "{ not valid json"   # the person's file is left alone
    config.config_path().unlink()
    assert config.problem() is None


def test_wrong_kind_of_value_falls_back_to_the_default():
    config.config_path().write_text(json.dumps({"upcoming_days": "soon", "default_stars": None}))
    assert config.get("upcoming_days") == 14 and config.get("default_stars") == 3.0


def test_unknown_setting_is_refused():
    with pytest.raises(KeyError):
        config.save(nonsense=1)


def test_tuning_limits():
    assert config.tuning_problem({"upcoming_days": 14, "default_stars": 3.5}) is None
    assert "between 1 and 5" in config.tuning_problem({"default_stars": 6})
    assert "between 1 and 120" in config.tuning_problem({"upcoming_days": 0})


def test_first_start_carries_over_settings_from_older_versions():
    if db_path().exists():
        db_path().unlink()
    init_db()
    with db() as conn:
        conn.execute("INSERT INTO settings (key, value) VALUES ('tmdb_api_key', 'old-key-1234')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('area_name_inside', 'Lobby')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('something_else', 'ignored')")
    config.ensure_file()
    assert config.get("tmdb_api_key") == "old-key-1234" and config.get("area_name_inside") == "Lobby"
    config.save(upcoming_days=20)
    config.ensure_file()                                          # never overwrites an existing file
    assert config.get("upcoming_days") == 20
