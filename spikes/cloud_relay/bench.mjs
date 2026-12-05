// Push and pull timings for docs/SYNC.md part 1. Synthetic rows only.
//   BASE=http://127.0.0.1:8787 node bench.mjs
const BASE = process.env.BASE ?? "http://127.0.0.1:8787";
const TOTAL = Number(process.env.TOTAL ?? 10000);
const BATCH = 500;
const ROWS = TOTAL / 5; // each row changes five times: tests "higher HLC wins" in `latest`

const call = async (path, token, body) => {
  const res = await fetch(BASE + path, {
    method: body ? "POST" : "GET",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  return { status: res.status, body: await res.json() };
};
const ms = (t) => `${Math.round(performance.now() - t)} ms`;
const filler = "x".repeat(500); // a patient-sized row is a few hundred bytes of JSON

const changes = Array.from({ length: TOTAL }, (_, i) => ({
  outbox_seq: i + 1,
  tbl: i % 2 ? "patient" : "nursing_vitals",
  row_id: `row-${i % ROWS}`,
  hlc: `${String(1_000_000 + i).padStart(13, "0")}-0000-1`,
  op: "upsert",
  snapshot: { n: i, note: filler },
}));

let t = performance.now();
for (let i = 0; i < TOTAL; i += BATCH) {
  const r = await call("/v1/push", "tok-a1", { changes: changes.slice(i, i + BATCH) });
  if (r.status !== 200) throw new Error(`push ${i}: ${r.status} ${JSON.stringify(r.body)}`);
}
console.log(`push ${TOTAL} changes in batches of ${BATCH}: ${ms(t)}`);

t = performance.now();
const again = await call("/v1/push", "tok-a1", { changes: changes.slice(0, BATCH) });
console.log(`retry one batch: stored ${again.body.stored}, ignored ${again.body.ignored} (${ms(t)})`);

t = performance.now();
let after = 0, pulled = 0, gaps = 0, pages = 0;
for (;;) {
  const r = await call(`/v1/pull?after=${after}`, "tok-a2");
  if (!r.body.changes.length) break;
  for (const c of r.body.changes) { if (c.seq !== after + 1) gaps++; after = c.seq; }
  pulled += r.body.changes.length; pages++;
}
console.log(`pull all as another device: ${pulled} changes, ${pages} pages, ${gaps} gaps (${ms(t)})`);

t = performance.now();
let next = "|", rows = 0, newest = true;
while (next) {
  const r = await call(`/v1/snapshot?after=${encodeURIComponent(next)}`, "tok-a2");
  for (const row of r.body.rows) if (JSON.parse(row.snapshot).n < TOTAL - ROWS) newest = false;
  rows += r.body.rows.length; next = r.body.next;
}
console.log(`new-device snapshot: ${rows} rows, all newest: ${newest} (${ms(t)})`);

const other = await call("/v1/pull?after=0", "tok-b1");
const notReady = await call("/v1/pull?after=0", "tok-c1");
const revoked = await call("/v1/pull?after=0", "tok-revoked");
const none = await call("/v1/pull?after=0", "nobody");
console.log(`hospital B sees ${other.body.changes.length} of A's changes`);
console.log(`hospital without a binding: ${notReady.status} ${notReady.body.error}`);
console.log(`revoked device: ${revoked.status}; unknown token: ${none.status}`);
