-- Control database (docs/SYNC.md): which hospitals exist, their branches, and the computers
-- enrolled to sync with them. One per relay; each hospital's records live in its own D1.

CREATE TABLE hospital (
  code TEXT PRIMARY KEY,              -- typed at enrolment, e.g. KMH
  name TEXT NOT NULL,
  binding TEXT NOT NULL UNIQUE,       -- the Worker binding of the hospital's D1, e.g. H_KMH
  password_hash TEXT NOT NULL,        -- the hospital password (PBKDF2), for enrolling computers
  active INTEGER NOT NULL DEFAULT 1,  -- 0 turns the hospital off without a redeploy
  failures INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,                  -- too many wrong hospital passwords in a row
  created_at TEXT NOT NULL
);

CREATE TABLE site (
  hospital TEXT NOT NULL REFERENCES hospital (code),
  code TEXT NOT NULL,                 -- the branch's code: part of every UHID made there
  name TEXT NOT NULL,
  PRIMARY KEY (hospital, code)
);

CREATE TABLE device (
  id TEXT PRIMARY KEY,                -- random UUID
  hospital TEXT NOT NULL REFERENCES hospital (code),
  site TEXT NOT NULL,
  code TEXT NOT NULL,                 -- unique in the hospital: part of every document number
  label TEXT NOT NULL,                -- what the administrator called it, e.g. "Reception PC"
  token_hash TEXT NOT NULL UNIQUE,    -- SHA-256 of the device token; the token is never stored
  brought_data INTEGER NOT NULL DEFAULT 0,  -- joined with records already on it
  enrolled_at TEXT NOT NULL,
  revoked_at TEXT,
  last_seen_at TEXT,
  UNIQUE (hospital, code)
);

-- What happened, for the provider and the mentor's review. Never holds passwords or tokens.
CREATE TABLE audit (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  hospital TEXT NOT NULL,
  device TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}'
);
