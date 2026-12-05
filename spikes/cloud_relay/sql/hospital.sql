-- One per hospital. `change` is the append-only log (and the off-site backup); `latest` holds the
-- newest snapshot of each row, for setting up a new device without replaying the whole log.
CREATE TABLE IF NOT EXISTS change (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  tbl TEXT NOT NULL,
  row_id TEXT NOT NULL,
  hlc TEXT NOT NULL,
  op TEXT NOT NULL,
  snapshot TEXT NOT NULL,
  site TEXT NOT NULL,
  device TEXT NOT NULL,
  outbox_seq INTEGER NOT NULL,
  received_at TEXT NOT NULL,
  UNIQUE (device, outbox_seq)     -- a retried push is ignored, not stored twice
);
CREATE TABLE IF NOT EXISTS latest (
  tbl TEXT NOT NULL,
  row_id TEXT NOT NULL,
  hlc TEXT NOT NULL,
  snapshot TEXT NOT NULL,
  seq INTEGER NOT NULL,
  PRIMARY KEY (tbl, row_id)
);
