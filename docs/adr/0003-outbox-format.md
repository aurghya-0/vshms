# ADR 0003: Hybrid logical clock and outbox format

Status: accepted (tasks A2 and A3). Needs the mentor's deep review.

## Context

Devices work offline and sync later (PLAN.md section 5.4). Every change must carry an ordering that survives clock jumps, and every change must be queued for sync in the same transaction that makes it, or a crash could lose it.

## Decisions

**HLC string.** `wall_ms(13 digits)-counter(5 digits)-device(16, padded with "-")`, 36 characters, for example `1796400000000-00007-KM1-------------`. Fixed width, so SQL `ORDER BY` and `MAX` on the text column give logical order. The counter breaks ties within a millisecond; the device id breaks the last ties. If the counter would pass 99 999 in one millisecond the clock borrows the next millisecond. The clock holds its last value in memory and is restored from the newest outbox stamp on first use after a start, so a PC that restarts with its clock set back never reissues a stamp.

**Received stamps are followed, not bounded.** `receive()` advances past any remote stamp, even one far in the future. A device with a wrong clock far ahead can therefore pull everyone's stamps forward. We accept this for now (the alternative, rejecting such changes, loses data) and will revisit with a drift alarm when the sync engine arrives.

**Outbox row.** Table `sync_outbox`: `seq` (autoincrement, never reused), `table_name`, `row_id`, `op` (`insert`, `update` or `delete` for a tombstone), `hlc` (the row's new `updated_hlc`), `snapshot` (canonical JSON of every column: column name to value, keys sorted, no spaces; datetimes as ISO text, decimals as strings, enums as their value), `created_at` and `pushed_at` (null until the hub confirms). The outbox itself is not syncable.

**Capture.** On the session factory (not the global `Session`, so tests stay isolated):

- `before_flush`: for each new or modified `SyncBase` row, set `updated_hlc`, and on insert fill `site_id` and `device_id` if empty (a row that arrived from another device keeps its origin). Rows touched without a real change are skipped.
- `after_flush`: write one outbox row per change with the finished snapshot. The snapshot is taken after the flush because defaults (id, created_at) are applied when the INSERT runs. The write is a Core insert on the session's own connection, so it shares the transaction: the row and its entry commit or roll back together.
- `do_orm_execute`: bulk `update()` and `delete()` on a syncable table raise `SyncCaptureError`. Raw `text()` SQL is not inspected.
- A hard `session.delete()` of a syncable row raises too (rows are tombstoned). Append-only tables keep their own `AppendOnlyError`.

## Consequences

- Rows created before this migration have an empty `updated_hlc` and no outbox entry. A back-fill step belongs to the first sync release.
- Applying changes received from the hub must bypass capture (it would re-queue them). That bypass is added with the sync inbox, not here.
- Each flush of the same row adds an entry; the hub keeps the latest by HLC. Compaction of pushed entries is a later job.
