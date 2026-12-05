// Push: a computer sends its outbox entries (docs/SYNC.md, part 5). Each push is one D1 batch,
// a single transaction, so the server sequence that pull pages by has no gaps or reordering.
// A retried push is ignored by UNIQUE (device, outbox_seq), so the device may resend freely.

import { type Device, type Env, hospitalDb, json, readJson, refuse } from "./http";

export const MAX_BATCH = 500; // changes per push

const OPS = new Set(["insert", "update", "delete"]);
const TABLE = /^[a-z][a-z0-9_]{0,63}$/;

interface Change {
  outbox_seq: number;
  tbl: string;
  row_id: string;
  hlc: string;
  op: string;
  snapshot: string; // the row as JSON text, exactly as the device's outbox holds it
}

function asChange(value: unknown): Change | null {
  if (value === null || typeof value !== "object") return null;
  const c = value as Record<string, unknown>;
  const ok =
    Number.isSafeInteger(c.outbox_seq) && (c.outbox_seq as number) > 0 &&
    typeof c.tbl === "string" && TABLE.test(c.tbl) &&
    typeof c.row_id === "string" && c.row_id.length > 0 && c.row_id.length <= 64 &&
    typeof c.hlc === "string" && c.hlc.length > 0 && c.hlc.length <= 40 &&
    typeof c.op === "string" && OPS.has(c.op) &&
    typeof c.snapshot === "string" && c.snapshot.startsWith("{");
  return ok ? (c as unknown as Change) : null;
}

export async function push(request: Request, env: Env, device: Device, now: Date): Promise<Response> {
  const db = hospitalDb(env, device);
  if (db instanceof Response) return db;
  const body = await readJson(request);
  const raw = Array.isArray(body?.changes) ? (body.changes as unknown[]) : [];
  if (raw.length === 0 || raw.length > MAX_BATCH) return refuse("bad_batch", 400, { max: MAX_BATCH });
  const changes = raw.map(asChange);
  if (changes.some((c) => c === null)) return refuse("bad_change", 400);

  const at = now.toISOString();
  const insert = db.prepare(
    `INSERT OR IGNORE INTO change (tbl, row_id, hlc, op, snapshot, site, device, outbox_seq, received_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  );
  // The newest version of each row: the higher HLC wins. Only a change stored just now counts.
  const keep = db.prepare(
    `INSERT INTO latest (tbl, row_id, hlc, snapshot, site, seq)
       SELECT tbl, row_id, hlc, snapshot, site, seq FROM change WHERE device = ? AND outbox_seq = ?
     ON CONFLICT (tbl, row_id) DO UPDATE
       SET hlc = excluded.hlc, snapshot = excluded.snapshot, site = excluded.site, seq = excluded.seq
     WHERE excluded.hlc > latest.hlc`,
  );
  const statements: D1PreparedStatement[] = [];
  for (const c of changes as Change[]) {
    statements.push(
      insert.bind(c.tbl, c.row_id, c.hlc, c.op, c.snapshot, device.site, device.id, c.outbox_seq, at),
      keep.bind(device.id, c.outbox_seq),
    );
  }
  const results = await db.batch(statements);
  const stored = results.filter((r, i) => i % 2 === 0 && (r.meta.changes ?? 0) > 0).length;
  return json({ stored, ignored: changes.length - stored });
}

export const PAGE = 1000; // changes per pull

// Pull: the hospital's changes after server sequence `after`, oldest first, one page at a time.
// A computer's own changes are left out (it has them), but `last` still moves past them, so the
// next pull starts after this page. `more` says whether to ask again straight away.
export async function pull(request: Request, env: Env, device: Device): Promise<Response> {
  const db = hospitalDb(env, device);
  if (db instanceof Response) return db;
  const after = Number(new URL(request.url).searchParams.get("after") ?? "0");
  if (!Number.isSafeInteger(after) || after < 0) return refuse("bad_after", 400);
  const { results } = await db
    .prepare(
      `SELECT seq, tbl, row_id, hlc, op, snapshot, site, device FROM change
        WHERE seq > ? ORDER BY seq LIMIT ?`,
    )
    .bind(after, PAGE)
    .all<{ seq: number; device: string }>();
  const last = results.length ? results[results.length - 1].seq : after;
  const changes = results.filter((c) => c.device !== device.id);
  return json({ changes, last, more: results.length === PAGE });
}
