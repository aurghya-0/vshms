-- One D1 per hospital (docs/SYNC.md). `change` is the append-only log of every row change any
-- of its computers pushed: what other computers pull, and the off-site backup. `latest` keeps
-- the newest version of each row, to set up a new computer without replaying the whole log.

CREATE TABLE change (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,  -- the server sequence pull pages by
  tbl TEXT NOT NULL,
  row_id TEXT NOT NULL,
  hlc TEXT NOT NULL,
  op TEXT NOT NULL,                       -- insert, update or delete (a tombstone)
  snapshot TEXT NOT NULL,                 -- the whole row as JSON
  site TEXT NOT NULL,
  device TEXT NOT NULL,
  outbox_seq INTEGER NOT NULL,
  received_at TEXT NOT NULL,
  UNIQUE (device, outbox_seq)             -- a retried push is ignored, not stored twice
);

CREATE TABLE latest (
  tbl TEXT NOT NULL,
  row_id TEXT NOT NULL,
  hlc TEXT NOT NULL,
  snapshot TEXT NOT NULL,
  site TEXT NOT NULL,
  seq INTEGER NOT NULL,
  PRIMARY KEY (tbl, row_id)
);
