-- The whole database layout. Safe to run on every start: tables are only created if missing.

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'crew')),
  password_hash TEXT NOT NULL,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  priority INTEGER NOT NULL DEFAULT 5,   -- no longer used: poster lines are ordered by time of request only
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  email TEXT,                                      -- required for admins: password-reset links go here
  failed_logins INTEGER NOT NULL DEFAULT 0,        -- wrong passwords since the last good sign-in
  locked INTEGER NOT NULL DEFAULT 0,               -- 1 after 3 wrong passwords, until reset
  verified INTEGER NOT NULL DEFAULT 1              -- 0 for a self-made account until a manager or admin approves it
);

CREATE TABLE IF NOT EXISTS vision_usage (
  month TEXT PRIMARY KEY,                          -- 'YYYY-MM'
  count INTEGER NOT NULL DEFAULT 0                 -- photos sent to Google that month
);

CREATE TABLE IF NOT EXISTS password_resets (
  token_hash TEXT PRIMARY KEY,                     -- only a hash of the emailed token is kept
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tmdb_id INTEGER UNIQUE,
  title TEXT NOT NULL,
  release_date TEXT,            -- YYYY-MM-DD
  pull_date TEXT,               -- YYYY-MM-DD, set by hand
  popularity REAL NOT NULL DEFAULT 0,
  poster_path TEXT,             -- TMDB image path, e.g. /abc123.jpg
  archived_at TEXT,             -- set when the title is moved to the archive (see archive.py); empty = in the inventory
  keep_active INTEGER NOT NULL DEFAULT 0,   -- 1 after someone brings a title back: the automatic move leaves it alone
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS poster_variants (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('one_sheet', 'bus_shelter', 'shelter', 'banner')),
  copies INTEGER NOT NULL DEFAULT 0 CHECK (copies >= 0),
  in_rotation INTEGER NOT NULL DEFAULT 1,
  image_url TEXT,               -- optional link to a picture of this design
  image_file TEXT               -- the saved copy of that picture, in data/images/
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  username TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- One row per physical poster case. Area names ("Inside", "Outdoor") are kept in the settings table.
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  area TEXT NOT NULL CHECK (area IN ('inside', 'outdoor')),
  position INTEGER NOT NULL,            -- 1, 2, 3... within the area
  nickname TEXT NOT NULL DEFAULT '',
  stars REAL CHECK (stars IS NULL OR stars BETWEEN 1 AND 5),   -- traffic rating set by an admin in Settings; empty = use the default
  UNIQUE (area, position)
);

-- Old per-person ratings. No longer used: case ratings are now one fixed value per case (cases.stars).
CREATE TABLE IF NOT EXISTS case_ratings (
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  stars INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
  PRIMARY KEY (case_id, user_id)
);

-- One plan per week (week_start is the Friday the week starts on; a week runs Friday to Thursday). A locked plan can't be changed until unlocked.
CREATE TABLE IF NOT EXISTS layouts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  week_start TEXT NOT NULL UNIQUE,
  locked INTEGER NOT NULL DEFAULT 0,
  other_kinds INTEGER NOT NULL DEFAULT 0,          -- 1: this layout may also hold standees and other non one-sheet posters
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Which poster goes in which case for a plan. A case with no row (or an empty variant) is empty.
CREATE TABLE IF NOT EXISTS layout_slots (
  layout_id INTEGER NOT NULL REFERENCES layouts(id) ON DELETE CASCADE,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  variant_id INTEGER REFERENCES poster_variants(id) ON DELETE SET NULL,
  PRIMARY KEY (layout_id, case_id)
);

-- A crew member asking for a poster of a movie. Each person can have one request per movie and kind
-- (waiting or already given). Position in the line is worked out from who asked first.
CREATE TABLE IF NOT EXISTS poster_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('one_sheet', 'bus_shelter', 'shelter', 'banner')),
  variant_id INTEGER REFERENCES poster_variants(id) ON DELETE SET NULL,   -- the design asked for; empty means any design
  status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'given', 'cancelled')),
  given_variant_id INTEGER REFERENCES poster_variants(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT,
  no_stock_at TEXT,         -- set when a manager closes the request because the posters ran out before its turn
  no_stock_seen_at TEXT,    -- set when the person dismisses that message in their notifications
  voided_at TEXT,           -- set when management voids a request for a title that never had stock
  received_at TEXT          -- when the person confirmed they got a given poster; that moves the request to the archive
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_request
  ON poster_requests (movie_id, user_id, kind) WHERE status IN ('waiting', 'given');

-- A crew member asking for a poster of a title that is not in the inventory. No movie record is created;
-- a manager sees these on the Active requests page and can dismiss them or add the title to inventory.
CREATE TABLE IF NOT EXISTS title_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  tmdb_id INTEGER,            -- the TMDB title this request is matched to (empty if typed by hand)
  release_date TEXT,
  poster_path TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('one_sheet', 'bus_shelter', 'shelter', 'banner')),
  status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'cancelled')),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT
);

-- Which kinds of poster a movie has ever had in stock. Kept by the triggers below, so it survives a count going back to 0.
-- A waiting request for a kind that was never stocked can be voided by management.
CREATE TABLE IF NOT EXISTS stocked_history (
  movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  PRIMARY KEY (movie_id, kind)
);
CREATE TRIGGER IF NOT EXISTS stocked_after_insert AFTER INSERT ON poster_variants WHEN NEW.copies > 0
BEGIN INSERT OR IGNORE INTO stocked_history (movie_id, kind) VALUES (NEW.movie_id, NEW.kind); END;
CREATE TRIGGER IF NOT EXISTS stocked_after_update AFTER UPDATE OF copies ON poster_variants WHEN NEW.copies > 0
BEGIN INSERT OR IGNORE INTO stocked_history (movie_id, kind) VALUES (NEW.movie_id, NEW.kind); END;
