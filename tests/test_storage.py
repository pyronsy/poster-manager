import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from app import config, storage

DOCKER_DESKTOP_MOUNTINFO = """\
680 650 0:70 / / rw,relatime - overlay overlay rw,lowerdir=/x
700 680 0:75 /Users/me/poster-data/data /data rw,nosuid,nodev,relatime - virtiofs virtiofs rw
701 680 0:75 /Users/me/poster-data/config /config rw,nosuid,nodev,relatime - virtiofs virtiofs rw
702 680 0:76 / /proc rw,nosuid - proc proc rw
"""


@contextmanager
def pretend(in_container=True, mounted=()):
    """Pretend we are (or aren't) in Docker, and that only the folders in `mounted` are connected to the computer."""
    real = (storage.in_container, os.path.ismount)
    storage.in_container = lambda: in_container
    os.path.ismount = lambda folder: str(folder) in mounted
    storage.reset()
    try:
        yield
    finally:
        storage.in_container, os.path.ismount = real
        storage.reset()


@contextmanager
def folders(config_dir=None):
    """Point the app at fresh temporary folders (settings optionally separate from data)."""
    saved = {key: os.environ.get(key) for key in ("DATA_DIR", "CONFIG_DIR")}
    data = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = data
    if config_dir:
        os.environ["CONFIG_DIR"] = config_dir = tempfile.mkdtemp()
    else:
        os.environ.pop("CONFIG_DIR", None)
    config.reset_cache()
    storage.reset()
    try:
        yield Path(data), (Path(config_dir) if config_dir else Path(data))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        config.reset_cache()
        storage.reset()


def test_mountinfo_shows_where_a_docker_desktop_folder_really_comes_from():
    assert storage.parse_mountinfo(DOCKER_DESKTOP_MOUNTINFO, "/data") == {"fstype": "virtiofs", "root": "/Users/me/poster-data/data"}
    assert storage.parse_mountinfo(DOCKER_DESKTOP_MOUNTINFO, "/config")["root"].endswith("/config")
    assert storage.parse_mountinfo(DOCKER_DESKTOP_MOUNTINFO, "/nowhere") is None


def test_write_problem(tmp_path=None):
    with folders() as (data, _):
        assert storage.write_problem(data) is None
        assert not (data / ".write-test").exists()                 # the test file is cleaned up
        blocker = data / "a-file"
        blocker.write_text("x")
        assert storage.write_problem(blocker / "sub") is not None   # can't make a folder inside a file


def test_no_warning_when_both_folders_are_connected():
    with folders(config_dir=True) as (data, conf):
        with pretend(mounted=(str(data), str(conf))):
            assert storage.warning() is None


def test_warning_names_the_folder_that_is_not_connected():
    with folders(config_dir=True) as (data, conf):
        with pretend(mounted=(str(data),)):                         # the settings folder was never mounted
            message = storage.warning()
            assert "settings folder" in message and str(conf) in message and "volumes:" in message
            assert str(data) not in message
        with pretend(mounted=()):
            assert "settings folder" in storage.warning() and "data folder" in storage.warning()


def test_outside_docker_there_is_nothing_to_warn_about():
    with folders():
        with pretend(in_container=False, mounted=()):
            assert storage.warning() is None


def test_unwritable_folder_is_reported_first():
    with folders() as (data, _):
        (data / "blocker").write_text("x")
        os.environ["DATA_DIR"] = str(data / "blocker" / "inner")   # a folder that can't be created
        storage.reset()
        with pretend(in_container=False):
            assert "can't write" in storage.warning()


def test_startup_log_lines_say_what_is_connected():
    with folders(config_dir=True) as (data, conf):
        with pretend(mounted=(str(data),)):
            text = storage.describe()
            assert f"settings folder {conf} is writable; NOT connected" in text
            assert f"data folder {data} is writable; connected" in text
            assert "config.json not created yet" in text


def test_settings_go_in_the_settings_folder_and_login_key_stays_stable():
    with folders(config_dir=True) as (data, conf):
        config.save(upcoming_days=20)
        assert (conf / "config.json").exists() and not (data / "config.json").exists()
        saved = os.environ.pop("SECRET_KEY", None)
        try:
            first = config.load_secret()
            assert (conf / "secret_key").read_text() == first and config.load_secret() == first
        finally:
            if saved is not None:
                os.environ["SECRET_KEY"] = saved


def test_an_earlier_install_is_moved_over_without_losing_settings():
    with folders() as (data, _):
        config.save(tmdb_api_key="old-key-1234", upcoming_days=25)      # how an earlier version stored it
        (data / "secret_key").write_text("old-secret")
        new_conf = tempfile.mkdtemp()
        os.environ["CONFIG_DIR"] = new_conf                             # now the image adds /config
        config.reset_cache()
        saved = os.environ.pop("SECRET_KEY", None)
        try:
            config.ensure_file()
            assert config.get("tmdb_api_key") == "old-key-1234" and config.get("upcoming_days") == 25
            assert (Path(new_conf) / "config.json").exists()
            assert config.load_secret() == "old-secret" and (Path(new_conf) / "secret_key").read_text() == "old-secret"
        finally:
            if saved is not None:
                os.environ["SECRET_KEY"] = saved


def test_a_failed_save_gives_a_plain_message_and_leaves_the_file_alone():
    with folders() as (data, _):
        config.save(upcoming_days=20)
        real = os.replace
        os.replace = lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "Permission denied"))
        try:
            try:
                config.save(upcoming_days=30)
                raise AssertionError("the failed save was not reported")
            except config.ConfigError as err:
                assert "Couldn't save settings" in str(err) and "Permission denied" in str(err)
        finally:
            os.replace = real
        assert config.get("upcoming_days") == 20
