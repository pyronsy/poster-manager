"""Poster Manager. Every page of the app is a function in this file."""
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import cases, tmdb
from .auth import hash_password, new_temp_password, password_problem, verify_password
from .db import data_dir, db, delete_setting, init_db, log, save_setting
from .status import LABELS, STATUS_ORDER, parse_date, run_status

BASE = Path(__file__).parent
KINDS = {"one_sheet": "One-sheet", "bus_shelter": "Bus shelter"}


def load_secret() -> str:
    """Key that signs login cookies. Taken from SECRET_KEY, or created once and kept in data/."""
    from_env = os.environ.get("SECRET_KEY", "")
    if from_env:
        return from_env
    path = data_dir() / "secret_key"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Poster Manager", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=load_secret(), same_site="lax", max_age=60 * 60 * 24 * 30)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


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


def require_user(request: Request):
    user_id = request.session.get("uid")
    if user_id:
        with db() as conn:
            user = conn.execute("SELECT * FROM users WHERE id = ? AND active = 1", (user_id,)).fetchone()
        if user:
            if user["must_change_password"] and request.url.path != "/password":
                raise HTTPException(status_code=303, headers={"Location": "/password"})
            return user
    raise HTTPException(status_code=303, headers={"Location": "/login"})


def require_manager(user=Depends(require_user)):
    if user["role"] != "manager":
        raise HTTPException(status_code=403, detail="Only managers can do that.")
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
            "INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, 'manager', ?)",
            (username, display_name.strip() or username, hash_password(password)),
        )
        new_user = {"id": cur.lastrowid, "username": username}
        log(conn, new_user, "setup", "First manager account created")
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
def add_movie_form(request: Request, q: str = "", user=Depends(require_user)):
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
              user=Depends(require_user)):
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
    flash(request, f"Added {title}. Now add its poster variants.")
    return go(f"/movies/{movie_id}")


@app.get("/movies/{movie_id}")
def movie_detail(request: Request, movie_id: int, user=Depends(require_user)):
    with db() as conn:
        movie = get_movie(conn, movie_id)
        variants = [dict(r) for r in conn.execute(
            "SELECT * FROM poster_variants WHERE movie_id = ? ORDER BY kind, name", (movie_id,))]
    return render(request, "movie.html", user, movie=movie, variants=variants)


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
    flash(request, f"Deleted {movie['title']}.")
    return go("/")


@app.post("/movies/{movie_id}/variants")
def add_variant(request: Request, movie_id: int, name: str = Form(...), kind: str = Form("one_sheet"),
                copies: int = Form(0), user=Depends(require_user)):
    name = name.strip()
    if not name or kind not in KINDS:
        flash(request, "Give the variant a name (for example, Teaser or Final one-sheet).", "error")
        return go(f"/movies/{movie_id}")
    with db() as conn:
        movie = get_movie(conn, movie_id)
        cur = conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (?, ?, ?, ?)",
                           (movie_id, name, kind, max(0, copies)))
        log(conn, user, "add_variant", f"{movie['title']}: {name} ({KINDS[kind]}), {max(0, copies)} copies")
    return go(f"/movies/{movie_id}#v{cur.lastrowid}")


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
    return go(f"/movies/{movie_id}")


# ---------- setup wizard step 2 and Settings (managers only) ----------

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
    with db() as conn:
        save_setting(conn, "tmdb_api_key", key)
        log(conn, user, "set_tmdb_key", "TMDB key saved")   # the key itself is never logged
    return None, False


@app.get("/setup/tmdb")
def setup_tmdb_form(request: Request, user=Depends(require_manager)):
    return render(request, "setup_tmdb.html", user)


@app.post("/setup/tmdb")
def setup_tmdb_submit(request: Request, api_key: str = Form(""), skip_test: str = Form(""),
                      user=Depends(require_manager)):
    problem, unreachable = apply_tmdb_key(user, api_key, bool(skip_test))
    if problem:
        return render(request, "setup_tmdb.html", user, status_code=400, error=problem, unreachable=unreachable)
    flash(request, "Movie search is ready.")
    return go("/setup/cases")


@app.post("/setup/tmdb/skip")
def setup_tmdb_skip(request: Request, user=Depends(require_manager)):
    flash(request, "Skipped movie search for now. You can still type movies in, or add the key later in Settings.")
    return go("/setup/cases")


def settings_context() -> dict:
    with db() as conn:
        areas = cases.overview(conn)
    return {"tmdb_source": tmdb.key_source(), "tmdb_hint": tmdb.key_hint(), "areas": areas}


@app.get("/settings")
def settings_page(request: Request, user=Depends(require_manager)):
    return render(request, "settings.html", user, **settings_context())


@app.post("/settings/tmdb")
def settings_tmdb_save(request: Request, api_key: str = Form(""), skip_test: str = Form(""),
                       user=Depends(require_manager)):
    problem, unreachable = apply_tmdb_key(user, api_key, bool(skip_test))
    if problem:
        return render(request, "settings.html", user, status_code=400, error=problem, unreachable=unreachable,
                      **settings_context())
    flash(request, "TMDB key saved.")
    return go("/settings")


@app.post("/settings/tmdb/remove")
def settings_tmdb_remove(request: Request, user=Depends(require_manager)):
    with db() as conn:
        delete_setting(conn, "tmdb_api_key")
        log(conn, user, "remove_tmdb_key", "TMDB key removed")
    flash(request, "TMDB key removed.")
    return go("/settings")


@app.post("/settings/cases/{area}")
def settings_cases_save(request: Request, area: str, area_name: str = Form(""), count: int = Form(...),
                        nickname: list[str] = Form(default=[]), user=Depends(require_manager)):
    if area not in cases.AREAS:
        raise HTTPException(status_code=404, detail="Unknown area.")
    if not 0 <= count <= cases.MAX_CASES:
        flash(request, f"Use a number of cases from 0 to {cases.MAX_CASES}.", "error")
        return go(f"/settings#{area}")
    with db() as conn:
        cases.save_area(conn, area, area_name, count, nickname)
        log(conn, user, "update_cases", f"{area}: {count} cases")
    flash(request, "Cases saved.")
    return go(f"/settings#{area}")


@app.get("/setup/cases")
def setup_cases_form(request: Request, user=Depends(require_manager)):
    with db() as conn:
        areas = cases.overview(conn, prefill_defaults=True)
    return render(request, "setup_cases.html", user, areas=areas)


@app.post("/setup/cases")
def setup_cases_submit(request: Request, inside_name: str = Form(""), inside_count: int = Form(...),
                       outdoor_name: str = Form(""), outdoor_count: int = Form(...),
                       user=Depends(require_manager)):
    wanted = {"inside": (inside_name, inside_count), "outdoor": (outdoor_name, outdoor_count)}
    if any(not 0 <= count <= cases.MAX_CASES for _, count in wanted.values()):
        flash(request, f"Use a number of cases from 0 to {cases.MAX_CASES}.", "error")
        return go("/setup/cases")
    with db() as conn:
        for area, (name, count) in wanted.items():
            cases.save_area(conn, area, name, count)
            log(conn, user, "update_cases", f"{area}: {count} cases")
    flash(request, "Setup is finished. Add your first movie.")
    return go("/")


@app.post("/setup/cases/skip")
def setup_cases_skip(request: Request, user=Depends(require_manager)):
    flash(request, "Setup is finished. You can set up your poster cases any time in Settings.")
    return go("/")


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
    role = role if role in ("manager", "crew") else "crew"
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
        target = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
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
        target = conn.execute("SELECT username, active FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        conn.execute("UPDATE users SET active = 1 - active WHERE id = ?", (user_id,))
        log(conn, user, "reactivate_user" if not target["active"] else "deactivate_user", target["username"])
    return go("/users")


@app.get("/activity")
def activity(request: Request, user=Depends(require_manager)):
    with db() as conn:
        entries = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200")]
    return render(request, "activity.html", user, entries=entries)
