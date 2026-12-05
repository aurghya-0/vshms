# VSHMS relay

The Cloudflare Worker that hospital computers sync through (plan: [docs/SYNC.md](../docs/SYNC.md), decision: [ADR 0008](../docs/adr/0008-cloud-relay-on-cloudflare-d1.md)). It holds one control database (hospitals, branches, enrolled computers) and one D1 database per hospital (the change log). Every hospital computer stays a full offline node; the relay only stores and hands out changes.

## Develop

Needs Node 24. From this folder:

```bash
npm install
npm test                 # vitest + Miniflare: the Worker against local D1
npm run typecheck
```

To try it with the desktop app on one computer:

```bash
VSHMS_HOSPITAL_PASSWORD="<a synthetic phrase>" VSHMS_ADMIN_PASSWORD="<another>" npm run add-hospital -- --local --code TST --name "Test Hospital" --site A="Test Branch A" --admin admin.tst --admin-name "Test Admin"
npm run dev              # http://127.0.0.1:8787
```

Then start the app with `VSHMS_CLOUD_URL=http://127.0.0.1:8787` and `VSHMS_HOSPITAL_CODE=TST`; it asks to connect the computer. (`--local` adds a binding to `wrangler.toml`: don't commit that line.)

## Add a hospital (provider only)

From a clean, up-to-date `main`, after `npx wrangler login`:

```bash
npm run add-hospital -- --code KMH --name "<hospital name>" --site A="<branch name>" --admin <username> --admin-name "<full name>"
```

It asks for the hospital password and a temporary password for the first administrator, creates the hospital's D1 in the Asia-Pacific location, applies `migrations/hospital`, adds the binding to `wrangler.toml`, commits and redeploys, then records the hospital, its branches and the administrator (who changes the temporary password at first sign-in). Never edit the hospital bindings in `wrangler.toml` by hand.

## Endpoints

| Endpoint | Part | What it does |
|---|---|---|
| `POST /v1/enrol` | 3 | Hospital code + hospital password → device token, branch and device code |
| `POST /v1/login` | 4 | Device token + username + password → who the person is; a temporary password gives a one-time ticket to change it |
| `POST /v1/password` | 4 | Device token + current password or ticket → new password |
