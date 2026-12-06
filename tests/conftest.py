import os
import shutil
import tempfile

# Point the app at a throwaway data folder BEFORE the app is imported.
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["SECRET_KEY"] = "test-secret"
os.environ["IN_DOCKER"] = "0"
os.environ.pop("CONFIG_DIR", None)
os.environ.pop("TMDB_API_KEY", None)

import pytest
from fastapi.testclient import TestClient

from app import config, images, storage
from app.db import db_path, init_db
from app.main import app


@pytest.fixture()
def client():
    """A fresh, empty app for every test."""
    if db_path().exists():
        db_path().unlink()
    if config.config_path().exists():
        config.config_path().unlink()
    shutil.rmtree(images.images_dir(), ignore_errors=True)
    storage.reset()
    init_db()
    return TestClient(app, follow_redirects=False)


@pytest.fixture()
def manager(client):
    """A client already signed in as the first manager."""
    client.post("/setup", data={"username": "boss", "display_name": "Boss", "email": "boss@example.com", "password": "longenough1"})
    return client
