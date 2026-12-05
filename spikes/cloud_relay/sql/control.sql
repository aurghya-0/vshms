-- Control database: which hospitals exist, where their data lives, and which devices may sync.
CREATE TABLE IF NOT EXISTS hospital (
  code TEXT PRIMARY KEY,
  binding TEXT NOT NULL,          -- the Worker binding of this hospital's D1, e.g. H_KMH
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS device (
  token_hash TEXT PRIMARY KEY,    -- SHA-256 of the device token; the token itself is never stored
  hospital TEXT NOT NULL REFERENCES hospital(code),
  site TEXT NOT NULL,
  device TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0
);
