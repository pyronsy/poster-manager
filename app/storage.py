"""Checks that the settings and data folders are where you think they are, and says plainly when they aren't.

Inside Docker the app keeps its settings (config.json, login key) in /config and everything else (database,
saved pictures) in /data. Those folders only survive the container being recreated if each one is connected to a
folder on your computer: the two lines under `volumes:` in the compose file. If one isn't, or the app can't write to
it, managers see a warning on every page.
"""
import os
import time
from pathlib import Path

from .db import config_dir, data_dir

_cache = {"at": 0.0, "status": None}


def in_container() -> bool:
    flag = os.environ.get("IN_DOCKER")
    if flag is not None:                       # the Docker image sets IN_DOCKER=1; "0" or empty means no
        return flag not in ("", "0")
    return os.path.exists("/.dockerenv")


def parse_mountinfo(text: str, mountpoint: str):
    """Find the mount for `mountpoint` in the text of /proc/self/mountinfo. Returns {"fstype", "root"} or None."""
    found = None
    for line in text.splitlines():
        left, _, right = line.partition(" - ")
        fields, after = left.split(), right.split()
        if len(fields) >= 5 and after and fields[4] == mountpoint:
            found = {"fstype": after[0], "root": fields[3]}      # the last match is the one in effect
    return found


def mount_details(folder):
    try:
        return parse_mountinfo(Path("/proc/self/mountinfo").read_text(), str(folder))
    except OSError:
        return None


def write_problem(folder):
    """A short reason if the app can't write to `folder`, otherwise None."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".write-test"
        probe.write_text("ok")
        probe.unlink()
    except OSError as err:
        return err.strerror or str(err)
    return None


def _count(folder, pattern) -> int:
    try:
        return sum(1 for _ in folder.glob(pattern))
    except OSError:
        return 0


def _folder_info(label, folder) -> dict:
    mounted = os.path.ismount(folder)
    return {"label": label, "path": str(folder), "mounted": mounted,
            "mount": mount_details(folder) if mounted else None, "write_problem": write_problem(folder)}


def status() -> dict:
    """What the Settings page shows about where things are stored. Re-checked at most every 30 seconds."""
    now = time.monotonic()
    if _cache["status"] is not None and now - _cache["at"] < 30:
        return _cache["status"]
    data, config = data_dir(), config_dir()
    folders = [_folder_info("Settings folder" if config != data else "Data folder", config)]
    if config != data:
        folders.append(_folder_info("Data folder", data))
    database = data / "posters.db"
    result = {
        "in_container": in_container(),
        "folders": folders,
        "config_exists": (config / "config.json").exists(),
        "database_bytes": database.stat().st_size if database.exists() else 0,
        "pictures": _count(data / "images", "*"),
    }
    _cache.update(at=now, status=result)
    return result


def reset() -> None:
    _cache["status"] = None


def warning():
    """A plain-language problem to show managers, or None when the storage looks fine."""
    info = status()
    for folder in info["folders"]:
        if folder["write_problem"]:
            return (f"The app can't write to its {folder['label'].lower()} ({folder['path']}): {folder['write_problem']}. "
                    "Settings, posters and accounts can't be saved until this is fixed. "
                    "Check the permissions of that folder on the computer running Docker.")
    if info["in_container"]:
        loose = [f for f in info["folders"] if not f["mounted"]]
        if loose:
            names = " and ".join(f"{f['label'].lower()} ({f['path']})" for f in loose)
            return (f"The {names} isn't connected to a folder on your computer, so settings, posters and accounts "
                    "will be lost whenever the container is recreated. In your compose file, each folder needs a line "
                    "under `volumes:` (not under `environment:`), like `./data:/data`. See Troubleshooting in the README.")
    return None


def describe() -> str:
    """Lines for the startup log (shown by `docker compose logs`)."""
    reset()
    info = status()
    lines = []
    for folder in info["folders"]:
        where = "connected to a folder on the computer" if folder["mounted"] else "NOT connected to a folder on the computer"
        if folder["mount"]:
            where += f" ({folder['mount']['fstype']}, {folder['mount']['root']})"
        writable = f"NOT writable: {folder['write_problem']}" if folder["write_problem"] else "writable"
        lines.append(f"[poster-manager] {folder['label'].lower()} {folder['path']} is {writable}; {where}")
    lines.append(f"[poster-manager] config.json {'found' if info['config_exists'] else 'not created yet'}")
    return "\n".join(lines)
