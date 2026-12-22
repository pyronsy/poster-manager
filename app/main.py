"""Poster Manager. Every page of the app is a function in this file."""
import hashlib
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from starlette.responses import Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import archive, cases, config, design, images, layouts, mailer, poster_requests, storage, tmdb, vision
from .auth import hash_password, new_temp_password, password_problem, verify_password
from .db import data_dir, db, init_db, log
from .status import LABELS, STATUS_ORDER, parse_date, run_status

BASE = Path(__file__).parent
KINDS = dict(poster_requests.LABELS)       # kind key -> label, in the order shown in the pick lists


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(storage.describe(), flush=True)        # shows up in `docker compose logs`
    init_db()
    purge_unverified()
    refresh_pull_dates()
    try:
        config.ensure_file()
    except config.ConfigError as err:
        print(f"[poster-manager] {err}", flush=True)
    images.sweep()          # tidy up any picture left behind by an interrupted delete
    yield


app = FastAPI(title="Poster Manager", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.load_secret(), same_site="lax", max_age=60 * 60 * 24 * 30,
                   https_only=os.environ.get("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes"))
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
templates.env.globals["mail_security"] = mailer.SECURITY


def signup_open() -> bool:
    return bool(config.get("allow_signup"))


templates.env.globals["signup_open"] = signup_open


# ---------- small helpers ----------

def go(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def flash(request: Request, text: str, kind: str = "ok") -> None:
    """Show a message at the top of the next page."""
    request.session["flash"] = {"text": text, "kind": kind}


def design_brand() -> str:
    """The name in the top bar when an admin hasn't chosen one."""
    return ""


def render(request: Request, name: str, user=None, status_code: int = 200, **context):
    context["user"] = user
    context["flash"] = request.session.pop("flash", None)
    context["kinds"] = KINDS
    context["storage_warning"] = storage.warning() if user is not None and user["is_manager"] else None
    with db() as conn:
        context["page_design"] = design.Page(design.effective(conn, user["id"] if user is not None else None),
                                             design_brand(), design.has_logo(conn))
    if user is not None:
        with db() as conn:
            waiting = poster_requests.notifications_for(conn, user["id"])
        context["notification_count"] = len(waiting["ready"]) + len(waiting["confirm"]) + len(waiting["closed"]) + len(waiting["swap"])
        context["notification_confirm"] = len(waiting["confirm"])           # posters given to the person that they haven't accepted
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def has_users() -> bool:
    with db() as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0


def needs_setup() -> bool:
    """A brand-new install: nobody has an account yet."""
    return not has_users()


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
            user = conn.execute("SELECT * FROM users WHERE id = ? AND active = 1 AND verified = 1", (user_id,)).fetchone()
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


# ---------- email settings, shared by sign-up, first-time setup and Settings ----------

def mail_fields(public_url: str = Form(""), smtp_host: str = Form(""), smtp_port: str = Form("587"),
                smtp_security: str = Form("starttls"), smtp_user: str = Form(""), smtp_password: str = Form(""),
                smtp_from: str = Form("")) -> dict:
    return {"public_url": public_url, "smtp_host": smtp_host, "smtp_port": smtp_port, "smtp_security": smtp_security,
            "smtp_user": smtp_user, "smtp_password": smtp_password, "smtp_from": smtp_from}


def check_mail(mail: dict, email: str, skip_test: bool, keep_password: str = ""):
    """Validate the mail-server fields and send a test email to `email`. Returns (settings, problem)."""
    settings, problem = mailer.clean(mail, keep_password)
    if problem or not settings["smtp_host"] or skip_test:
        return settings, problem
    try:
        mailer.send(settings, email, "Poster Manager test email",
                    "This is a test. If you can read it, Poster Manager can send password-reset emails.")
    except mailer.MailError as err:
        return settings, f"{err} Fix the email server details, or tick \u201cSave even if the test email fails\u201d."
    return settings, None


def reset_token(row) -> str:
    """Make a one-hour reset link for this user, replacing any earlier one. Kept as a hash, so the database can't be used to reset anyone."""
    token = secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
        conn.execute("INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?, ?, datetime('now', '+1 hour'))",
                     (hashlib.sha256(token.encode()).hexdigest(), row["id"]))
    return token


MAX_FAILED = 3
UNVERIFIED_DAYS = 7        # a self-made account nobody verifies in this long is deleted
UNVERIFIED_LIMIT = 25      # most waiting self-made accounts at once; after that only a manager or admin can add people
PENDING = f"Your account is waiting for a manager or admin to verify it. Unverified accounts are deleted after {UNVERIFIED_DAYS} days."


def refresh_pull_dates() -> None:
    """Titles that have opened and left the locked layouts get their pull date set automatically,
    then pulled titles with nothing left to do are moved to the archive."""
    with db() as conn:
        layouts.auto_pull_dates(conn)
        archive.sweep(conn)


def purge_unverified() -> int:
    """Delete self-made accounts that waited too long. Returns how many went."""
    with db() as conn:
        return conn.execute("DELETE FROM users WHERE verified = 0 AND created_at <= datetime('now', ?)",
                            (f"-{UNVERIFIED_DAYS} days",)).rowcount


def unverified_count() -> int:
    purge_unverified()
    with db() as conn:
        return conn.execute("SELECT COUNT(*) FROM users WHERE verified = 0").fetchone()[0]
LOCKED_CREW = ("This account is locked after 3 wrong passwords. Ask an admin to unlock it and reset your password.")
LOCKED_NO_MAIL = ("This admin account is locked after 3 wrong passwords, and no email can be sent for it. "
                  "Ask whoever runs this server to unlock it (see the README, \u201cLocked out\u201d).")


def locked_notice(row) -> str:
    """The message for a locked account. For an admin it also emails a reset link (at most one every 5 minutes)."""
    if row["role"] != "admin":
        return LOCKED_CREW
    settings = mailer.current()
    if not row["email"] or not mailer.configured(settings):
        return LOCKED_NO_MAIL
    masked = row["email"][0] + "***@" + row["email"].split("@", 1)[1]
    with db() as conn:
        recent = conn.execute("SELECT 1 FROM password_resets WHERE user_id = ? AND created_at > datetime('now', '-5 minutes')",
                              (row["id"],)).fetchone()
    if recent:
        return f"This admin account is locked. A reset link was emailed to {masked} a moment ago. Check your inbox."
    token = reset_token(row)
    link = f"{settings['public_url']}/reset?{urlencode({'token': token})}"
    try:
        mailer.send(settings, row["email"], "Reset your Poster Manager password",
                    f"Your Poster Manager account ({row['username']}) was locked after 3 wrong passwords.\n\n"
                    f"Choose a new password here. The link works once and expires in 1 hour:\n{link}\n\n"
                    "If this wasn't you, you can ignore this email: nobody can sign in to the account until the password is reset.")
    except mailer.MailError:
        with db() as conn:
            conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
        return "This admin account is locked, and the reset email couldn't be sent. Ask whoever runs this server to check the email settings."
    with db() as conn:
        log(conn, {"id": row["id"], "username": row["username"]}, "reset_link_sent", "Locked account: reset link emailed")
    return f"This admin account is locked after 3 wrong passwords. A reset link was emailed to {masked}. It works once for an hour."


# ---------- first-time setup, sign in, sign out ----------

@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/setup")
def setup_form(request: Request):
    if not needs_setup():
        return go("/login")
    return render(request, "setup.html")


@app.post("/setup")
def setup_submit(request: Request, username: str = Form(...), display_name: str = Form(""),
                 password: str = Form(...), email: str = Form(""), skip_test: str = Form(""),
                 mail: dict = Depends(mail_fields)):
    if not needs_setup():
        return go("/login")
    username, email = username.strip(), email.strip()
    problem = password_problem(password)
    settings = None
    if not username:
        problem = "Choose a username."
    elif not mailer.valid_email(email):
        problem = "Enter your email address. Password-reset links for admins are sent there."
    elif not problem:
        settings, problem = check_mail(mail, email, bool(skip_test))
    if problem:
        return render(request, "setup.html", status_code=400, error=problem, username=username,
                      display_name=display_name, email=email, mail=mail)
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, display_name, role, password_hash, email) VALUES (?, ?, 'admin', ?, ?)",
            (username, display_name.strip() or username, hash_password(password), email),
        )
        new_user = {"id": cur.lastrowid, "username": username}
        log(conn, new_user, "setup", "First admin account created")
    if settings and settings["smtp_host"]:
        config.ensure_file()
        config.save(**settings)
    request.session.clear()
    request.session["uid"] = new_user["id"]
    return go("/setup/tmdb")


SAME_ANSWER = "Wrong username or password."


@app.get("/login")
def login_form(request: Request):
    if needs_setup():
        return go("/setup")
    return render(request, "login.html")


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    row, error, locked_row = None, SAME_ANSWER, None
    purge_unverified()
    with db() as conn:
        found = conn.execute("SELECT * FROM users WHERE username = ? AND active = 1", (username.strip(),)).fetchone()
        if found is not None and found["locked"]:
            locked_row = found                                   # no password is checked until it is reset
        elif found is not None and verify_password(password, found["password_hash"]):
            row = found
            if found["failed_logins"]:
                conn.execute("UPDATE users SET failed_logins = 0 WHERE id = ?", (found["id"],))
            if not found["verified"]:
                row, error = None, PENDING             # right password, but a manager or admin hasn't approved the account yet
        elif found is not None:
            conn.execute("UPDATE users SET failed_logins = failed_logins + 1, "
                         "locked = CASE WHEN failed_logins + 1 >= ? THEN 1 ELSE 0 END WHERE id = ?", (MAX_FAILED, found["id"]))
            after = conn.execute("SELECT * FROM users WHERE id = ?", (found["id"],)).fetchone()
            if after["locked"]:
                locked_row = after
                log(conn, {"id": after["id"], "username": after["username"]}, "locked", f"{MAX_FAILED} wrong passwords")
    if locked_row is not None:
        error = locked_notice(locked_row)
    if row is None:
        return render(request, "login.html", status_code=401, error=error, username=username)
    request.session.clear()
    request.session["uid"] = row["id"]
    return go("/")


def reset_lookup(token: str):
    """The user a reset token belongs to or None when it is wrong, used or expired."""
    with db() as conn:
        return conn.execute(
            "SELECT u.* FROM password_resets r JOIN users u ON u.id = r.user_id "
            "WHERE r.token_hash = ? AND r.expires_at > datetime('now') AND u.active = 1",
            (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()


BAD_LINK = "This reset link isn't valid any more. Links work once and expire after an hour. Try signing in again to get a new one."


@app.get("/reset")
def reset_form(request: Request, token: str = ""):
    row = reset_lookup(token)
    if row is None:
        response = render(request, "login.html", status_code=400, error=BAD_LINK)
    else:
        response = render(request, "reset.html", token=token, username=row["username"])
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/reset")
def reset_submit(request: Request, token: str = Form(""), new: str = Form(...), confirm: str = Form(...)):
    row = reset_lookup(token)
    if row is None:
        return render(request, "login.html", status_code=400, error=BAD_LINK)
    problem = "The two passwords don't match." if new != confirm else password_problem(new)
    if problem:
        return render(request, "reset.html", status_code=400, error=problem, token=token, username=row["username"])
    with db() as conn:
        conn.execute("UPDATE users SET password_hash = ?, must_change_password = 0, locked = 0, failed_logins = 0 WHERE id = ?",
                     (hash_password(new), row["id"]))
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
        log(conn, {"id": row["id"], "username": row["username"]}, "reset_password_by_email", "Password reset with the emailed link")
    flash(request, "Your password is changed. Sign in with it now.")
    return go("/login")


@app.get("/signup")
def signup_form(request: Request):
    if not signup_open():
        return go("/login")
    return render(request, "signup.html", full=unverified_count() >= UNVERIFIED_LIMIT)


@app.post("/signup")
def signup_submit(request: Request, username: str = Form(""), display_name: str = Form(""), password: str = Form(""),
                  confirm: str = Form("")):
    """Anyone can make their own crew account. Managers and admins are still made by an admin."""
    if not signup_open():
        return go("/login")
    username = username.strip()
    if unverified_count() >= UNVERIFIED_LIMIT:
        return render(request, "signup.html", status_code=403, full=True)
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", username):
        problem = "Usernames are 2 to 32 letters, numbers, dots, dashes or underscores."
    elif password != confirm:
        problem = "The two passwords don't match."
    else:
        problem = password_problem(password)
    if not problem:
        try:
            with db() as conn:
                cur = conn.execute("INSERT INTO users (username, display_name, role, password_hash, verified) VALUES (?, ?, 'crew', ?, 0)",
                                   (username, display_name.strip()[:60] or username, hash_password(password)))
                log(conn, {"id": cur.lastrowid, "username": username}, "signup", "Created their own crew account")
        except sqlite3.IntegrityError:
            problem = f"The username {username} is already taken."
    if problem:
        return render(request, "signup.html", status_code=400, error=problem, username=username, display_name=display_name)
    flash(request, f"Account created. A manager or admin has to verify it before you can sign in; it is deleted after {UNVERIFIED_DAYS} days if nobody does.")
    return go("/login")


@app.post("/users/{user_id}/verify")
def verify_user(request: Request, user_id: int, user=Depends(require_manager)):
    with db() as conn:
        target = conn.execute("SELECT username, verified FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if not target["verified"]:
            conn.execute("UPDATE users SET verified = 1 WHERE id = ?", (user_id,))
            log(conn, user, "verify_user", target["username"])
    flash(request, f"{target['username']} is verified and can sign in.")
    return go("/users")


@app.post("/users/{user_id}/reject")
def reject_user(request: Request, user_id: int, user=Depends(require_manager)):
    with db() as conn:
        target = conn.execute("SELECT username, verified FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None or target["verified"]:
            raise HTTPException(status_code=404, detail="No waiting account with that id.")
        conn.execute("DELETE FROM users WHERE id = ? AND verified = 0", (user_id,))
        log(conn, user, "reject_user", target["username"])
    flash(request, f"Removed the waiting account {target['username']}.")
    return go("/users")


@app.post("/settings/signup")
def settings_signup(request: Request, allow: str = Form(""), user=Depends(require_admin)):
    try:
        config.save(allow_signup=bool(allow))
    except config.ConfigError as err:
        flash(request, str(err), "error")
        return go("/settings#signup")
    with db() as conn:
        log(conn, user, "signup_setting", "open" if allow else "closed")
    flash(request, "Anyone can now create a crew account." if allow else "Self sign-up is turned off.")
    return go("/settings#signup")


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


@app.post("/profile/name")
def profile_name(request: Request, display_name: str = Form(""), user=Depends(require_user)):
    name = " ".join(display_name.split())
    if not name:
        problem = "Enter the name you want shown."
    elif len(name) > 60:
        problem = "Names can be up to 60 characters."
    elif any(not ch.isprintable() for ch in name):
        problem = "That name has characters that can't be shown."
    else:
        problem = None
    if problem:
        return _profile_page(request, user, status_code=400, error=problem)
    if name != user["display_name"]:
        with db() as conn:
            conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, user["id"]))
            log(conn, user, "change_name", f"{user['display_name']} to {name}")
    flash(request, "Name saved.")
    return go("/profile")


@app.post("/profile/email")
def profile_email(request: Request, email: str = Form(""), current: str = Form(""), user=Depends(require_user)):
    email = email.strip()
    if not verify_password(current, user["password_hash"]):
        problem = "The current password isn't right."
    elif not mailer.valid_email(email):
        problem = "Enter a valid email address."
    else:
        problem = None
    if problem:
        return _profile_page(request, user, status_code=400, error=problem)
    with db() as conn:
        conn.execute("UPDATE users SET email = ? WHERE id = ?", (email, user["id"]))
        log(conn, user, "change_email", email)
    flash(request, "Email address saved.")
    return go("/profile")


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
    refresh_pull_dates()
    with db() as conn:
        rows = conn.execute(
            """SELECT m.*, COALESCE(SUM(v.copies), 0) AS total
               FROM movies m LEFT JOIN poster_variants v ON v.movie_id = m.id
               WHERE m.archived_at IS NULL GROUP BY m.id"""
        ).fetchall()
        shown = {}                      # the picture for each movie: its first design that is in stock (one-sheets first)
        for v in conn.execute("""SELECT movie_id, image_file, image_url FROM poster_variants WHERE copies > 0
                                 ORDER BY CASE kind WHEN 'one_sheet' THEN 0 ELSE 1 END, id"""):
            shown.setdefault(v["movie_id"], dict(v))
    movies = []
    for row in rows:
        movie = dict(row)
        design = shown.get(movie["id"])
        movie["thumb"] = image_src(design, movie) if design else ""        # nothing in stock, no picture
        movie["status"] = run_status(movie["release_date"], movie["pull_date"])
        movie["status_label"] = LABELS[movie["status"]]
        movies.append(movie)
    movies.sort(key=lambda m: (STATUS_ORDER.index(m["status"]), m["release_date"] or "9999", m["title"].lower()))
    awaiting = [m for m in movies if m["total"] == 0 and m["status"] != "pull_now"]
    stocked = [m for m in movies if m not in awaiting]
    return render(request, "inventory.html", user, stocked=stocked, awaiting=awaiting,
                  tmdb_ready=tmdb.configured())


@app.get("/archive")
def archive_page(request: Request, user=Depends(require_manager)):
    refresh_pull_dates()
    with db() as conn:
        movies = archive.archived(conn)
        history = archive.request_history(conn, [m["id"] for m in movies])
    for movie in movies:
        movie["status_label"] = LABELS[run_status(movie["release_date"], movie["pull_date"])]
        movie["history"] = history[movie["id"]]
    return render(request, "archive.html", user, movies=movies)


@app.post("/movies/{movie_id}/archive")
def archive_movie(request: Request, movie_id: int, user=Depends(require_manager)):
    with db() as conn:
        movie = get_movie(conn, movie_id)
        archive.archive(conn, user, movie)
    flash(request, f"{movie['title']} moved to the archive.")
    return go("/archive")


@app.post("/movies/{movie_id}/restore")
def restore_movie(request: Request, movie_id: int, user=Depends(require_manager)):
    with db() as conn:
        movie = get_movie(conn, movie_id)
        archive.restore(conn, user, movie)
    flash(request, f"{movie['title']} is back in the inventory. It stays there until someone archives it again.")
    return go(f"/movies/{movie_id}")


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


def photo_context(**extra) -> dict:
    return {"vision_ready": vision.configured(), "tmdb_ready": tmdb.configured(), "used": vision.used(),
            "limit": vision.limit(), "searched": False, "results": [], "guesses": [], "error": None, **extra}


@app.get("/movies/add/photo")
def add_by_photo_form(request: Request, user=Depends(require_manager)):
    return render(request, "photo.html", user, **photo_context())


@app.post("/movies/add/photo")
def add_by_photo(request: Request, photo: UploadFile = File(...), user=Depends(require_manager)):
    data = photo.file.read(vision.MAX_PHOTO + 1)
    problem, outcome = None, None
    if not vision.configured() or not tmdb.configured():
        problem = "Photo search needs both the Google Cloud Vision key and the TMDB key. An admin can add them in Settings."
    elif not data:
        problem = "Choose a photo first."
    elif len(data) > vision.MAX_PHOTO:
        problem = "That photo is too large (the limit is 7 MB). Take it again at a lower quality, or let the page shrink it first."
    elif images.sniff(data) is None:
        problem = "That isn't a JPEG, PNG, GIF or WebP picture."
    else:
        try:
            outcome = vision.identify(data)
        except (vision.VisionError, tmdb.TMDBError) as err:
            problem = str(err)
    if outcome is not None:
        with db() as conn:
            log(conn, user, "photo_search", f"{len(outcome['movies'])} possible movies")
    return render(request, "photo.html", user, status_code=400 if problem else 200,
                  **photo_context(error=problem, searched=outcome is not None,
                                  results=(outcome or {}).get("movies", []), guesses=(outcome or {}).get("guesses", []),
                                  photo_images=(outcome or {}).get("images", [])))


@app.post("/movies/add")
def add_movie(request: Request, title: str = Form(...), release_date: str = Form(""),
              tmdb_id: str = Form(""), popularity: float = Form(0), poster_path: str = Form(""),
              photo_image: list[str] = Form(default=[]), copies: int = Form(1), user=Depends(require_manager)):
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
            existing = conn.execute("SELECT id, archived_at FROM movies WHERE tmdb_id = ?", (tid,)).fetchone()
            if existing:
                if photo_image:                      # the same poster photographed again: count it, don't duplicate the design
                    return add_photo_design(request, user, existing["id"], photo_image, copies, title, new_movie=False)
                flash(request, f"{title} is already in the " + ("archive. Bring it back from its page if you need it." if existing["archived_at"] and user["is_manager"] else "inventory."))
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
    if photo_image:
        return add_photo_design(request, user, movie_id, photo_image, copies, title, new_movie=True, connected=connected)
    flash(request, f"Added {title}. Now add its poster variants."
          + (f" {connected} waiting request{'s' if connected != 1 else ''} for this title {'were' if connected != 1 else 'was'} connected (any design)." if connected else ""))
    return go(f"/movies/{movie_id}")


def add_photo_design(request: Request, user, movie_id: int, links: list, copies: int, title: str,
                     new_movie: bool, connected: int = 0):
    """After a photo search: keep the picture Google matched as a poster design of this movie, with the copies on hand.
    A design that already uses one of those pictures just gets the copies added."""
    links = [link for link in (clean_image_url(x)[0] for x in links[:3]) if link]
    copies = max(0, min(copies, 999))
    with db() as conn:
        same = conn.execute(f"SELECT id FROM poster_variants WHERE movie_id = ? AND image_url IN ({','.join('?' * len(links))})",
                            [movie_id, *links]).fetchone() if links else None
        if same:
            conn.execute("UPDATE poster_variants SET copies = copies + ? WHERE id = ?", (copies, same["id"]))
            log(conn, user, "adjust_count", f"{title}: +{copies} from a photo of the same design")
            flash(request, f"{title} is already in the inventory. Added {copies} to the design that uses the same picture.")
            return go(f"/movies/{movie_id}#v{same['id']}")
        cur = conn.execute("INSERT INTO poster_variants (movie_id, name, kind, copies) VALUES (?, 'From photo', 'one_sheet', ?)",
                           (movie_id, copies))
        variant_id = cur.lastrowid
        log(conn, user, "add_variant", f"{title}: From photo (One-sheet), {copies} copies")
    saved, last_problem = False, "Google didn't find a picture link for that poster."
    for link in links:
        last_problem = apply_variant_image(user, variant_id, link)
        if not last_problem:
            saved = True
            break
    note = f" {connected} waiting request{'s' if connected != 1 else ''} connected (any design)." if connected else ""
    lead = f"Added {title}" if new_movie else f"{title} was already in the inventory; added a new design"
    if saved:
        flash(request, f"{lead} with the matched picture saved on a new design called \u201cFrom photo\u201d ({copies} on hand). Rename it on this page.{note}")
    else:
        flash(request, f"{lead} and a design called \u201cFrom photo\u201d ({copies} on hand), but no picture was saved. {last_problem}{note}", "error")
    return go(f"/movies/{movie_id}#v{variant_id}")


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
    return {"vision_source": vision.key_source(), "vision_hint": vision.key_hint(), "vision_used": vision.used(),
            "vision_limit": vision.limit(), "mail": mailer.current(), "mail_saved": bool(config.get("smtp_password")), "tmdb_source": tmdb.key_source(), "tmdb_hint": tmdb.key_hint(), "areas": areas,
            "tuning": tuning, "config_problem": config.problem(), "storage": storage.status(),
            "star_choices": cases.STAR_CHOICES}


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


@app.post("/settings/vision")
def settings_vision_save(request: Request, api_key: str = Form(""), monthly_limit: str = Form(""),
                         user=Depends(require_admin)):
    key = api_key.strip()
    if key and not re.fullmatch(r"[A-Za-z0-9_\-]{20,100}", key):
        problem = "That doesn't look like a Google Cloud API key. Copy it again from Google Cloud (APIs & Services, Credentials)."
    elif monthly_limit.strip() and not (monthly_limit.strip().isdigit() and int(monthly_limit) <= 100000):
        problem = "Enter the monthly limit as a whole number."
    elif not key and not vision.configured():
        problem = "Enter the Google Cloud Vision key."
    else:
        problem = None
    if problem:
        return render(request, "settings.html", user, status_code=400, error=problem, **settings_context())
    changes = {}
    if key:
        changes["vision_api_key"] = key
    if monthly_limit.strip():
        changes["vision_monthly_limit"] = int(monthly_limit)
    try:
        config.save(**changes)
    except config.ConfigError as err:
        flash(request, str(err), "error")
        return go("/settings#photo")
    with db() as conn:
        log(conn, user, "update_vision", ("key and " if key else "") + "monthly limit")
    flash(request, "Photo search settings saved.")
    return go("/settings#photo")


@app.post("/settings/vision/remove")
def settings_vision_remove(request: Request, user=Depends(require_admin)):
    config.save(vision_api_key="")
    with db() as conn:
        log(conn, user, "remove_vision", "Google Cloud Vision key removed")
    flash(request, "Google Cloud Vision key removed. Photo search is off.")
    return go("/settings#photo")


@app.post("/settings/email")
def settings_email_save(request: Request, skip_test: str = Form(""), mail: dict = Depends(mail_fields),
                        user=Depends(require_admin)):
    settings, problem = mailer.clean(mail, config.get("smtp_password"))
    if not problem and settings["smtp_host"]:
        if not user["email"]:
            problem = "Add your own email address on your profile first. The test email is sent there."
        else:
            settings, problem = check_mail(mail, user["email"], bool(skip_test), config.get("smtp_password"))
    if problem:
        ctx = settings_context()
        ctx["mail"] = {**settings, "smtp_password": ""}
        return render(request, "settings.html", user, status_code=400, error=problem, **ctx)
    try:
        config.save(**settings)
    except config.ConfigError as err:
        flash(request, str(err), "error")
        return go("/settings#email")
    with db() as conn:
        log(conn, user, "update_email_server", settings["smtp_host"] or "removed")
    flash(request, "Email server saved. A test email was sent to you." if settings["smtp_host"] and not skip_test
          else "Email server saved." if settings["smtp_host"] else "Email server removed.")
    return go("/settings#email")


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
                        nickname: list[str] = Form(default=[]), stars: list[str] = Form(default=[]),
                        user=Depends(require_admin)):
    if area not in cases.AREAS:
        raise HTTPException(status_code=404, detail="Unknown area.")
    if not 0 <= count <= cases.MAX_CASES:
        flash(request, f"Use a number of cases from 0 to {cases.MAX_CASES}.", "error")
        return go(f"/settings#{area}")
    try:
        with db() as conn:
            cases.save_area(conn, area, area_name, count, nickname, stars if area == "inside" else None)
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


# ---------- weekly layout ----------

def layout_url(start: date) -> str:
    return f"/layout?week={start.isoformat()}"


@app.get("/layout")
def layout_page(request: Request, week: str = "", user=Depends(require_manager)):
    start = layouts.week_start_of(week)
    view = {}
    with db() as conn:
        configured = cases.is_configured(conn)
        layout = layouts.find(conn, start)
        if layout and configured:
            view = layouts.build_view(conn, layout, max(date.today(), start))
    return render(request, "layout.html", user, start=start.isoformat(), label=layouts.week_label(start),
                  prev_week=(start - timedelta(days=7)).isoformat(), next_week=(start + timedelta(days=7)).isoformat(),
                  configured=configured, layout=dict(layout) if layout else None, **view)


@app.get("/layout/print")
def layout_print(request: Request, week: str = "", user=Depends(require_manager)):
    """A plain list for printing: each case and the title of the movie in it. Nothing else."""
    start = layouts.week_start_of(week)
    view = {}
    with db() as conn:
        layout = layouts.find(conn, start)
        if layout and cases.is_configured(conn):
            view = layouts.build_view(conn, layout, max(date.today(), start))
    areas = [{"name": a["name"], "cases": [{"position": c["position"], "nickname": c["nickname"],
                                            "title": c["variant"]["title"] if c["variant"] else ""} for c in a["cases"]]}
             for a in view.get("areas", [])]
    return render(request, "layout_print.html", user, label=layouts.week_label(start), areas=areas, total=sum(len(a["cases"]) for a in areas),
                  back=layout_url(start), has_layout=bool(view))


@app.post("/layout/suggest")
def layout_suggest(request: Request, week: str = Form(""), other_kinds: str = Form(""), user=Depends(require_manager)):
    start = layouts.week_start_of(week)
    with db() as conn:
        if not cases.is_configured(conn):
            flash(request, "Set up your poster cases first.", "error")
            return go("/settings#cases")
        try:
            layouts.suggest(conn, start, other_kinds=bool(other_kinds))
        except layouts.LockedError:
            flash(request, "That week is locked. Unlock it to get a new suggestion.", "error")
            return go(layout_url(start))
        log(conn, user, "suggest_layout", layouts.week_label(start) + (", including non one-sheets" if other_kinds else ""))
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
    refresh_pull_dates()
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
                             "designs": [v for v in all_designs if v["movie_id"] == movie_id and v["kind"] == kind
                                         and ((v["id"] == entry["variant_id"] and not entry.get("design_gone")) or v["id"] in entry["change_to"])],
                             "order": (STATUS_ORDER.index(status), movie["title"].lower())})
        for entry in queue["given"]:
            if entry["user_id"] == user["id"] and not entry["received_at"]:      # confirmed ones live in the archive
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


@app.get("/notifications")
def notifications(request: Request, user=Depends(require_user)):
    refresh_pull_dates()
    with db() as conn:
        items = poster_requests.notifications_for(conn, user["id"])
    return render(request, "notifications.html", user, **items)


@app.post("/notifications/{request_id}/accept")
def accept_poster(request: Request, request_id: int, user=Depends(require_user)):
    try:
        with db() as conn:
            row = poster_requests.receive(conn, request_id, user["id"])
            log(conn, user, "confirm_received", f"{row['title']} ({poster_requests.LABELS[row['kind']]})")
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go("/notifications")
    flash(request, f"Thanks. {row['title']} is confirmed as received and moved to Request History.")
    return go("/notifications")


@app.get("/requests/active")
def active_requests(request: Request, user=Depends(require_manager)):
    refresh_pull_dates()
    with db() as conn:
        queues = poster_requests.queues_for(conn)
        movies = {r["id"]: dict(r) for r in conn.execute("SELECT id, title, tmdb_id, release_date, pull_date FROM movies")}
        variants = [dict(r) for r in conn.execute("SELECT * FROM poster_variants ORDER BY name COLLATE NOCASE")]
        stocked_before = {(r["movie_id"], r["kind"]) for r in conn.execute("SELECT movie_id, kind FROM stocked_history")}
    rows = []
    for (movie_id, kind), queue in queues.items():
        movie = movies.get(movie_id)
        if movie is None:
            continue
        designs = [v for v in variants if v["movie_id"] == movie_id and v["kind"] == kind]
        names = {v["id"]: v["name"] for v in designs}
        voidable = (movie_id, kind) not in stocked_before
        for entry in queue["waiting"]:
            rows.append({**entry, "voidable": voidable, "title": movie["title"],
                         "pulled": run_status(movie["release_date"], movie["pull_date"]) == "pull_now", "unlinked": movie["tmdb_id"] is None, "kind_label": poster_requests.LABELS[kind],
                         "design_name": names.get(entry["variant_id"]),
                         "designs": [v for v in designs if (v["id"] == entry["variant_id"] and not entry.get("design_gone")) or v["id"] in entry["change_to"]],
                         "give_block": poster_requests.give_block(movie["pull_date"]),
                         "options": [v for v in designs if v["copies"] > 0 and v["id"] in entry["open_designs"]],
                         "pick": entry["gets_variant_id"] or entry["variant_id"]})
    rows.sort(key=lambda r: (r["title"].lower(), r["kind"], r["position"]))
    with db() as conn:
        titles = poster_requests.waiting_titles(conn)
        unconfirmed = [r for r in poster_requests.listing(conn, ("given",), order="r.resolved_at DESC, r.id DESC") if not r["received_at"]]
    pulled_rows = [r for r in rows if r["pulled"]]
    other_rows = [r for r in rows if not r["pulled"]]
    return render(request, "requests_active.html", user, rows=rows, pulled_rows=pulled_rows, other_rows=other_rows,
                  titles=titles, unconfirmed=unconfirmed)


# ---------- page design ----------

def _design_page(request, user, name, status_code=200, **extra):
    with db() as conn:
        site = design.site(conn)
        mine = design.personal(conn, user["id"])
        logo = design.has_logo(conn)
        base = design.effective(conn, None)         # what the site shows; the live preview falls back to it
    preview = {"css": design.all_css(), "base": {k: base[k] for k in ("theme", "accent", "font", "density", "width", "view")}
               | {"columns": base.get("columns", []), "sections": base.get("sections", {})},
               "pages": {page: [part[0] for part in info[1]] for page, info in design.SECTIONS.items()}}
    return render(request, name, user, status_code=status_code, d=design, site=site, mine=mine, logo=logo,
                  allow_user=site.get("allow_user", True), preview=preview, **extra)


@app.get("/design")
def design_page(request: Request, user=Depends(require_user)):
    return _design_page(request, user, "design.html")


@app.post("/design")
async def design_save(request: Request, user=Depends(require_user)):
    form = await request.form()
    with db() as conn:
        if not design.site(conn).get("allow_user", True):
            raise HTTPException(status_code=403, detail="An admin has turned off personal page design.")
        design.save_personal(conn, user["id"], design.from_form(form, False, design.personal(conn, user["id"])))
    flash(request, "Your page design is saved.")
    return go("/design")


@app.post("/design/reset")
def design_reset(request: Request, user=Depends(require_user)):
    with db() as conn:
        design.save_personal(conn, user["id"], {})
    flash(request, "Your page design is back to the site's.")
    return go("/design")


@app.get("/design/site")
def design_site_page(request: Request, user=Depends(require_admin)):
    return _design_page(request, user, "design_site.html")


@app.post("/design/site")
async def design_site_save(request: Request, user=Depends(require_admin)):
    form = await request.form()
    with db() as conn:
        design.save_site(conn, design.from_form(form, True, {}))
        log(conn, user, "design", "Changed the site page design")
    flash(request, "The site page design is saved. It applies to everyone who hasn't chosen their own.")
    return go("/design/site")


@app.post("/design/site/logo")
async def design_logo_save(request: Request, user=Depends(require_admin)):
    form = await request.form()
    upload = form.get("logo")
    raw = await upload.read() if upload is not None and hasattr(upload, "read") else b""
    with db() as conn:
        problem = design.save_logo(conn, raw)
        if not problem:
            log(conn, user, "design", "Changed the logo")
    if problem:
        flash(request, problem, "error")
    else:
        flash(request, "Logo saved.")
    return go("/design/site")


@app.post("/design/site/logo/remove")
def design_logo_remove(request: Request, user=Depends(require_admin)):
    with db() as conn:
        design.remove_logo(conn)
        log(conn, user, "design", "Removed the logo")
    flash(request, "Logo removed.")
    return go("/design/site")


@app.get("/design/logo")
def design_logo():
    with db() as conn:
        found = design.logo(conn)
    if not found:
        raise HTTPException(status_code=404, detail="No logo.")
    kind, raw = found
    return Response(raw, media_type=kind, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache",
                                                    "Content-Security-Policy": "default-src 'none'"})


@app.get("/requests/history")
def request_history(request: Request, user=Depends(require_user)):
    with db() as conn:
        rows = [r for r in poster_requests.listing(conn, ("given",), order="r.received_at DESC, r.id DESC") if r["received_at"]]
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


def request_time(value: str, user, clock: str = ""):
    """For admins entering a request that was made before this app was used: when it was really made.
    Returns (UTC time text or None, problem or None). The date, and the time if given, are the server's local time.
    A date with no time gets the current time of day; no date at all means now."""
    value, clock = value.strip(), clock.strip()
    if not value:
        return None, None
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Only an admin can set the date of a request.")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        value += "T" + (clock if clock else datetime.now().strftime("%H:%M:%S"))      # no time typed: use the time of day it is now
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None, f"\u201c{value}\u201d isn't a valid date and time."
    when = when.astimezone(timezone.utc) if when.tzinfo else when.astimezone().astimezone(timezone.utc)
    if when > datetime.now(timezone.utc):
        return None, "A request can't be dated in the future."
    if when.year < 2000:
        return None, "That date is too far back. Use a year from 2000 on."
    return when.strftime("%Y-%m-%d %H:%M:%S"), None


def asked_for(for_user: str, user) -> int:
    """Whose request this is. Only an admin may enter one for someone else; anyone else asking is refused."""
    if user["is_admin"]:
        # Admins never request for themselves: they must pick an active crew or manager account.
        if not for_user.strip().isdigit():
            raise HTTPException(status_code=400, detail="Choose which crew member or manager this request is for.")
        with db() as conn:
            ok = conn.execute("SELECT 1 FROM users WHERE id = ? AND active = 1 AND verified = 1 AND role != 'admin'",
                              (int(for_user),)).fetchone()
        if not ok:
            raise HTTPException(status_code=400, detail="Requests can only be entered for active crew or manager accounts.")
        return int(for_user)
    if for_user.strip().isdigit() and int(for_user) != user["id"]:
        raise HTTPException(status_code=403, detail="Only an admin can add someone else to a line.")
    return user["id"]


def local_label(made_at: str) -> str:
    """A UTC time from request_time() as the server's local 'YYYY-MM-DD HH:MM'."""
    return datetime.strptime(made_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")


def requestable_people(conn) -> list:
    return [dict(r) for r in conn.execute(
        "SELECT id, display_name FROM users WHERE active = 1 AND verified = 1 AND role != 'admin' ORDER BY display_name COLLATE NOCASE")]


@app.get("/requests/new")
def new_request(request: Request, movie_id: int = 0, user=Depends(require_user)):
    """Pick a design for one movie. This is where all poster requests are made."""
    if not movie_id:
        return go("/requests")
    with db() as conn:
        movie = get_movie(conn, movie_id)
        lines = request_lines_for(conn, movie_id, user)
        people = requestable_people(conn) if user["is_admin"] else None
    return render(request, "request_new.html", user, movie=movie, request_lines=lines, people=people)


@app.post("/requests")
def create_request(request: Request, movie_id: int = Form(...), kind: str = Form(...), variant_id: str = Form(""),
                   for_user: str = Form(""), request_date: str = Form(""), request_clock: str = Form(""),
                   user=Depends(require_user)):
    target_id = asked_for(for_user, user)
    design_id = int(variant_id) if variant_id.strip().isdigit() else None
    destination = f"/requests/new?movie_id={movie_id}"        # a failed request stays on the design page
    made_at, problem = request_time(request_date, user, request_clock)
    if problem:
        flash(request, problem, "error")
        return go(destination)
    try:
        with db() as conn:
            movie = get_movie(conn, movie_id)
            person = conn.execute("SELECT username, display_name FROM users WHERE id = ? AND active = 1 AND verified = 1", (target_id,)).fetchone()
            if person is None:
                raise poster_requests.RequestError("That person isn't an active crew member.")
            kept = made_at is None and poster_requests.kept_place(conn, movie_id, target_id, kind) is not None
            poster_requests.add_request(conn, movie_id, target_id, kind, design_id, made_at)
            design = conn.execute("SELECT name FROM poster_variants WHERE id = ?", (design_id,)).fetchone() if design_id else None
            notice = poster_requests.request_notice(conn, movie, kind, variant_id=design_id)
            design_note = f", {design['name']}" if design else ", any design"
            log(conn, user, "request_poster", f"{person['username']}: {movie['title']} ({poster_requests.LABELS[kind]}{design_note})"
                + (f", dated {made_at} UTC" if made_at else ""))
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go(destination)
    flash(request, f"Requested the {poster_requests.LABELS[kind].lower()} poster ({design['name'] if design else 'any design'}) "
                   f"for {movie['title']}" + ("." if target_id == user["id"] else f" for {person['display_name']}.")
          + (f" Dated {local_label(made_at)}, so it holds that place in line." if made_at else "")
          + (f" {'Their' if target_id != user['id'] else 'Your'} earlier place in line was kept because the request was cancelled less than "
             f"{poster_requests.KEEP_PLACE_MINUTES} minutes ago." if kept else "")
          + (f" {notice}" if notice else ""))
    return go("/requests")                 # a submitted request returns to the main Request a Poster page


@app.get("/requests/title")
def find_title(request: Request, q: str = "", for_user: str = "", request_date: str = "", request_clock: str = "",
               user=Depends(require_user)):
    """Search TMDB for a title that isn't in the inventory, so the request can be matched to it."""
    results, error = [], None
    if q.strip():
        try:
            results = tmdb.search_movies(q.strip())
        except tmdb.TMDBError as err:
            error = str(err)
    with db() as conn:
        in_inventory = {r["tmdb_id"]: r["id"] for r in conn.execute("SELECT id, tmdb_id FROM movies WHERE tmdb_id IS NOT NULL")}
        people = requestable_people(conn) if user["is_admin"] else None
    return render(request, "request_title.html", user, q=q, results=results, error=error, searched=bool(q.strip()),
                  in_inventory=in_inventory, tmdb_ready=tmdb.configured(), people=people,
                  for_user=for_user if user["is_admin"] else "", request_date=request_date if user["is_admin"] else "",
                  request_clock=request_clock if user["is_admin"] else "")


@app.post("/requests/title")
def create_title_request(request: Request, title: str = Form(""), kind: str = Form(""), tmdb_id: str = Form(""),
                         release_date: str = Form(""), poster_path: str = Form(""), for_user: str = Form(""),
                         request_date: str = Form(""), request_clock: str = Form(""), user=Depends(require_user)):
    """Ask for a poster of a title that isn't in the inventory (no movie record is created).
    Managers can do it for someone else, and admins can give the date it was really asked."""
    tid = int(tmdb_id) if tmdb_id.strip().isdigit() else None
    target_id = asked_for(for_user, user)
    made_at, problem = request_time(request_date, user, request_clock)
    if problem:
        flash(request, problem, "error")
        return go("/requests/title")
    try:
        with db() as conn:
            person = conn.execute("SELECT username, display_name FROM users WHERE id = ? AND active = 1 AND verified = 1", (target_id,)).fetchone()
            if person is None:
                raise poster_requests.RequestError("That person isn't an active crew member.")
            poster_requests.add_title_request(conn, target_id, title, kind, tid, release_date.strip()[:10], poster_path.strip(), made_at)
            log(conn, user, "request_title", f"{person['username']}: {' '.join(title.split())} ({poster_requests.LABELS[kind]})"
                + (f", dated {made_at} UTC" if made_at else ""))
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go("/requests")
    who = "you" if target_id == user["id"] else person["display_name"]
    flash(request, f"Asked for the {poster_requests.LABELS[kind].lower()} poster of {' '.join(title.split())} for {who}. "
                   "It isn't in the inventory yet. When a manager adds it, the request connects automatically for any design"
                   + (f", keeping its date of {local_label(made_at)}." if made_at else "."))
    return go("/requests")


@app.get("/requests/fix-title")
def fix_title_page(request: Request, kind: str = "", id: int = 0, q: str = "", inv: str = "", user=Depends(require_manager)):
    """Search TMDB again for the right page for a title that isn't linked to one."""
    with db() as conn:
        if kind == "movie":
            row = conn.execute("SELECT id, title, tmdb_id FROM movies WHERE id = ?", (id,)).fetchone()
        elif kind == "title":
            row = conn.execute("SELECT id, title, tmdb_id FROM title_requests WHERE id = ? AND status = 'waiting'", (id,)).fetchone()
        else:
            row = None
        if row is None:
            flash(request, "That listing no longer exists.", "error")
            return go("/requests/active")
        if row["tmdb_id"] is not None:
            flash(request, f"{row['title']} is already linked to a TMDB page.")
            return go("/requests/active")
        taken = {r["tmdb_id"]: r["title"] for r in conn.execute("SELECT title, tmdb_id FROM movies WHERE tmdb_id IS NOT NULL")}
        inventory = []
        if kind == "title":              # a title not in inventory can be connected to one that already is
            like = f"%{inv.strip()}%"
            inventory = [dict(r) for r in conn.execute(
                "SELECT id, title, release_date, poster_path, archived_at FROM movies WHERE title LIKE ? COLLATE NOCASE "
                "ORDER BY archived_at IS NOT NULL, title COLLATE NOCASE LIMIT 60", (like,))]
    query = q.strip() or row["title"]
    results, error = [], None
    try:
        results = tmdb.search_movies(query)
    except tmdb.TMDBError as err:
        error = str(err)
    return render(request, "fix_title.html", user, kind=kind, item=row, q=query, results=results, error=error, taken=taken, kind_is_movie=(kind == "movie"),
                  inventory=inventory, inv=inv)


@app.post("/requests/fix-title/inventory")
def fix_title_inventory(request: Request, id: int = Form(0), movie_id: int = Form(0), user=Depends(require_manager)):
    """Connect requests for a title that isn't in inventory to a title that already is."""
    try:
        with db() as conn:
            row = poster_requests.get_title_request(conn, id)
            count, movie_title = poster_requests.connect_title_to_movie(conn, id, movie_id)
            log(conn, user, "fix_title_link", f"{row['title']}: {count} request(s) connected to {movie_title} in the inventory")
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go("/requests/active")
    flash(request, f"Connected {count} request{'s' if count != 1 else ''} to {movie_title}. Each keeps its original time and place in line.")
    return go("/requests/active")


@app.post("/requests/fix-title")
def fix_title_save(request: Request, kind: str = Form(""), id: int = Form(0), tmdb_id: int = Form(0), title: str = Form(""),
                   release_date: str = Form(""), poster_path: str = Form(""), popularity: float = Form(0), user=Depends(require_manager)):
    try:
        with db() as conn:
            if kind == "movie":
                name = conn.execute("SELECT title FROM movies WHERE id = ?", (id,)).fetchone()
                poster_requests.link_movie(conn, id, tmdb_id, release_date.strip()[:10], poster_path.strip(), popularity)
                log(conn, user, "fix_title_link", f"{name['title'] if name else id}: linked to TMDB {tmdb_id} ({title})")
                message = f"{name['title']} is now linked to {title} on TMDB. Everyone's place in line is unchanged."
            elif kind == "title":
                count, movie_id = poster_requests.link_title_requests(conn, id, tmdb_id, title, release_date.strip()[:10], poster_path.strip())
                log(conn, user, "fix_title_link", f"{title}: {count} request(s) linked to TMDB {tmdb_id}" + (", connected to the inventory" if movie_id else ""))
                message = (f"Linked {count} request{'s' if count != 1 else ''} to {title} on TMDB. Each keeps its original time and place in line."
                           + (" The title is already in inventory, so they are now normal requests for it." if movie_id else ""))
            else:
                raise poster_requests.RequestError("That listing no longer exists.")
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
        return go("/requests/active")
    flash(request, message)
    return go("/requests/active")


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


@app.post("/requests/{request_id}/no-stock")
def no_stock_request(request: Request, request_id: int, user=Depends(require_manager)):
    with db() as conn:
        destination = request_destination(request)
        try:
            row = poster_requests.close_no_stock(conn, request_id)
            log(conn, user, "close_no_stock", f"{row['display_name']}: {row['title']} ({poster_requests.LABELS[row['kind']]})")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(destination)
    flash(request, f"Closed. {row['display_name']} will see a message in their notifications.")
    return go(destination)


@app.post("/notifications/{request_id}/dismiss")
def dismiss_notification(request: Request, request_id: int, user=Depends(require_user)):
    try:
        with db() as conn:
            poster_requests.dismiss_closed(conn, request_id, user["id"])
    except poster_requests.RequestError as err:
        flash(request, str(err), "error")
    return go("/notifications")


@app.post("/requests/{request_id}/void")
def void_request(request: Request, request_id: int, user=Depends(require_manager)):
    with db() as conn:
        destination = request_destination(request)
        try:
            row = poster_requests.void(conn, request_id)
            log(conn, user, "void_request", f"{row['display_name']}: {row['title']} ({poster_requests.LABELS[row['kind']]}), never in inventory")
        except poster_requests.RequestError as err:
            flash(request, str(err), "error")
            return go(destination)
    flash(request, "Request voided.")
    return go(destination)


@app.post("/requests/{request_id}/give")
def give_request(request: Request, request_id: int, variant_id: int = Form(...), user=Depends(require_manager)):
    refresh_pull_dates()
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


@app.get("/users")
def users_page(request: Request, user=Depends(require_manager)):
    purge_unverified()
    with db() as conn:
        people = [dict(r) for r in conn.execute(
            "SELECT *, MAX(0, CAST(julianday(created_at, ?) - julianday('now') + 0.999 AS INTEGER)) AS days_left "
            "FROM users ORDER BY verified, active DESC, display_name", (f"+{UNVERIFIED_DAYS} days",))]
    return render(request, "users.html", user, people=people, limit=UNVERIFIED_LIMIT,
                  waiting=sum(1 for p in people if not p["verified"]))


@app.post("/users")
def create_user(request: Request, username: str = Form(...), display_name: str = Form(""),
                role: str = Form("crew"), email: str = Form(""), user=Depends(require_manager)):
    username, email = username.strip(), email.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", username):
        flash(request, "Usernames are 2 to 32 letters, numbers, dots, dashes or underscores.", "error")
        return go("/users")
    role = role if role in ("admin", "manager", "crew") else "crew"
    if role != "crew" and not user["is_admin"]:
        flash(request, "Only an admin can create managers or admins.", "error")
        return go("/users")
    if role == "admin" and not mailer.valid_email(email):
        flash(request, "Admins need an email address: reset links are sent there if the account is locked.", "error")
        return go("/users")
    temp = new_temp_password()
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO users (username, display_name, role, password_hash, must_change_password, email) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (username, display_name.strip() or username, role, hash_password(temp), email if mailer.valid_email(email) else None),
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
        target = conn.execute("SELECT username, role, locked FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if target["role"] != "crew" and not user["is_admin"]:
            raise HTTPException(status_code=403, detail="Only an admin can change a manager or admin account.")
        if target["locked"] and not user["is_admin"]:
            raise HTTPException(status_code=403, detail="Only an admin can unlock an account.")
        if target["locked"] and target["role"] == "admin":
            flash(request, f"{target['username']} is an admin. A locked admin gets a reset link by email and unlocks the account that way.", "error")
            return go("/users")
        conn.execute("UPDATE users SET password_hash = ?, must_change_password = 1, locked = 0, failed_logins = 0 WHERE id = ?",
                     (hash_password(temp), user_id))
        log(conn, user, "unlock_and_reset" if target["locked"] else "reset_password", target["username"])
    flash(request, f"{'Unlocked. ' if target['locked'] else ''}New temporary password for {target['username']}: {temp}")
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


@app.post("/users/{user_id}/delete")
def delete_user(request: Request, user_id: int, user=Depends(require_admin)):
    """Permanently remove a deactivated account. Their poster requests go with it."""
    from urllib.parse import urlparse
    back = "/requests/former-crew" if urlparse(request.headers.get("referer", "")).path == "/requests/former-crew" else "/users"
    if user_id == user["id"]:
        flash(request, "You can't delete your own account.", "error")
        return go(back)
    with db() as conn:
        target = conn.execute("SELECT username, display_name, active FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if target["active"]:
            flash(request, "Deactivate the account first. Only deactivated accounts can be deleted.", "error")
            return go(back)
        requests_gone = conn.execute("SELECT COUNT(*) FROM poster_requests WHERE user_id = ?", (user_id,)).fetchone()[0]
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        log(conn, user, "delete_user", f"{target['username']} (with {requests_gone} poster requests)")
    flash(request, f"Deleted {target['display_name']} and their request history.")
    return go(back)


@app.post("/users/{user_id}/role")
def change_role(request: Request, user_id: int, role: str = Form(...), email: str = Form(""), user=Depends(require_admin)):
    if user_id == user["id"]:
        flash(request, "You can't change your own role.", "error")
        return go("/users")
    if role not in ("admin", "manager", "crew"):
        flash(request, "Choose admin, manager or crew.", "error")
        return go("/users")
    with db() as conn:
        target = conn.execute("SELECT username, email FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if role == "admin" and not target["email"]:
            if not mailer.valid_email(email.strip()):
                flash(request, f"Admins need an email address. Type {target['username']}'s email next to the role first.", "error")
                return go("/users")
            conn.execute("UPDATE users SET email = ? WHERE id = ?", (email.strip(), user_id))
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        log(conn, user, "change_role", f"{target['username']}: {role}")
    flash(request, f"{target['username']} is now {role}.")
    return go("/users")


@app.get("/activity")
def activity(request: Request, user=Depends(require_manager)):
    with db() as conn:
        entries = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200")]
    return render(request, "activity.html", user, entries=entries)
