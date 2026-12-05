// Spike for docs/SYNC.md part 1: the smallest relay that answers the plan's questions.
// Not product code: no enrolment, no logins, no branch scoping. Device tokens are seeded by hand.
//
//   POST /v1/push              Bearer <device token>   {"changes": [...]}  -> {"stored", "ignored", "last"}
//   GET  /v1/pull?after=N      Bearer <device token>   -> {"changes": [...], "last"}
//   GET  /v1/snapshot?after=K  Bearer <device token>   -> newest row per (table, id), paged by key

export interface Env {
  CONTROL: D1Database;
  [binding: string]: D1Database | unknown;
}

interface Device {
  hospital: string;
  site: string;
  device: string;
  binding: string;
}

interface Change {
  outbox_seq: number;
  tbl: string;
  row_id: string;
  hlc: string;
  op: string;
  snapshot: unknown;
}

const MAX_BATCH = 500; // changes per push
const PAGE = 1000; // rows per pull or snapshot page

async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

async function device(request: Request, env: Env): Promise<Device | Response> {
  const token = (request.headers.get("authorization") ?? "").replace(/^Bearer /, "");
  if (!token) return json({ error: "no device token" }, 401);
  const row = await env.CONTROL.prepare(
    `SELECT d.hospital, d.site, d.device, h.binding FROM device d
       JOIN hospital h ON h.code = d.hospital
      WHERE d.token_hash = ? AND d.revoked = 0 AND h.active = 1`,
  )
    .bind(await sha256(token))
    .first<Device>();
  if (!row) return json({ error: "device not enrolled or revoked" }, 401);
  return row;
}

function hospitalDb(env: Env, found: Device): D1Database | Response {
  const db = env[found.binding];
  if (!db) return json({ error: "hospital not ready" }, 503); // binding not deployed yet
  return db as D1Database;
}

async function push(request: Request, db: D1Database, found: Device): Promise<Response> {
  const body = (await request.json()) as { changes?: Change[] };
  const changes = body.changes ?? [];
  if (changes.length === 0 || changes.length > MAX_BATCH) {
    return json({ error: `send 1 to ${MAX_BATCH} changes` }, 400);
  }
  const now = new Date().toISOString();
  const insert = db.prepare(
    `INSERT OR IGNORE INTO change (tbl, row_id, hlc, op, snapshot, site, device, outbox_seq, received_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  );
  // Newest snapshot per row: the higher HLC wins (mutable tables); the seq comes from the change.
  const keep = db.prepare(
    `INSERT INTO latest (tbl, row_id, hlc, snapshot, seq)
       SELECT ?, ?, ?, ?, seq FROM change WHERE device = ? AND outbox_seq = ?
     ON CONFLICT (tbl, row_id) DO UPDATE
       SET hlc = excluded.hlc, snapshot = excluded.snapshot, seq = excluded.seq
     WHERE excluded.hlc > latest.hlc`,
  );
  const statements: D1PreparedStatement[] = [];
  for (const c of changes) {
    const snapshot = JSON.stringify(c.snapshot);
    statements.push(
      insert.bind(c.tbl, c.row_id, c.hlc, c.op, snapshot, found.site, found.device, c.outbox_seq, now),
      keep.bind(c.tbl, c.row_id, c.hlc, snapshot, found.device, c.outbox_seq),
    );
  }
  // One batch = one transaction: the server sequence has no gaps or reordering for pull.
  const results = await db.batch(statements);
  const stored = results.filter((r, i) => i % 2 === 0 && (r.meta.changes ?? 0) > 0).length;
  const last = await db.prepare("SELECT MAX(seq) AS last FROM change").first<{ last: number }>();
  return json({ stored, ignored: changes.length - stored, last: last?.last ?? 0 });
}

async function pull(url: URL, db: D1Database): Promise<Response> {
  const after = Number(url.searchParams.get("after") ?? "0");
  const { results } = await db
    .prepare(
      `SELECT seq, tbl, row_id, hlc, op, snapshot, site, device FROM change
        WHERE seq > ? ORDER BY seq LIMIT ?`,
    )
    .bind(after, PAGE)
    .all();
  const last = results.length ? (results[results.length - 1] as { seq: number }).seq : after;
  return json({ changes: results, last });
}

async function snapshot(url: URL, db: D1Database): Promise<Response> {
  const [tbl, rowId] = (url.searchParams.get("after") ?? "|").split("|");
  const { results } = await db
    .prepare(
      `SELECT tbl, row_id, hlc, snapshot, seq FROM latest
        WHERE (tbl, row_id) > (?, ?) ORDER BY tbl, row_id LIMIT ?`,
    )
    .bind(tbl, rowId, PAGE)
    .all();
  const end = results[results.length - 1] as { tbl: string; row_id: string } | undefined;
  return json({ rows: results, next: end ? `${end.tbl}|${end.row_id}` : null });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/health") return json({ ok: true });
    const found = await device(request, env);
    if (found instanceof Response) return found;
    const db = hospitalDb(env, found);
    if (db instanceof Response) return db;
    if (request.method === "POST" && url.pathname === "/v1/push") return push(request, db, found);
    if (request.method === "GET" && url.pathname === "/v1/pull") return pull(url, db);
    if (request.method === "GET" && url.pathname === "/v1/snapshot") return snapshot(url, db);
    return json({ error: "not found" }, 404);
  },
};
