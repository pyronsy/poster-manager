"""Pictures of poster designs. The app downloads a copy and keeps it in data/images/.

A copy is kept for as long as some poster variant uses it. When a variant (or its whole movie) is deleted,
or its picture is replaced or removed, `sweep()` deletes any saved picture nothing uses any more.

Because this server fetches addresses that people type in, it is careful:
- only http and https links, and only the standard web ports
- links to private or local addresses (your router, this machine, other devices on your network) are refused,
  unless `allow_private_image_hosts` is switched on in config.json
- the download must be a real JPEG, PNG, GIF or WebP picture, at most 8 MB (SVG is refused, since it can carry scripts)
"""
import hashlib
import ipaddress
import os
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request

from . import config
from .db import data_dir, db

MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 10                 # seconds to wait on the other site
MAX_REDIRECTS = 3
NAME_RE = re.compile(r"^[0-9a-f]{64}\.(jpg|png|gif|webp)$")
TYPES = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp"}

# Held while a picture is saved and recorded, and while unused pictures are swept, so a sweep can never
# delete a picture that was saved a moment ago but isn't recorded yet. (The app runs as a single process.)
lock = threading.RLock()


class ImageError(Exception):
    """Carries a message that is safe to show to the user."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None            # we follow redirects ourselves, so every hop gets the same safety checks


_opener = urllib.request.build_opener(_NoRedirect)


def images_dir():
    return data_dir() / "images"


def sniff(data: bytes):
    """The file extension for real picture data, or None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def store(data: bytes) -> str:
    """Save picture data (named after its own fingerprint, so the same picture is only kept once)."""
    extension = sniff(data)
    if extension is None:
        raise ImageError("That link isn't a JPEG, PNG, GIF or WebP picture. "
                         "Open the picture on its own page and copy that address.")
    name = f"{hashlib.sha256(data).hexdigest()}.{extension}"
    path = images_dir() / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(name + ".tmp")
        temp.write_bytes(data)
        os.replace(temp, path)          # swap in whole, so a crash can't leave half a picture
    return name


def _check_url(url: str, allow_private: bool) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ImageError("Image links must start with http:// or https://.")
    try:
        port = parts.port
    except ValueError:
        raise ImageError("That link has an invalid port number.")
    if not allow_private and port not in (None, 80, 443):
        raise ImageError("Image links can only use the standard web ports (80 and 443).")
    try:
        found = socket.getaddrinfo(parts.hostname, port or (443 if parts.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ImageError("Couldn't find that website. Check the link and try again.")
    if allow_private:
        return
    for info in found:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global:
            raise ImageError("That link points to a private address on this network, so it was refused. "
                             "Use a picture hosted on the public internet.")


def download(url: str) -> bytes:
    """Fetch the picture at `url` and return its bytes. Raises ImageError with a plain explanation if not."""
    allow_private = bool(config.get("allow_private_image_hosts"))
    for _ in range(MAX_REDIRECTS + 1):
        _check_url(url, allow_private)
        request = urllib.request.Request(url, headers={"User-Agent": "PosterManager/1.0 (self-hosted)",
                                                       "Accept": "image/*"})
        try:
            with _opener.open(request, timeout=TIMEOUT) as response:
                length = response.headers.get("Content-Length", "")
                if length.isdigit() and int(length) > MAX_BYTES:
                    raise ImageError(f"That picture is too large (the limit is {MAX_BYTES // (1024 * 1024)} MB).")
                data = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as err:
            location = err.headers.get("Location") if err.headers else None
            if err.code in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            raise ImageError(f"The website answered with an error ({err.code}). Check that the link opens a picture.")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise ImageError("Couldn't download that picture. Check the link and the internet connection, then try again.")
        if len(data) > MAX_BYTES:
            raise ImageError(f"That picture is too large (the limit is {MAX_BYTES // (1024 * 1024)} MB).")
        return data
    raise ImageError("That link sends visitors around in circles (too many redirects).")


def sweep() -> int:
    """Delete saved pictures no poster variant uses any more. Returns how many files were removed."""
    with lock:
        folder = images_dir()
        if not folder.is_dir():
            return 0
        with db() as conn:
            in_use = {row["image_file"] for row in
                      conn.execute("SELECT image_file FROM poster_variants WHERE image_file IS NOT NULL")}
        removed = 0
        for path in folder.iterdir():
            ours = NAME_RE.match(path.name) or path.name.endswith(".tmp")   # never touch anything else
            if ours and path.name not in in_use:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
