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

## Account run (workers.dev, Free plan), 05-12-2026

Run from a computer in India over its normal broadband; the same `bench.mjs` as above.

| Check | Local | Account |
|---|---|---|
| Push 10,000 changes in batches of 500 | 2.9 s | 23.2 s (about 1.2 s per batch) |
| Retry one batch already stored | 0 stored, 500 ignored | same, 1.4 s |
| Another device pulls everything | 10 pages, no gaps, 0.5 s | same, 5.6 s |
| New device's first copy from `latest` | 2,000 rows, all newest, 0.1 s | same, 2.1 s |
| Hospital B pulls / binding not deployed / revoked or unknown token | 0 of A's / 503 / 401 | same |

- Requests are served from Cloudflare's **Mumbai** edge (`cf-ray` ends in `BOM`); connecting
  takes about 20 ms.
- Both databases report `running_in_region: APAC` (`wrangler d1 info`); D1 does not say which
  city. Each database round trip costs roughly **150–250 ms** from Mumbai: a refused token (one
  control-database lookup) takes 160–410 ms, an empty pull (two lookups) 300–580 ms.
- What it means for VSHMS: the batch of 500 stays (fewer, larger requests suit the distance);
  a normal sync round, with a few changes, takes about a second; a day's backlog of 10,000
  changes uploads in under half a minute; a new computer copies 10,000 changes in about 6 s.
  Signing in online and connecting a computer take well under a second of network time.

### Adding a hospital while requests run (same day)

Two clients asked the Worker in a loop from 36 s before to 135 s after the redeploy: one as
hospital C (registered, no database yet, so 503 "not ready") and one as hospital A. Hospital C's
database was created (`d1 create --location apac`) and given its tables, its binding added, then
`wrangler deploy` run.

- `wrangler deploy` took **13.7 s**. Hospital C changed from 503 to 200 **11.5 s** after it
  started, and stayed 200 for all 259 requests after that: no mixing of old and new versions.
- Hospital A: **379 requests, all 200**, no slower during the deploy (0.34 s average against
  0.37 s before; slowest 0.56 s). Adding a hospital does not disturb the others.
- So `add-hospital` (create the database, apply the schema, deploy, record the hospital) takes
  well under a minute, and a hospital can connect its computers as soon as it finishes.

Everything was deleted afterwards (the Worker and the four spike databases).

## From Cloudflare's documentation (checked 05-12-2026)

- A `db.batch()` counts as **one query** towards the per-request limit (50 on Free, 1,000 on
  Paid), so one push is one query whatever its size. Each statement still has at most 100 bound
  parameters and 100 KB of SQL.
- Database size: **500 MB on Free, 10 GB on Paid** (not raisable). A real hospital needs Paid.
- About **5,000 bindings** per Worker, so one binding per hospital is not the limit.
- Location hints: `apac` is supported for D1 and is best-effort, not guaranteed.
- Time Travel (point-in-time restore): 30 days on Paid, 7 on Free.

## Not yet checked (needs the owner's Cloudflare account; before the first hospital goes live)

- ~~Adding a hospital: do requests fail during the redeploy, and how long does it take?~~ Done,
  see "Adding a hospital while requests run".
- ~~Real latency from India~~ and ~~where the databases land~~: done, see "Account run".

TypeScript was used for the Worker; Python Workers were not tried.
