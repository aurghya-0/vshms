# Cloud relay spike: results (docs/SYNC.md part 1)

Throwaway code: a Worker with a control D1 and two hospital D1s, seeded by `seed.mjs`, measured by
`bench.mjs`. Synthetic data only.

    npm install && node seed.mjs --local && npm run dev     # then, in another window:
    node bench.mjs

## Local run (wrangler 4.171, local D1), 05-12-2026

| Check | Result |
|---|---|
| Push 10,000 changes in batches of 500 | 2.9 s |
| Retry one batch already stored | 0 stored, 500 ignored (idempotent by device and outbox seq) |
| Another device pulls everything | 10,000 changes in 10 pages, no gaps in the server sequence, 0.5 s |
| New device's first copy from `latest` | 2,000 rows, each the newest version (higher HLC won), 0.1 s |
| Hospital B pulls | sees none of hospital A's changes |
| Hospital whose binding is not deployed | 503 "hospital not ready" |
| Revoked or unknown device token | 401 |

## From Cloudflare's documentation (checked 05-12-2026)

- A `db.batch()` counts as **one query** towards the per-request limit (50 on Free, 1,000 on
  Paid), so one push is one query whatever its size. Each statement still has at most 100 bound
  parameters and 100 KB of SQL.
- Database size: **500 MB on Free, 10 GB on Paid** (not raisable). A real hospital needs Paid.
- About **5,000 bindings** per Worker, so one binding per hospital is not the limit.
- Location hints: `apac` is supported for D1 and is best-effort, not guaranteed.
- Time Travel (point-in-time restore): 30 days on Paid, 7 on Free.

## Not yet checked (needs the owner's Cloudflare account; before the first hospital goes live)

- Adding a hospital: create the D1, add the binding, redeploy. Do requests fail during the
  redeploy? How long does it take?
- Real latency from India to the `apac` location, to size push and pull batches.
- Where the databases actually land.

TypeScript was used for the Worker; Python Workers were not tried.
