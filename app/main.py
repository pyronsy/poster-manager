"""Poster Manager. Every page of the app is a function in this file."""
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import cases, config, images, layouts, poster_requests, storage, tmdb
from .auth import hash_password, new_temp_password, password_problem, verify_password
from .db import data_dir, db, init_db, log
from .status import LABELS, STATUS_ORDER, parse_date, run_status

BASE = Path(__file__).parent
KINDS = {"one_sheet": "One-sheet", "bus_shelter": "Standee"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(storage.describe(), flush=True)        # shows up in `docker compose logs`
    init_db()
    try:
        config.ensure_file()
    except config.ConfigError as err:
        print(f"[poster-manager] {err}", flush=True)
    images.sweep()          # tidy up any picture left behind by an interrupted delete
    yield


app = FastAPI(title="Poster Manager", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.load_secret(), same_site="lax", max_age=60 * 60 * 24 * 30)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


def image_src(variant, movie=None) -> str:
    """Where a variant's picture is loaded from: our saved copy, else the manager's link, else the movie's TMDB poster."""
    if variant.get("image_file"):
        return f"/images/{variant['image_file']}"
    if variant.get("image_url"):
        return variant["image_url"]
    path = (movie or variant).get("poster_path")
    return f"https://image.tmdb.org/t/p/w185{path}" if path else ""


templates.env.globals["image_src"] = image_src


# ---------- small helpers ----------

def go(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def flash(request: Request, text: str, kind: str = "ok") -> None:
    """Show a message at the top of the next page."""
    request.session["flash"] = {"text": text, "kind": kind}


def render(request: Request, name: str, user=None, status_code: int = 200, **context):
    context["user"] = user
    context["flash"] = request.session.pop("flash", None)
    context["kinds"] = KINDS
    context["storage_warning"] = storage.warning() if user is not None and user["is_manager"] else None
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def has_users() -> bool:
    with db() as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0


def clean_date(value: str):
    """Return (date text or None, problem message or None)."""
    value = value.strip()
    if not value:
        return None, None
    if parse_date(value) is None:
        return None, f"\u201c{value}\u201d isn't a valid date. Use year-month-day, like 2026-12-25."
    return value, None


def clean_image_url(value: str):
    """Return (link or None, problem message or None). Only web links (http or https) are accepted."""
    value = value.strip()
    if not value:
        return None, None
    if len(value) > 500:
        return None, "That image link is too long (500 characters at most)."
    if not re.match(r"https?://[^\s]+$", value, re.IGNORECASE):
        return None, "Image links must start with http:// or https:// and have no spaces."
    return value, None


def require_user(request: Request):
    user_id = request.session.get("uid")
    if user_id:
        with db() as conn:
            user = conn.execute("SELECT * FROM users WHERE id = ? AND active = 1", (user_id,)).fetchone()
        if user:
            if user["must_change_password"] and request.url.path != "/password":
                raise HTTPException(status_code=303, headers={"Location": "/password"})
            person = dict(user)
            person["is_admin"] = person["role"] == "admin"
            person["is_manager"] = person["role"] in ("admin", "manager")     # admins can do everything managers can
            return person
    raise HTTPException(status_code=303, headers={"Location": "/login"})


def require_manager(user=Depends(require_user)):
    if not user["is_manager"]:
        raise HTTPException(status_code=403, detail="Only managers can do that.")
    return user


def require_admin(user=Depends(require_user)):
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Only admins can do that.")
    return user


def get_movie(conn, movie_id: int) -> dict:
    row = conn.execute(
        """SELECT m.*, COALESCE(SUM(v.copies), 0) AS total
           FROM movies m LEFT JOIN poster_variants v ON v.movie_id = m.id
           WHERE m.id = ? GROUP BY m.id""",
        (movie_id,),
    ).fetchone()
    if row is None or row["id"] is None:
        raise HTTPException(status_code=404, detail="Movie not found.")
    movie = dict(row)
    movie["status"] = run_status(movie["release_date"], movie["pull_date"])
    movie["status_label"] = LABELS[movie["status"]]
    return movie


def variant_movie_id(conn, variant_id: int) -> int:
    row = conn.execute("SELECT movie_id FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Variant not found.")
    return row["movie_id"]


# ---------- first-time setup, sign in, sign out ----------

@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/setup")
def setup_form(request: Request):
    if has_users():
        return go("/login")
    return render(request, "setup.html")


@app.post("/setup")
def setup_submit(request: Request, username: str = Form(...), display_name: str = Form(""),
                 password: str = Form(...)):
    if has_users():
        return go("/login")
    username = username.strip()
    problem = password_problem(password)
    if not username:
        problem = "Choose a username."
    if problem:
        return render(request, "setup.html", status_code=400, error=problem, username=username,
                      display_name=display_name)
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, 'admin', ?)",
            (username, display_name.strip() or username, hash_password(password)),
        )
        new_user = {"id": cur.lastrowid, "username": username}
        log(conn, new_user, "setup", "First admin account created")
    request.session.clear()
    request.session["uid"] = new_user["id"]
    return go("/setup/tmdb")


@app.get("/login")
def login_form(request: Request):
    if not has_users():
        return go("/setup")
    return render(request, "login.html")


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ? AND active = 1", (username.strip(),)).fetchone()
    if row is None or not verify_password(password, row["password_hash"]):
        return render(request, "login.html", status_code=401, error="Wrong username or password.",
                      username=username)
    request.session.clear()
    request.session["uid"] = row["id"]
    return go("/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return go("/login")


@app.get("/password")
def password_form(request: Request, user=Depends(require_user)):
    return render(request, "password.html", user, forced=bool(user["must_change_password"]))


def _profile_page(request, user, status_code=200, error=None):
    with db() as conn:
        requests_ = poster_requests.listing(conn, ("waiting", "given", "cancelled"), order="r.created_at DESC, r.id DESC",
                                            user_id=user["id"])
        titles = [dict(r) for r in conn.execute(
            "SELECT title, kind, status, created_at, resolved_at FROM title_requests WHERE user_id = ? ORDER BY created_at DESC, id DESC",
            (user["id"],))]
        for t in titles:
            t["kind_label"] = poster_requests.LABELS[t["kind"]]
        activity_ = [dict(r) for r in conn.execute(
            "SELECT created_at, action, detail FROM audit_log WHERE user_id = ? ORDER BY id DESC LIMIT 100", (user["id"],))]
    return render(request, "profile.html", user, status_code=status_code, error=error,
                  requests_=requests_, titles=titles, activity_=activity_)


@app.get("/profile")
def profile(request: Request, user=Depends(require_user)):
    return _profile_page(request, user)


@app.post("/profile/password")
def profile_password(request: Request, current: str = Form(...), new: str = Form(...),
                     confirm: str = Form(...), user=Depends(require_user)):
    if not verify_password(current, user["password_hash"]):
        problem = "The current password isn't right."
    elif new != confirm:
        problem = "The two new passwords don't match."
    else:
        problem = password_problem(new)
    if problem:
        return _profile_page(request, user, status_code=400, error=problem)
    with db() as conn:
        conn.execute("UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
                     (hash_password(new), user["id"]))
        log(conn, user, "change_password")
    flash(request, "Password changed.")
    return go("/profile")


@app.post("/password")
def password_submit(request: Request, current: str = Form(...), new: str = Form(...),
                    confirm: str = Form(...), user=Depends(require_user)):
    problem = None
    if not verify_password(current, user["password_hash"]):
        problem = "The current password isn't right."
    elif new != confirm:
        problem = "The two new passwords don't match."
    else:
        problem = password_problem(new)
    if problem:
        return render(request, "password.html", user, status_code=400, error=problem,
                      forced=bool(user["must_change_password"]))
    with db() as conn:
        conn.execute("UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
                     (hash_password(new), user["id"]))
        log(conn, user, "change_password")
    flash(request, "Password changed.")
    return go("/")


# ---------- inventory ----------

@app.get("/")
def inventory(request: Request, user=Depends(require_user)):
    with db() as conn:
        rows = conn.execute(
            """SELECT m.*, COALESCE(SUM(v.copies), 0) AS total
               FROM movies m LEFT JOIN poster_variants v ON v.movie_id = m.id GROUP BY m.id"""
        ).fetchall()
    movies = []
    for row in rows:
        movie = dict(row)
        movie["status"] = run_status(movie["release_date"], movie["pull_date"])
        movie["status_label"] = LABELS[movie["status"]]
        movies.append(movie)
    movies.sort(key=lambda m: (STATUS_ORDER.index(m["status"]), m["release_date"] or "9999", m["title"].lower()))
    awaiting = [m for m in movies if m["total"] == 0 and m["status"] != "pull_now"]
    stocked = [m for m in movies if m not in awaiting]
    return render(request, "inventory.html", user, stocked=stocked, awaiting=awaiting,
                  tmdb_ready=tmdb.configured())


@app.get("/movies/add")
def add_movie_form(request: Request, q: str = "", user=Depends(require_manager)):
    results, error = [], None
    if q.strip():
        try:
            results = tmdb.search_movies(q.strip())
        except tmdb.TMDBError as err:
            error = str(err)
    return render(request, "add_movie.html", user, q=q, results=results, error=error,
                  searched=bool(q.strip()), tmdb_ready=tmdb.configured())


@app.post("/movies/add")
def add_movie(request: Request, title: str = Form(...), release_date: str = Form(""),
              tmdb_id: str = Form(""), popularity: float = Form(0), poster_path: str = Form(""),
              user=Depends(require_manager)):
    title = title.strip()
    release, problem = clean_date(release_date)
    if not title:
        problem = "Enter a title."
    if problem:
        flash(request, problem, "error")
        return go("/movies/add")
    tid = int(tmdb_id) if tmdb_id.strip().isdigit() else None
    with db() as conn:
        if tid:
            existing = conn.execute("SELECT id FROM movies WHERE tmdb_id = ?", (tid,)).fetchone()
            if existing:
                flash(request, f"{title} is already in the inventory.")
                return go(f"/movies/{existing['id']}")
        cur = conn.execute(
            "INSERT INTO movies (tmdb_id, title, release_date, popularity, poster_path) VALUES (?, ?, ?, ?, ?)",
            (tid, title, release, popularity, poster_path.strip() or None),
        )
        movie_id = cur.lastrowid
        log(conn, user, "add_movie", title)
        connected = poster_requests.adopt_title_requests(conn, movie_id, title, tid)
        if connected:
            log(conn, user, "connect_title_requests", f"{title}: {connected} requests connected (any design)")
    flash(request, f"Added {title}. Now add its poster variants."
          + (f" {connected} waiting request{'s' if connected != 1 else ''} for this title {'were' if connected != 1 else 'was'} connected (any design)." if connected else ""))
    return go(f"/movies/{movie_id}")


def request_lines_for(conn, movie_id: int, user, variants=None) -> list:
    """One line per poster kind for a movie: who is waiting (ranked), who was given one, and the designs available."""
    if variants is None:
        variants = [dict(r) for r in conn.execute(
            "SELECT * FROM poster_variants WHERE movie_id = ? ORDER BY kind, name", (movie_id,))]
    queues = poster_requests.queues_for(conn, movie_id)
    by_id = {v["id"]: v for v in variants}
    lines = []
    for kind in poster_requests.KINDS:
        queue = queues.get((movie_id, kind), poster_requests.empty_queue())
        for entry in queue["waiting"]:
            entry["design"] = by_id.get(entry["variant_id"])
        for entry in queue["given"]:
            entry["given_design"] = by_id.get(entry["given_variant_id"])
        lines.append({
            "kind": kind, "label": poster_requests.LABELS[kind], "stock": queue["stock"],
            "waiting": queue["waiting"], "given": queue["given"],
            "mine": any(r["user_id"] == user["id"] for r in queue["waiting"] + queue["given"]),
            "designs": [v for v in variants if v["kind"] == kind],
            "options": [v for v in variants if v["kind"] == kind and v["copies"] > 0],
        })
    return lines


@app.get("/movies/{movie_id}")
def movie_detail(request: Request, movie_id: int, user=Depends(require_user)):
    with db() as conn:
        movie = get_movie(conn, movie_id)
        variants = [dict(r) for r in conn.execute(
            "SELECT * FROM poster_variants WHERE movie_id = ? ORDER BY kind, name", (movie_id,))]
        lines = request_lines_for(conn, movie_id, user, variants)
    return render(request, "movie.html", user, movie=movie, variants=variants, request_lines=lines)


@app.post("/movies/{movie_id}/dates")
def update_dates(request: Request, movie_id: int, release_date: str = Form(""), pull_date: str = Form(""),
                 user=Depends(require_user)):
    release, problem = clean_date(release_date)
    pull, pull_problem = clean_date(pull_date)
    problem = problem or pull_problem
    if problem:
        flash(request, problem, "error")
        return go(f"/movies/{movie_id}")
    with db() as conn:
        movie = get_movie(conn, movie_id)
        conn.execute("UPDATE movies SET release_date = ?, pull_date = ? WHERE id = ?", (release, pull, movie_id))
        log(conn, user, "update_dates", f"{movie['title']}: opens {release or 'unset'}, pull {pull or 'unset'}")
    flash(request, "Dates saved.")
    return go(f"/movies/{movie_id}")


@app.post("/movies/{movie_id}/delete")
def delete_movie(request: Request, movie_id: int, user=Depends(require_manager)):
    with db() as conn:
        movie = get_movie(conn, movie_id)
        conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        log(conn, user, "delete_movie", movie["title"])
    images.sweep()                      # its saved pictures go with it
    flash(request, f"Deleted {movie['title']}.")
    return go("/")


def apply_variant_image(user, variant_id: int, image):
    """Download and keep the picture at `image` for a variant (or clear it when `image` is None).
    Returns a message if something went wrong, otherwise None."""
    try:
        data = images.download(image) if image else None
        with images.lock:
            name = images.store(data) if data else None
            with db() as conn:
                row = conn.execute("SELECT name FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
                if row is None:
                    return "That variant no longer exists."
                conn.execute("UPDATE poster_variants SET image_url = ?, image_file = ? WHERE id = ?",
                             (image, name, variant_id))
                log(conn, user, "set_variant_image", f"{row['name']}: picture {'saved' if image else 'removed'}")
            images.sweep()          # deletes the old copy if nothing else uses it
    except images.ImageError as err:
        return str(err)
    return None


@app.post("/movies/{movie_id}/variants")
def add_variant(request: Request, movie_id: int, name: str = Form(...), kind: str = Form("one_sheet"),
                copies: int = Form(0), image_url: str = Form(""), user=Depends(require_user)):
    name = name.strip()
    image, problem = clean_image_url(image_url) if user["is_manager"] else (None, None)
    if not name or kind not in KINDS:
        problem = "Give the variant a name (for example, Teaser or Final one-sheet)."
    if problem:
        flash(request, problem, "error")
        return go(f"/movies/{movie_id}")
    with db() as conn:
        movie = get_movie(conn, movie_id)
        cur = conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (?, ?, ?, ?)",
                           (movie_id, name, kind, max(0, copies)))
        variant_id = cur.lastrowid
        log(conn, user, "add_variant", f"{movie['title']}: {name} ({KINDS[kind]}), {max(0, copies)} copies")
    if image:
        problem = apply_variant_image(user, variant_id, image)
        if problem:
            flash(request, f"Added the variant, but its picture wasn't saved. {problem}", "error")
    return go(f"/movies/{movie_id}#v{variant_id}")


@app.post("/variants/{variant_id}/adjust")
def adjust_variant(variant_id: int, delta: int = Form(...), user=Depends(require_user)):
    with db() as conn:
        movie_id = variant_movie_id(conn, variant_id)
        conn.execute("UPDATE poster_variants SET copies = MAX(0, copies + ?) WHERE id = ?", (delta, variant_id))
        row = conn.execute("SELECT name, copies FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
        log(conn, user, "adjust_count", f"{row['name']}: {delta:+d}, now {row['copies']}")
    return go(f"/movies/{movie_id}#v{variant_id}")


@app.post("/variants/{variant_id}/set")
def set_variant(variant_id: int, copies: int = Form(...), user=Depends(require_user)):
    with db() as conn:
        movie_id = variant_movie_id(conn, variant_id)
        conn.execute("UPDATE poster_variants SET copies = ? WHERE id = ?", (max(0, copies), variant_id))
        row = conn.execute("SELECT name, copies FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
        log(conn, user, "set_count", f"{row['name']}: set to {row['copies']}")
    return go(f"/movies/{movie_id}#v{variant_id}")


@app.post("/variants/{variant_id}/image")
def set_variant_image(request: Request, variant_id: int, image_url: str = Form(""), user=Depends(require_manager)):
    image, problem = clean_image_url(image_url)
    with db() as conn:
        movie_id = variant_movie_id(conn, variant_id)
    back = f"/movies/{movie_id}#v{variant_id}"
    problem = problem or apply_variant_image(user, variant_id, image)
    if problem:
        flash(request, problem, "error")
    else:
        flash(request, "Picture saved." if image else "Picture removed.")
    return go(back)


@app.post("/variants/{variant_id}/image/refresh")
def refresh_variant_image(request: Request, variant_id: int, user=Depends(require_manager)):
    with db() as conn:
        movie_id = variant_movie_id(conn, variant_id)
        row = conn.execute("SELECT image_url FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
    back = f"/movies/{movie_id}#v{variant_id}"
    if not row["image_url"]:
        flash(request, "This variant has no image link yet.", "error")
        return go(back)
    problem = apply_variant_image(user, variant_id, row["image_url"])
    if problem:
        flash(request, problem, "error")
    else:
        flash(request, "Downloaded a fresh copy of the picture.")
    return go(back)


@app.get("/images/{name}")
def serve_image(name: str, user=Depends(require_user)):
    if not images.NAME_RE.match(name) or not (images.images_dir() / name).is_file():
        raise HTTPException(status_code=404, detail="Picture not found.")
    return FileResponse(images.images_dir() / name, media_type=images.TYPES[name.rsplit(".", 1)[1]],
                        headers={"Cache-Control": "private, max-age=31536000, immutable",
                                 "X-Content-Type-Options": "nosniff"})   # the name is its own fingerprint, so it never changes


@app.post("/variants/{variant_id}/rotation")
def toggle_rotation(variant_id: int, user=Depends(require_user)):
    with db() as conn:
        movie_id = variant_movie_id(conn, variant_id)
        conn.execute("UPDATE poster_variants SET in_rotation = 1 - in_rotation WHERE id = ?", (variant_id,))
        row = conn.execute("SELECT name, in_rotation FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
        log(conn, user, "toggle_rotation", f"{row['name']}: {'in' if row['in_rotation'] else 'out of'} rotation")
    return go(f"/movies/{movie_id}#v{variant_id}")


@app.post("/variants/{variant_id}/delete")
def delete_variant(variant_id: int, user=Depends(require_manager)):
    with db() as conn:
        movie_id = variant_movie_id(conn, variant_id)
        row = conn.execute("SELECT name FROM poster_variants WHERE id = ?", (variant_id,)).fetchone()
        conn.execute("DELETE FROM poster_variants WHERE id = ?", (variant_id,))
        log(conn, user, "delete_variant", row["name"])
    images.sweep()                      # its saved picture goes with it
    return go(f"/movies/{movie_id}")


# ---------- setup wizard step 2 and Settings (admins only) ----------

def apply_tmdb_key(user, key: str, skip_test: bool):
    """Test the key with TMDB, then save it. Returns (problem message or None, tmdb_unreachable)."""
    key = key.strip()
    if not key:
        return "Paste your TMDB key first.", False
    if not skip_test:
        try:
            tmdb.check_key(key)
        except tmdb.TMDBError as err:
            return str(err), err.unreachable
    try:
        config.save(tmdb_api_key=key)
    except config.ConfigError as err:
        return str(err), False
    with db() as conn:
        log(conn, user, "set_tmdb_key", "TMDB key saved")   # the key itself is never logged
    return None, False


@app.get("/setup/tmdb")
def setup_tmdb_form(request: Request, user=Depends(require_admin)):
    return render(request, "setup_tmdb.html", user)


@app.post("/setup/tmdb")
def setup_tmdb_submit(request: Request, api_key: str = Form(""), skip_test: str = Form(""),
                      user=Depends(require_admin)):
    problem, unreachable = apply_tmdb_key(user, api_key, bool(skip_test))
    if problem:
        return render(request, "setup_tmdb.html", user, status_code=400, error=problem, unreachable=unreachable)
    flash(request, "Movie search is ready.")
    return go("/setup/cases")


@app.post("/setup/tmdb/skip")
def setup_tmdb_skip(request: Request, user=Depends(require_admin)):
    flash(request, "Skipped movie search for now. You can still type movies in, or add the key later in Settings.")
    return go("/setup/cases")


def settings_context() -> dict:
    with db() as conn:
        areas = cases.overview(conn)
    tuning = [{"key": key, "label": label, "help": help_text, "lowest": lowest, "highest": highest,
               "step": step, "value": config.get(key)}
              for key, label, help_text, lowest, highest, step in config.TUNING]
    return {"tmdb_source": tmdb.key_source(), "tmdb_hint": tmdb.key_hint(), "areas": areas,
            "tuning": tuning, "config_problem": config.problem(), "storage": storage.status()}


@app.get("/settings")
def settings_page(request: Request, user=Depends(require_admin)):
    return render(request, "settings.html", user, **settings_context())


@app.post("/settings/tmdb")
def settings_tmdb_save(request: Request, api_key: str = Form(""), skip_test: str = Form(""),
                       user=Depends(require_admin)):
    problem, unreachable = apply_tmdb_key(user, api_key, bool(skip_test))
    if problem:
        return render(request, "settings.html", user, status_code=400, error=problem, unreachable=unreachable,
                      **settings_context())
    flash(request, "TMDB key saved.")
    return go("/settings")


@app.post("/settings/tmdb/remove")
def settings_tmdb_remove(request: Request, user=Depends(require_admin)):
    try:
        config.save(tmdb_api_key="")
    except config.ConfigError as err:
        flash(request, str(err), "error")
        return go("/settings")
    with db() as conn:
        log(conn, user, "remove_tmdb_key", "TMDB key removed")
    flash(request, "TMDB key removed.")
    return go("/settings")


@app.post("/settings/cases/{area}")
def settings_cases_save(request: Request, area: str, area_name: str = Form(""), count: int = Form(...),
                        nickname: list[str] = Form(default=[]), user=Depends(require_admin)):
    if area not in cases.AREAS:
        raise HTTPException(status_code=404, detail="Unknown area.")
    if not 0 <= count <= cases.MAX_CASES:
        flash(request, f"Use a number of cases from 0 to {cases.MAX_CASES}.", "error")
        return go(f"/settings#{area}")
    try:
        with db() as conn:
            cases.save_area(conn, area, area_name, count, nickname)
            log(conn, user, "update_cases", f"{area}: {count} cases")
    except config.ConfigError as err:
        flash(request, str(err), "error")
        return go(f"/settings#{area}")
    flash(request, "Cases saved.")
    return go(f"/settings#{area}")


@app.post("/settings/tuning")
def settings_tuning_save(request: Request, upcoming_days: int = Form(...), leaving_soon_days: int = Form(...),
                         anticipation_decay_days: int = Form(...), max_cases_per_title: int = Form(...),
                         default_stars: float = Form(...), user=Depends(require_admin)):
    values = {"upcoming_days": upcoming_days, "leaving_soon_days": leaving_soon_days,
              "anticipation_decay_days": anticipation_decay_days, "max_cases_per_title": max_cases_per_title,
              "default_stars": default_stars}
    problem = config.tuning_problem(values)
    if not problem:
        try:
            config.save(**values)
        except config.ConfigError as err:
            problem = str(err)
    if problem:
        flash(request, problem, "error")
        return go("/settings#tuning")
    with db() as conn:
        log(conn, user, "update_tuning", ", ".join(f"{k}={v}" for k, v in values.items()))
    flash(request, "Numbers saved. They apply right away.")
    return go("/settings#tuning")


@app.get("/setup/cases")
def setup_cases_form(request: Request, user=Depends(require_admin)):
    with db() as conn:
        areas = cases.overview(conn, prefill_defaults=True)
    return render(request, "setup_cases.html", user, areas=areas)


@app.post("/setup/cases")
def setup_cases_submit(request: Request, inside_name: str = Form(""), inside_count: int = Form(...),
                       outdoor_name: str = Form(""), outdoor_count: int = Form(...),
                       user=Depends(require_admin)):
    wanted = {"inside": (inside_name, inside_count), "outdoor": (outdoor_name, outdoor_count)}
    if any(not 0 <= count <= cases.MAX_CASES for _, count in wanted.values()):
        flash(request, f"Use a number of cases from 0 to {cases.MAX_CASES}.", "error")
        return go("/setup/cases")
    try:
        with db() as conn:
            for area, (name, count) in wanted.items():
                cases.save_area(conn, area, name, count)
                log(conn, user, "update_cases", f"{area}: {count} cases")
    except config.ConfigError as err:
        flash(request, str(err), "error")
        return go("/setup/cases")
    flash(request, "Setup is finished. Add your first movie.")
    return go("/")


@app.post("/setup/cases/skip")
def setup_cases_skip(request: Request, user=Depends(require_admin)):
    flash(request, "Setup is finished. You can set up your poster cases any time in Settings.")
    return go("/")


# ---------- case ratings (everyone) ----------

@app.get("/ratings")
def ratings_page(request: Request, user=Depends(require_manager)):
    with db() as conn:
        summary = cases.rating_summary(conn)
        mine = cases.user_ratings(conn, user["id"])
        rows = []
        for case in cases.list_cases(conn, "inside"):
            average, count = summary.get(case["id"], (None, 0))
            rows.append({**case, "mine": mine.get(case["id"]), "avg": average, "n": count})
    return render(request, "ratings.html", user, rows=rows, area_name=cases.area_name("inside"))


@app.post("/ratings")
async def ratings_save(request: Request, user=Depends(require_manager)):
    form = await request.form()
    saved = 0
    with db() as conn:
        inside_ids = {case["id"] for case in cases.list_cases(conn, "inside")}
        for key, value in form.multi_items():
            if not key.startswith("rating_"):
                continue
            try:
                case_id, stars = int(key[len("rating_"):]), int(value)
            except ValueError:
                continue
            if case_id in inside_ids and 1 <= stars <= 5:
                cases.save_rating(conn, case_id, user["id"], stars)
                saved += 1
        log(conn, user, "rate_cases", f"{saved} ratings saved")
    flash(request, "Your ratings are saved. The planner uses the team average.")
    return go("/ratings")


# ---------- weekly layout ----------

def layout_url(start: date) -> str:
    return f"/layout?week={start.isoformat()}"


@app.get("/layout")
def layout_page(request: Request, week: str = "", user=Depends(require_manager)):
    start = layouts.monday_of(week)
    view = {}
    with db() as conn:
        configured = cases.is_configured(conn)
        layout = layouts.find(conn, start)
        if layout and configured:
            view = layouts.build_view(conn, layout, max(date.today(), start))
    return render(request, "layout.html", user, start=start.isoformat(), label=layouts.week_label(start),
                  prev_week=(start - timedelta(days=7)).isoformat(), next_week=(start + timedelta(days=7)).isoformat(),
                  configured=configured, layout=dict(layout) if layout else None, **view)


@app.post("/layout/suggest")
def layout_suggest(request: Request, week: str = Form(""), user=Depends(require_manager)):
    start = layouts.monday_of(week)
    with db() as conn:
        if not cases.is_configured(conn):
            flash(request, "Set up your poster cases first.", "error")
            return go("/settings#cases")
        try:
            layouts.suggest(conn, start)
        except layouts.LockedError:
            flash(request, "That week is locked. Unlock it to get a new suggestion.", "error")
            return go(layout_url(start))
        log(conn, user, "suggest_layout", layouts.week_label(start))
    flash(request, "Here's a suggested layout. Change anything by hand, save, then lock the week.")
    return go(layout_url(start))


def layout_row(conn, layout_id: int):
    row = conn.execute("SELECT * FROM layouts WHERE id = ?", (layout_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Layout not found.")
    return row


@app.post("/layout/{layout_id}/save")
def layout_save(request: Request, layout_id: int, case_id: list[int] = Form(default=[]),
                variant_id: list[str] = Form(default=[]), user=Depends(require_manager)):
    with db() as conn:
        row = layout_row(conn, layout_id)
        start = date.fromisoformat(row["week_start"])
        try:
            layouts.save_slots(conn, layout_id, zip(case_id, variant_id))
        except layouts.LockedError:
            flash(request, "That week is locked. Unlock it to make changes.", "error")
            return go(layout_url(start))
        log(conn, user, "edit_layout", layouts.week_label(start))
    flash(request, "Layout saved.")
    return go(layout_url(start))


@app.post("/layout/{layout_id}/lock")
def layout_lock(request: Request, layout_id: int, user=Depends(require_manager)):
    with db() as conn:
        row = layout_row(conn, layout_id)
        start = date.fromisoformat(row["week_start"])
        conn.execute("UPDATE layouts SET locked = 1 WHERE id = ?", (layout_id,))
        log(conn, user, "lock_layout", layouts.week_label(start))
    flash(request, "Layout locked.")
    return go(layout_url(start))


@app.post("/layout/{layout_id}/unlock")
def layout_unlock(request: Request, layout_id: int, user=Depends(require_manager)):
    with db() as conn:
        row = layout_row(conn, layout_id)
        start = date.fromisoformat(row["week_start"])
        conn.execute("UPDATE layouts SET locked = 0 WHERE id = ?", (layout_id,))
        log(conn, user, "unlock_layout", layouts.week_label(start))
    flash(request, "Layout unlocked.")
    return go(layout_url(start))


# ---------- poster requests ----------

@app.get("/requests")
def requests_page(request: Request, user=Depends(require_user)):
    with db() as conn:
        queues = poster_requests.queues_for(conn)
        movies = {r["id"]: dict(r) for r in conn.execute("SELECT id, title, release_date, pull_date FROM movies")}
        people = [dict(r) for r in conn.execute(
            "SELECT id, display_name FROM users WHERE active = 1 ORDER BY display_name COLLATE NOCASE")]
        all_designs = [dict(r) for r in conn.execute("SELECT id, movie_id, kind, name FROM poster_variants ORDER BY name COLLATE NOCASE")]
    design_names = {v["id"]: v["name"] for v in all_designs}
    mine, board = [], {}
    for (movie_id, kind), queue in queues.items():
        movie = movies.get(movie_id)
        if movie is None:
            continue
        status = run_status(movie["release_date"], movie["pull_date"])
        for entry in queue["waiting"]:
            if entry["user_id"] == user["id"]:
                mine.append({**entry, "title": movie["title"], "kind_label": poster_requests.LABELS[kind],
                             "design_name": design_names.get(entry["variant_id"]), "status": "waiting",
                             "designs": [v for v in all_designs if v["movie_id"] == movie_id and v["kind"] == kind],
                             "order": (STATUS_ORDER.index(status), movie["title"].lower())})
        for entry in queue["given"]:
            if entry["user_id"] == user["id"]:
                mine.append({**entry, "title": movie["title"], "kind_label": poster_requests.LABELS[kind],
                             "design_name": design_names.get(entry["given_variant_id"]), "status": "given",
                             "order": (STATUS_ORDER.index(status), movie["title"].lower())})
        if queue["waiting"]:
            line = board.setdefault(movie_id, {"id": movie_id, "title": movie["title"], "status": status,
                                               "status_label": LABELS[status], "kinds": []})
            line["kinds"].append({"label": poster_requests.LABELS[kind], "waiting": len(queue["waiting"]),
                                  "stock": queue["stock"], "short": sum(1 for e in queue["waiting"] if not e["gets"])})
    mine.sort(key=lambda r: (r["status"] != "waiting", r["order"]))
    ordered = sorted(board.values(), key=lambda m: (STATUS_ORDER.index(m["status"]), m["title"].lower()))
    choices = sorted(movies.values(), key=lambda m: m["title"].lower())
    with db() as conn:
        my_titles = poster_requests.waiting_titles(conn, user["id"])
    return render(request, "requests.html", user, mine=mine, board=ordered, choices=choices, people=people,
                  my_titles=my_titles)


@app.get("/requests/active")
def active_requests(request: Request, user=Depends(require_manager)):
    with db() as conn:
        queues = poster_requests.queues_for(conn)
        movies = {r["id"]: dict(r) for r in conn.execute("SELECT id, title FROM movies")}
        variants = [dict(r) for r in conn.execute("SELECT * FROM poster_variants ORDER BY name COLLATE NOCASE")]
    rows = []
    for (movie_id, kind), queue in queues.items():
        movie = movies.get(movie_id)
        if movie is None:
            continue
        designs = [v for v in variants if v["movie_id"] == movie_id and v["kind"] == kind]
        names = {v["id"]: v["name"] for v in designs}
        for entry in queue["waiting"]:
            rows.append({**entry, "title": movie["title"], "kind_label": poster_requests.LABELS[kind],
                         "design_name": names.get(entry["variant_id"]), "designs": designs,
                         "options": [v for v in designs if v["copies"] > 0],
                         "pick": entry["gets_variant_id"] or entry["variant_id"]})
    rows.sort(key=lambda r: (r["title"].lower(), r["kind"], r["position"]))
    with db() as conn:
        titles = poster_requests.waiting_titles(conn)
    return render(request, "requests_active.html", user, rows=rows, titles=titles)


@app.get("/requests/history")
def request_history(request: Request, user=Depends(require_user)):
    with db() as conn:
        rows = poster_requests.listing(conn, ("given",), order="r.resolved_at DESC, r.id DESC")
    return render(request, "requests_history.html", user, rows=rows)


@app.get("/requests/former-crew")
def former_crew(request: Request, user=Depends(require_manager)):
    with db() as conn:
        people = [dict(r) for r in conn.execute(
            "SELECT id, display_name, username, role FROM users WHERE active = 0 ORDER BY display_name COLLATE NOCASE")]
        rows = poster_requests.listing(conn, ("waiting", "given", "cancelled"), user_active=False, order="r.created_at DESC, r.id DESC")
    for person in people:
        person["requests"] = [r for r in rows if r["user_id"] == person["id"]]
    return render(request, "former_crew.html", user, people=people)


@app.get("/requests/new")
def new_request(request: Request, movie_id: int = 0, user=Depends(require_user)):
    """Pick a design for one movie. This is where all poster requests are made."""
    if not movie_id:
        return go("/requests")
    with db() as conn:
        movie = get_movie(conn, movie_id)
        lines = request_lines_for(conn, movie_id, user)
        people = [dict(r) for r in conn.execute(
            "SELECT id, display_name FROM users WHERE active = 1 ORDER BY display_name COLLATE NOCASE")] if user["is_manager"] else None
    return render(request, "request_new.html", user, movie=movie, request_lines=lines, people=people)


@app.post("/requests")
def create_request(request: Request, movie_id: int = Form(...), kind: str = Form(...), variant_id: str = Form(""),
                   for_user: str = Form(""), user=Depends(require_user)):
    target_id = int(for_user) if user["is_manager"] and for_user.strip().isdigit() else user["id"]
    design_id = int(variant_id) if variant_id.strip().isdigit() else None
    destination = f"/requests/new?movie_id={movie_id}"        # a failed request stays on the design page
    try:
        with db() as conn:
            movie = get_movie(conn, movie_id)
            person = conn.execute("SELECT username, display_name FROM users WHERE id = ? AND active = 1", (target_id,)).fetchone()
            if person is None:
                raise poster_requests.RequestError("That person isn't an active crew member.")
            poster_requests.add_request(conn, movie_id, target_id, kind, design_id)
            design = conn.execute("SELECT name FROM poster_variants WHERE id = ?", (design_id,)).fetchone() if design_id else None
            design_note = f", {design['name']}" if design else ", any design"
            log(conn, user, "request_poster", f"{person['username']}: {movie['title']} ({poster_requests.LABELS[kind]}{design_note})")
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go(destination)
    flash(request, f"Requested the {poster_requests.LABELS[kind].lower()} poster ({design['name'] if design else 'any design'}) "
                   f"for {movie['title']}" + ("." if target_id == user["id"] else f" for {person['display_name']}."))
    return go("/requests")                 # a submitted request returns to the main Request a Poster page


@app.get("/requests/title")
def find_title(request: Request, q: str = "", user=Depends(require_user)):
    """Search TMDB for a title that isn't in the inventory, so the request can be matched to it."""
    results, error = [], None
    if q.strip():
        try:
            results = tmdb.search_movies(q.strip())
        except tmdb.TMDBError as err:
            error = str(err)
    with db() as conn:
        in_inventory = {r["tmdb_id"]: r["id"] for r in conn.execute("SELECT id, tmdb_id FROM movies WHERE tmdb_id IS NOT NULL")}
    return render(request, "request_title.html", user, q=q, results=results, error=error, searched=bool(q.strip()),
                  in_inventory=in_inventory, tmdb_ready=tmdb.configured())


@app.post("/requests/title")
def create_title_request(request: Request, title: str = Form(""), kind: str = Form(""), tmdb_id: str = Form(""),
                         release_date: str = Form(""), poster_path: str = Form(""), user=Depends(require_user)):
    """Ask for a poster of a title that isn't in the inventory (no movie record is created)."""
    tid = int(tmdb_id) if tmdb_id.strip().isdigit() else None
    try:
        with db() as conn:
            poster_requests.add_title_request(conn, user["id"], title, kind, tid, release_date.strip()[:10], poster_path.strip())
            log(conn, user, "request_title", f"{user['username']}: {' '.join(title.split())} ({poster_requests.LABELS[kind]})")
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go("/requests")
    flash(request, f"Asked for the {poster_requests.LABELS[kind].lower()} poster of {' '.join(title.split())}. "
                   "It isn't in the inventory yet. When a manager adds it, your request connects automatically for any design.")
    return go("/requests")


@app.post("/requests/title/{request_id}/cancel")
def cancel_title_request(request: Request, request_id: int, user=Depends(require_user)):
    with db() as conn:
        try:
            row = poster_requests.get_title_request(conn, request_id)
            if row["user_id"] != user["id"] and not user["is_manager"]:
                raise HTTPException(status_code=403, detail="You can only cancel your own requests.")
            poster_requests.cancel_title_request(conn, request_id)
            log(conn, user, "cancel_title_request", f"{row['display_name']}: {row['title']}")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(request_destination(request))
    flash(request, "Request removed.")
    return go(request_destination(request))


@app.post("/requests/{request_id}/design")
def change_request_design(request: Request, request_id: int, variant_id: str = Form(""), user=Depends(require_user)):
    design_id = int(variant_id) if variant_id.strip().isdigit() else None
    with db() as conn:
        destination = request_destination(request)
        try:
            row = poster_requests.get_request(conn, request_id)
            if row["user_id"] != user["id"] and not user["is_manager"]:
                raise HTTPException(status_code=403, detail="You can only change your own requests.")
            poster_requests.set_design(conn, request_id, design_id)
            log(conn, user, "change_request_design", f"{row['display_name']}: {row['title']} ({poster_requests.LABELS[row['kind']]})")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(destination)
    flash(request, "Design changed. Your place in line is the same.")
    return go(destination)


REQUEST_PAGES = ("/requests/active", "/requests/history", "/requests/former-crew", "/requests")


def request_destination(request: Request) -> str:
    """Actions on requests go back to the request tab they were made from."""
    from urllib.parse import urlparse
    path = urlparse(request.headers.get("referer", "")).path
    return path if path in REQUEST_PAGES else "/requests"


@app.post("/requests/{request_id}/cancel")
def cancel_request(request: Request, request_id: int, user=Depends(require_user)):
    with db() as conn:
        destination = request_destination(request)
        try:
            row = poster_requests.get_request(conn, request_id)
            if row["user_id"] != user["id"] and not user["is_manager"]:
                raise HTTPException(status_code=403, detail="You can only cancel your own requests.")
            poster_requests.cancel(conn, request_id)
            log(conn, user, "cancel_request", f"{row['display_name']}: {row['title']} ({poster_requests.LABELS[row['kind']]})")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(destination)
    flash(request, "Request cancelled.")
    return go(destination)


@app.post("/requests/{request_id}/give")
def give_request(request: Request, request_id: int, variant_id: int = Form(...), user=Depends(require_manager)):
    with db() as conn:
        destination = request_destination(request)
        try:
            row, variant = poster_requests.give(conn, request_id, variant_id)
            log(conn, user, "give_poster", f"{row['display_name']}: {row['title']}, {variant['name']}")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(destination)
    flash(request, f"Marked as given to {row['display_name']}. One copy of {variant['name']} was taken out of stock.")
    return go(destination)


@app.post("/requests/{request_id}/undo")
def undo_request(request: Request, request_id: int, user=Depends(require_manager)):
    with db() as conn:
        destination = request_destination(request)
        try:
            row = poster_requests.get_request(conn, request_id)
            restored = poster_requests.undo_give(conn, request_id)
            log(conn, user, "undo_give_poster", f"{row['display_name']}: {row['title']}")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(destination)
    flash(request, "Back in line, and the copy is back in stock." if restored
          else "Back in line. That poster was deleted, so no copy could be returned to stock.")
    return go(destination)


@app.post("/users/{user_id}/priority")
def set_priority(request: Request, user_id: int, priority: int = Form(...), user=Depends(require_manager)):
    low, high = poster_requests.PRIORITY_RANGE
    if not low <= priority <= high:
        flash(request, f"Priority is a number from {low} (first in line) to {high}.", "error")
        return go("/users")
    with db() as conn:
        target = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        conn.execute("UPDATE users SET priority = ? WHERE id = ?", (priority, user_id))
        log(conn, user, "set_priority", f"{target['username']}: {priority}")
    flash(request, f"Saved. {target['username']} now has priority {priority}.")
    return go("/users")


# ---------- crew accounts (managers only) ----------

@app.get("/users")
def users_page(request: Request, user=Depends(require_manager)):
    with db() as conn:
        people = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY active DESC, display_name")]
    return render(request, "users.html", user, people=people)


@app.post("/users")
def create_user(request: Request, username: str = Form(...), display_name: str = Form(""),
                role: str = Form("crew"), user=Depends(require_manager)):
    username = username.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", username):
        flash(request, "Usernames are 2 to 32 letters, numbers, dots, dashes or underscores.", "error")
        return go("/users")
    role = role if role in ("admin", "manager", "crew") else "crew"
    if role != "crew" and not user["is_admin"]:
        flash(request, "Only an admin can create managers or admins.", "error")
        return go("/users")
    temp = new_temp_password()
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO users (username, display_name, role, password_hash, must_change_password) "
                "VALUES (?, ?, ?, ?, 1)",
                (username, display_name.strip() or username, role, hash_password(temp)),
            )
            log(conn, user, "create_user", f"{username} ({role})")
    except sqlite3.IntegrityError:
        flash(request, f"The username {username} is already taken.", "error")
        return go("/users")
    flash(request, f"Created {username}. Temporary password: {temp}. They choose their own at first sign-in.")
    return go("/users")


@app.post("/users/{user_id}/reset")
def reset_password(request: Request, user_id: int, user=Depends(require_manager)):
    if user_id == user["id"]:
        flash(request, "Use Change password to update your own password.", "error")
        return go("/users")
    temp = new_temp_password()
    with db() as conn:
        target = conn.execute("SELECT username, role FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if target["role"] != "crew" and not user["is_admin"]:
            raise HTTPException(status_code=403, detail="Only an admin can change a manager or admin account.")
        conn.execute("UPDATE users SET password_hash = ?, must_change_password = 1 WHERE id = ?",
                     (hash_password(temp), user_id))
        log(conn, user, "reset_password", target["username"])
    flash(request, f"New temporary password for {target['username']}: {temp}")
    return go("/users")


@app.post("/users/{user_id}/active")
def toggle_active(request: Request, user_id: int, user=Depends(require_manager)):
    if user_id == user["id"]:
        flash(request, "You can't deactivate your own account.", "error")
        return go("/users")
    with db() as conn:
        target = conn.execute("SELECT username, active, role FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if target["role"] != "crew" and not user["is_admin"]:
            raise HTTPException(status_code=403, detail="Only an admin can change a manager or admin account.")
        conn.execute("UPDATE users SET active = 1 - active WHERE id = ?", (user_id,))
        log(conn, user, "reactivate_user" if not target["active"] else "deactivate_user", target["username"])
        if target["active"]:                       # being deactivated: leave every poster line
            dropped = poster_requests.cancel_waiting_for_user(conn, user_id)
            if dropped:
                log(conn, user, "cancel_requests", f"{target['username']}: {dropped} waiting requests removed")
    return go("/users")


@app.post("/users/{user_id}/role")
def change_role(request: Request, user_id: int, role: str = Form(...), user=Depends(require_admin)):
    if user_id == user["id"]:
        flash(request, "You can't change your own role.", "error")
        return go("/users")
    if role not in ("admin", "manager", "crew"):
        flash(request, "Choose admin, manager or crew.", "error")
        return go("/users")
    with db() as conn:
        target = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        log(conn, user, "change_role", f"{target['username']}: {role}")
    flash(request, f"{target['username']} is now {role}.")
    return go("/users")


@app.get("/activity")
def activity(request: Request, user=Depends(require_manager)):
    with db() as conn:
        entries = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200")]
    return render(request, "activity.html", user, entries=entries)
