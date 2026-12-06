"""Sends the password-reset emails through the mail server an admin entered. Standard library only."""
import re
import smtplib
import ssl
from email.message import EmailMessage

from . import config

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SECURITY = (("starttls", "STARTTLS (usually port 587)"), ("ssl", "SSL/TLS (usually port 465)"), ("none", "None (port 25, local servers only)"))
FIELDS = ("public_url", "smtp_host", "smtp_port", "smtp_security", "smtp_user", "smtp_password", "smtp_from")


def valid_email(value: str) -> bool:
    return bool(EMAIL_RE.match(value or "")) and len(value) <= 254


def current() -> dict:
    """The saved mail settings."""
    return {key: config.get(key) for key in FIELDS}


def configured(settings: dict = None) -> bool:
    s = settings or current()
    return bool(s["smtp_host"] and s["smtp_from"] and s["public_url"])


def clean(form: dict, keep_password: str = ""):
    """Check what the admin typed. Returns (settings, problem). A blank host means 'no email server'."""
    s = {key: str(form.get(key, "") or "").strip() for key in FIELDS}
    if not s["smtp_host"]:
        return {**{k: "" for k in FIELDS}, "smtp_port": 587, "smtp_security": "starttls"}, None
    if not re.fullmatch(r"https?://[^\s/]+[^\s]*", s["public_url"]):
        return s, "Enter the web address people use to reach this site, starting with http:// or https://. Reset links are built from it."
    s["public_url"] = s["public_url"].rstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", s["smtp_host"]):
        return s, "The mail server name can only have letters, numbers, dots and dashes."
    try:
        s["smtp_port"] = int(s["smtp_port"] or 587)
        if not 1 <= s["smtp_port"] <= 65535:
            raise ValueError
    except ValueError:
        return s, "The mail server port must be a number from 1 to 65535."
    if s["smtp_security"] not in dict(SECURITY):
        s["smtp_security"] = "starttls"
    if not valid_email(s["smtp_from"]):
        return s, "Enter the address the emails come from, like posters@yourtheater.com."
    if not s["smtp_password"]:
        s["smtp_password"] = keep_password
    return s, None


def send(settings: dict, to: str, subject: str, body: str) -> None:
    """Send one plain-text email. Raises MailError with a readable message when it can't."""
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = settings["smtp_from"], to, subject
    message.set_content(body)
    try:
        port, mode = int(settings["smtp_port"]), settings["smtp_security"]
        if mode == "ssl":
            server = smtplib.SMTP_SSL(settings["smtp_host"], port, timeout=15, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(settings["smtp_host"], port, timeout=15)
        with server:
            if mode == "starttls":
                server.starttls(context=ssl.create_default_context())
            if settings["smtp_user"]:
                server.login(settings["smtp_user"], settings["smtp_password"])
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise MailError("The mail server refused the username or password.")
    except (smtplib.SMTPException, OSError) as err:
        raise MailError(f"Couldn't send through the mail server: {err}")


class MailError(Exception):
    """The email couldn't be sent; the message says why."""
