-- Passwords for the first sign-in on each computer (docs/SYNC.md, "Sign-in"). The relay holds
-- password hashes; hospital computers never do. After the first sign-in a person uses a PIN
-- that exists only on that computer.

CREATE TABLE user_login (
  hospital TEXT NOT NULL REFERENCES hospital (code),
  user_id TEXT NOT NULL,               -- the person's core_user id on every computer
  username TEXT NOT NULL,
  full_name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  must_change INTEGER NOT NULL DEFAULT 1,   -- a temporary password: change it at first sign-in
  first_admin INTEGER NOT NULL DEFAULT 0,   -- made by the provider with the hospital
  active INTEGER NOT NULL DEFAULT 1,
  failures INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  change_ticket_hash TEXT,             -- lets a must-change sign-in set a new password once
  change_ticket_until TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (hospital, user_id),
  UNIQUE (hospital, username)
);
