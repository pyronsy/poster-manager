import http.server
import shutil
import threading
import urllib.request
from contextlib import contextmanager

from app import config, images
from app.db import db, db_path, init_db

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 20
GIF = b"GIF89a" + b"g" * 20
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"w" * 20

ROUTES = {
    "/ok.png": (200, PNG, {}),
    "/moved": (302, b"", {"Location": "/ok.png"}),
    "/loop": (302, b"", {"Location": "/loop"}),
    "/page": (200, b"<html>not a picture</html>", {}),
    "/vector.svg": (200, b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", {}),
    "/big.png": (200, PNG + b"y" * 500, {}),
}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        status, body, headers = ROUTES.get(self.path, (404, b"nope", {}))
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def local_site(allow_private=True):
    """A small web server on this computer, used as the 'other website'. Yields its address."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real_opener = images._opener
    images._opener = urllib.request.build_opener(images._NoRedirect, urllib.request.ProxyHandler({}))
    config.save(allow_private_image_hosts=allow_private)
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        images._opener = real_opener
        server.shutdown()
        server.server_close()


def setup_function(_):
    if config.config_path().exists():
        config.config_path().unlink()
    shutil.rmtree(images.images_dir(), ignore_errors=True)


def refused(url, words):
    try:
        images.download(url)
    except images.ImageError as err:
        assert words in str(err), (url, str(err))
        return
    raise AssertionError(f"{url} was not refused")


def test_private_and_local_addresses_are_refused_by_default():
    for url in ("http://127.0.0.1/x.png", "http://localhost/x.png", "http://10.0.0.5/x.png",
                "http://192.168.1.1/x.png", "http://169.254.169.254/latest/meta-data", "http://[::1]/x.png",
                "http://[::ffff:127.0.0.1]/x.png", "http://0.0.0.0/x.png"):
        refused(url, "private address")


def test_other_ports_and_schemes_are_refused():
    refused("http://example.com:8080/x.png", "standard web ports")
    refused("ftp://example.com/x.png", "http://")
    refused("file:///etc/passwd", "http://")
    refused("http://example.com:notaport/x.png", "port")


def test_pictures_download_and_redirects_are_followed():
    with local_site() as site:
        assert images.download(site + "/ok.png") == PNG
        assert images.download(site + "/moved") == PNG


def test_redirect_loops_errors_and_wrong_types():
    with local_site() as site:
        refused(site + "/loop", "too many redirects")
        refused(site + "/missing.png", "error (404)")
        data = images.download(site + "/page")                  # downloading works; saving checks the type
        try:
            images.store(data)
            raise AssertionError("an html page was saved as a picture")
        except images.ImageError as err:
            assert "isn't a JPEG" in str(err)
        try:
            images.store(images.download(site + "/vector.svg"))
            raise AssertionError("an svg was saved as a picture")
        except images.ImageError:
            pass
    assert not images.images_dir().exists() or list(images.images_dir().iterdir()) == []


def test_size_limit():
    original = images.MAX_BYTES
    images.MAX_BYTES = 100
    try:
        with local_site() as site:
            refused(site + "/big.png", "too large")
    finally:
        images.MAX_BYTES = original


def test_every_redirect_hop_gets_the_safety_check():
    checked = []
    real_check = images._check_url
    images._check_url = lambda url, allow_private: (checked.append(url), real_check(url, allow_private))[1]
    try:
        with local_site() as site:
            images.download(site + "/moved")
    finally:
        images._check_url = real_check
    assert checked == [site + "/moved", site + "/ok.png"]          # the page we asked for, then where it sent us


def test_store_names_pictures_by_content_and_sniffs_the_type():
    first, again = images.store(PNG), images.store(PNG)
    assert first == again and first.endswith(".png") and images.NAME_RE.match(first)
    assert images.store(JPEG).endswith(".jpg") and images.store(GIF).endswith(".gif") and images.store(WEBP).endswith(".webp")
    assert len(list(images.images_dir().iterdir())) == 4


def test_sweep_removes_only_pictures_nothing_uses():
    if db_path().exists():
        db_path().unlink()
    init_db()
    kept, orphan = images.store(PNG), images.store(JPEG)
    (images.images_dir() / "half-written.png.tmp").write_bytes(b"x")
    (images.images_dir() / "notes.txt").write_text("not ours: never deleted")
    with db() as conn:
        conn.execute("INSERT INTO movies (title) VALUES ('M')")
        conn.execute("INSERT INTO poster_variants (movie_id, name, kind, image_file) VALUES (1, 'v', 'one_sheet', ?)", (kept,))
    assert images.sweep() == 2
    assert sorted(path.name for path in images.images_dir().iterdir()) == sorted([kept, "notes.txt"])
    with db() as conn:
        conn.execute("DELETE FROM movies")                      # the variant goes with its movie
    assert images.sweep() == 1
    assert [path.name for path in images.images_dir().iterdir()] == ["notes.txt"]
