"""Page design: look and feel, layout, section order and branding.

Two levels, both stored in the `settings` table (so each theater has its own in the multi-location build):
- the site design, set by an admin, is the default for everyone (and is all the sign-in page uses);
- a person's own design overrides it, option by option, unless an admin turned personal changes off.
A person's blank option means "use the site's".
"""
import base64
import json
import re

SITE_KEY = "design_site"
LOGO_KEY = "design_logo"
USER_KEY = "design_user_{}"
LOGO_LIMIT = 512 * 1024
NAME_LIMIT = 40

THEMES = {"auto": "Match my device", "light": "Light", "dark": "Dark"}
# Colour themes inspired by the general look of well-known theatre chains. They are approximations picked by eye, not
# official brand colours, and the chains have nothing to do with this app. "top" is the top bar: (background, text).
CHAINS = {
    "default": {"label": "Poster Manager blue (default)", "light": "#1f5fbf", "dark": "#5b9bf0", "top": None},
    "amc": {"label": "AMC style: red and black", "light": "#c8102e", "dark": "#ff6b7f", "top": ("#141414", "#ffffff")},
    "regal": {"label": "Regal style: royal blue", "light": "#0b5cab", "dark": "#6aa8f0", "top": ("#0b2a5b", "#ffffff")},
    "cinemark": {"label": "Cinemark style: red and charcoal", "light": "#d71920", "dark": "#ff7b80", "top": ("#3a3a3c", "#ffffff")},
    "marcus": {"label": "Marcus style: navy and orange", "light": "#c4600f", "dark": "#f0a04b", "top": ("#1b2a49", "#ffffff")},
    "alamo": {"label": "Alamo Drafthouse style: black and gold", "light": "#8a6100", "dark": "#f2b705", "top": ("#1c1c1c", "#f2b705")},
    "cineplex": {"label": "Cineplex style: amber and black", "light": "#9a6200", "dark": "#f5a800", "top": ("#202124", "#f5a800")},
    "landmark": {"label": "Landmark style: plain black and white", "light": "#222222", "dark": "#e6e6e6", "top": ("#ffffff", "#000000")},
}
ACCENTS = {key: chain["label"] for key, chain in CHAINS.items()}      # what the pick list shows
FONTS = {"small": "Small", "normal": "Normal", "large": "Large", "xlarge": "Extra large"}
DENSITIES = {"compact": "Compact", "normal": "Normal", "roomy": "Roomy"}
WIDTHS = {"narrow": "Narrow", "normal": "Normal", "wide": "Wide", "full": "Full width"}
VIEWS = {"table": "Tables (cards on phones)", "cards": "Cards everywhere"}
COLUMNS = ["Poster", "Design", "Asked", "Person", "Given"]       # table columns that can be hidden (the rest are needed to work)

SECTIONS = {         # page: (label, [(section id, label), ...]) in the default order
    "active": ("Active requests", [("pulled", "Pulled titles waiting for distribution"),
                                   ("confirm", "Given, waiting for the person to confirm"),
                                   ("other", "Other titles in inventory"),
                                   ("notinv", "Titles not in inventory")]),
    "requests": ("Request a Poster", [("mine", "Your requests"), ("ask", "Ask for a poster"),
                                      ("missing", "Not in the list?"), ("board", "Movies with requests")]),
    "movie": ("A movie's page", [("variants", "Poster variants"), ("lines", "Active requests"),
                                 ("add", "Add a variant"), ("remove", "Remove this movie")]),
}

DEFAULTS = {"theme": "auto", "accent": "default", "font": "normal", "density": "normal", "width": "normal", "view": "table"}
SINGLE = {"theme": THEMES, "accent": CHAINS, "font": FONTS, "density": DENSITIES, "width": WIDTHS, "view": VIEWS}
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def _get(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _put(conn, key, value):
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def clean(data) -> dict:
    """Keep only valid, known options. Anything else is dropped, so a hand-edited or old value can't break a page."""
    if not isinstance(data, dict):
        return {}
    out = {}
    for key, allowed in SINGLE.items():
        value = data.get(key)
        if isinstance(value, str) and (value in allowed or (key == "accent" and HEX.fullmatch(value))):
            out[key] = value.lower() if key == "accent" and value.startswith("#") else value
    if isinstance(data.get("columns"), list):
        out["columns"] = [c for c in COLUMNS if c in data["columns"]]
    if isinstance(data.get("sections"), dict):
        sections = {}
        for page, (_, parts) in SECTIONS.items():
            entry = data["sections"].get(page)
            if not isinstance(entry, dict):
                continue
            ids = [p for p, _ in parts]
            order = [i for i in entry.get("order", []) if i in ids]
            order += [i for i in ids if i not in order]
            hidden = [i for i in ids if i in entry.get("hidden", [])]
            sections[page] = {"order": order, "hidden": hidden}
        if sections:
            out["sections"] = sections
    name = data.get("site_name")
    if isinstance(name, str) and name.strip():
        out["site_name"] = " ".join(name.split())[:NAME_LIMIT]
    if data.get("allow_user") is False:
        out["allow_user"] = False
    return out


def site(conn) -> dict:
    try:
        return clean(json.loads(_get(conn, SITE_KEY) or "{}"))
    except ValueError:
        return {}


def personal(conn, user_id) -> dict:
    try:
        return clean(json.loads(_get(conn, USER_KEY.format(user_id)) or "{}"))
    except ValueError:
        return {}


def save_site(conn, data) -> None:
    _put(conn, SITE_KEY, json.dumps(clean(data)))


def save_personal(conn, user_id, data) -> None:
    data = clean(data)
    data.pop("site_name", None)
    data.pop("allow_user", None)
    _put(conn, USER_KEY.format(user_id), json.dumps(data))


def effective(conn, user_id=None) -> dict:
    """The site design with the person's own choices on top (unless personal changes are turned off)."""
    base = site(conn)
    mine = personal(conn, user_id) if user_id and base.get("allow_user", True) else {}
    merged = {**DEFAULTS, **base}
    for key, value in mine.items():
        if key == "sections":
            merged["sections"] = {**base.get("sections", {}), **value}
        else:
            merged[key] = value
    merged["allow_user"] = base.get("allow_user", True)
    return merged


def _ink(hex_colour: str) -> str:
    """Black or white text, whichever reads better on this colour."""
    r, g, b = (int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))
    return "#ffffff" if (0.299 * r + 0.587 * g + 0.114 * b) < 150 else "#0e1622"


def css(accent: str) -> str:
    """The colour rules that depend on the chosen theme or custom accent. Empty for the built-in blue."""
    if accent == "default":
        return ""
    chain = CHAINS.get(accent)
    light, dark = (chain["light"], chain["dark"]) if chain else (accent, accent)
    rule = lambda c: f"--accent:{c};--accent-ink:{_ink(c)}"
    out = (f":root{{{rule(light)}}}"
           f"@media (prefers-color-scheme:dark){{:root:not([data-theme=\"light\"]){{{rule(dark)}}}}}"
           f":root[data-theme=\"dark\"]{{{rule(dark)}}}")
    if chain and chain["top"]:
        bg, ink = chain["top"]
        out += (f".top{{background:{bg};border-bottom-color:{bg}}}"
                f".top a,.top .brand,.top .muted{{color:{ink}}}.top .muted{{opacity:.75}}")
    return out


def all_css() -> dict:
    """The CSS for every chain theme, so the preview can swap themes without asking the server."""
    return {key: css(key) for key in CHAINS}


class Page:
    """What the base template needs: attributes for <html>, the accent CSS, and per-page section order and visibility."""

    def __init__(self, design: dict, brand: str = "", has_logo: bool = False):
        self.d = design
        self.css = css(design["accent"])
        self.hide_columns = json.dumps(design.get("columns", []))
        self.site_name = design.get("site_name") or brand or "Poster Manager"
        self.has_logo = has_logo

    def sec(self, page: str) -> dict:
        """{section id: {"order": n, "hidden": bool}} for one page."""
        ids = [p for p, _ in SECTIONS[page][1]]
        entry = self.d.get("sections", {}).get(page, {})
        order = entry.get("order") or ids
        return {i: {"order": order.index(i) if i in order else len(ids), "hidden": i in entry.get("hidden", [])} for i in ids}


# ---------- the logo ----------

def _kind(raw: bytes):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def save_logo(conn, raw: bytes):
    """Store the logo. Returns a problem text, or None. SVG is refused on purpose: a web page can hide code in one."""
    if not raw:
        return "Choose a picture file first."
    if len(raw) > LOGO_LIMIT:
        return f"That picture is too big. Use one under {LOGO_LIMIT // 1024} KB."
    kind = _kind(raw)
    if not kind:
        return "Use a PNG, JPEG, GIF or WebP picture."
    _put(conn, LOGO_KEY, kind + "|" + base64.b64encode(raw).decode())
    return None


def logo(conn):
    """(content type, bytes) or None."""
    value = _get(conn, LOGO_KEY)
    if not value or "|" not in value:
        return None
    kind, data = value.split("|", 1)
    try:
        return kind, base64.b64decode(data)
    except ValueError:
        return None


def remove_logo(conn) -> None:
    conn.execute("DELETE FROM settings WHERE key = ?", (LOGO_KEY,))


def has_logo(conn) -> bool:
    return _get(conn, LOGO_KEY) is not None


# ---------- reading a form ----------

def from_form(form, site_level: bool, current: dict) -> dict:
    """Turn the posted form into an options dict. A blank single option (personal form) means "use the site's"."""
    out = {}
    for key in SINGLE:
        value = (form.get(key) or "").strip()
        if value:
            out[key] = value
    custom = (form.get("accent_custom") or "").strip()
    if form.get("accent") == "custom" and custom:
        out["accent"] = custom
    elif form.get("accent") == "custom":
        out.pop("accent", None)
    if site_level or form.get("custom_columns"):
        out["columns"] = form.getlist("hide_columns")
    sections = {}
    for page, (_, parts) in SECTIONS.items():
        if not (site_level or form.get(f"custom_{page}")):
            continue
        ranked = sorted(parts, key=lambda p: (_int(form.get(f"order_{page}_{p[0]}"), 99), [x[0] for x in parts].index(p[0])))
        sections[page] = {"order": [p[0] for p in ranked],
                          "hidden": [p[0] for p in parts if not form.get(f"show_{page}_{p[0]}")]}
    if sections:
        out["sections"] = sections
    if site_level:
        out["site_name"] = form.get("site_name") or ""
        out["allow_user"] = bool(form.get("allow_user"))
    return out


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
