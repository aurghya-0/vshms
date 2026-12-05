# Online sync through Cloudflare D1: plan

Status: **agreed by the owner** (05-12-2026); needs the mentor's security and compliance review. Nothing here is built yet. The decision is recorded in [ADR 0008](adr/0008-cloud-relay-on-cloudflare-d1.md). This plan changes PLAN.md §5 (the relay was going to be FastAPI on PostgreSQL in India) and ADR 0007 (PIN-only sign-in).

## Decisions so far (owner, 05-12-2026)

| Question | Decision |
|---|---|
| What sync is for | All four: off-site backup, devices syncing over the internet (no LAN hub needed), several branches of one hospital, and the owner or a doctor working from home |
| How the app reaches D1 | Through a **Cloudflare Worker** (the "relay"). A hospital's `.env` never holds a Cloudflare key |
| Tenancy | **One D1 database per hospital**, plus one D1 control database for hospitals, devices and passwords. Adding a hospital means a short redeploy, which the owner accepted |
| Offline installs | With no cloud settings in `.env`, nothing changes: PIN-only sign-in as in ADR 0007 |
| Getting onto the cloud | **The provider creates each hospital.** A device is enrolled once with the hospital code and hospital password, and then keeps only a **revocable device token** |
| Sign-in when online | The first sign-in on each device uses the person's **password, checked by the relay** (needs internet). After that it's a **PIN that exists only on that device** |
| What the cloud can read | **Readable rows**, stored outside India (Cloudflare's Asia-Pacific location). Must be stated in the privacy notice |
| Shared across branches | Patients and their records, staff accounts, price lists and the medicine catalogue. **Stock stays per branch** |
| Working from home | The **same desktop app**, installed on the laptop, enrolled as another device |
| Relay tooling | **TypeScript, Node and `wrangler` approved** for `relay/` |
| A device offline for long | **Never blocks sign-in.** After 7 days without reaching the relay, a warning shows that revoked staff and devices may still work on this computer. Clinical work must not stop because the internet is down |
| Joining with existing data | An offline install that already has data may become the **first device of a branch** and uploads everything. A second install with its own data can't join the same hospital in v1 (its masters and UHIDs would clash); it must start empty and pull |

## How it fits together

```
 Branch A                          Cloudflare                          Branch B
 ┌──────────────┐  HTTPS   ┌──────────────────────────┐  HTTPS   ┌──────────────┐
 │ VSHMS device │ ───────► │ Worker "vshms-relay"     │ ◄─────── │ VSHMS device │
 │ SQLite+outbox│ push/pull│  checks device token     │ push/pull│ SQLite+outbox│
 └──────────────┘          │  control D1: hospitals,  │          └──────────────┘
 Owner's laptop ─────────► │   sites, devices, users' │
 (same app)                │   passwords              │
                           │  hospital D1 (one each): │
                           │   change log + latest row│
                           └──────────────────────────┘
```

Every device stays a full node: its own SQLite database, working offline for days. The relay only stores and hands out changes. No screen depends on it (rule 1).

## Settings (`.env`)

```
VSHMS_CLOUD_URL=https://vshms-relay.example.workers.dev   # set = online mode; empty = offline install
VSHMS_HOSPITAL_CODE=KMH                                    # not secret; can also be typed at enrolment
```

- The hospital password is **never** put in `.env`. It's typed once on the "Connect this computer" screen.
- What the device keeps after enrolment (device token, site code, device code) goes in a local, never-synced table. Protecting the token with Windows DPAPI is a later step. Until then it's as safe as the database file.
- `site_code` and `device_code` are **assigned by the relay at enrolment**, so two devices can never share a code. Invoice numbers and UHIDs include these codes (rule 5). In online mode, the `.env` values for them are ignored.

## Sign-in

### Offline install (no `VSHMS_CLOUD_URL`)

Unchanged: choose your name and type your PIN. The administrator is created with `create-admin`.

### Online install

1. **Enrol the computer, once.** A hospital administrator types the hospital code and hospital password, then chooses the branch. The relay checks them, gives this device a token, a site code and a device code, and the device pulls the hospital's data.
2. **First sign-in for a person on this device.** They type their username and password. The relay checks the password, using the device token. They then choose a PIN for this device.
3. **Every time after that:** choose your name and type your PIN, offline, as today. Lockout, guessable-PIN rules and the idle lock are unchanged.
4. **Staff changes:**
   - Creating staff or resetting a password needs internet. The relay holds password hashes; devices never do.
   - A new person gets a temporary password that must be changed at first sign-in.
   - Deactivating a person syncs to every device. On a device, their PIN stops working after its next sync.
5. **A lost or stolen computer:** an administrator revokes the device. Its token stops working at once, so it can't push or pull any more. Data already on it is protected only by disk or SQLCipher encryption.

### Code change this needs

PIN data (`pin_hash`, `pin_failures`, `pin_locked_until`) lives on `core_user`, which syncs. It moves to a new local table, `core_device_pin` (user, PIN hash, failures, locked until). That table is not a `SyncBase` table, so it never syncs. A migration copies the existing PINs across and removes PIN hashes from outbox snapshots not yet pushed. Wrong tries and the lockout are counted per computer, for passwords too. `core_user.password_hash` is left unused in online mode.

## The relay (Cloudflare Worker)

- **Code:** in this repository under `relay/`, written in TypeScript. TypeScript is the mature way to use D1. Python Workers are newer and more limited, and the spike will confirm this. It needs Node and `wrangler` as development tools (approved by the owner).
- **Control D1:**
  - `hospital`: code, name, hospital password hash;
  - `site`: the branches;
  - `device`: token hash, site, device code, revoked;
  - `user_login`: hospital, username, password hash, must-change flag, failures;
  - its own audit log.
- **Hospital D1, one per hospital:**
  - `change`: server sequence, table, row id, HLC, op, snapshot JSON, site, device, received at. Append-only, and it doubles as the off-site backup.
  - `latest`: the newest snapshot per table and row, used to set up a new device without replaying everything.
- **Endpoints (v1), all over HTTPS:**

  | Endpoint | Who calls it | What it does |
  |---|---|---|
  | `POST /v1/enrol` | Hospital code + hospital password | Returns the device token, site code and device code |
  | `POST /v1/login` | Device token + username + password | Returns OK, or must change |
  | `POST /v1/password` | Device token | Change or reset a password (needs the right permission) |
  | `POST /v1/push` | Device token | A batch of outbox entries; idempotent by device and outbox `seq` |
  | `GET /v1/pull?after=N` | Device token | Changes after server sequence N that this device's branch may see |
  | `POST /v1/devices/{id}/revoke` | Device token | Administrator only |

- **Adding a hospital (provider script, `relay/scripts/add-hospital`):** run by you, from a computer with Cloudflare access. In under a minute it:
  1. creates the hospital's D1 database (`wrangler d1 create vshms-h-<code>`) and applies the hospital schema;
  2. adds its binding (`H_<CODE>`) to the Worker configuration, commits that change, and redeploys the Worker. A redeploy has no downtime; requests already running finish on the old version;
  3. records the hospital, its branches and its first administrator in the control database.

  Turning a hospital off is a flag in the control database and needs no redeploy.
- **Finding a hospital's database:** the control database maps each hospital to its binding name, and the Worker looks the binding up by that name. A hospital whose binding isn't deployed yet gets a clear "not ready" answer, not an error.
- **Deploying safely:** the hospital script deploys only from a clean, up-to-date `main`. That way adding a hospital never ships unreleased relay code. Relay code releases use the same `wrangler deploy`, so the bindings in the configuration file must never be edited by hand.
- **Order of changes:** D1 runs one write at a time per database. Each push is one D1 batch (a single transaction), so the server sequence that pull relies on has no gaps or reordering.

### Why D1 per hospital, with a redeploy

A Worker can only use the D1 databases bound in its configuration, so each new hospital means a redeploy. The owner accepted that (05-12-2026): it takes under a minute, and you add hospitals yourself.

| Option | Redeploy for a new hospital | Why not chosen |
|---|---|---|
| **D1 per hospital, bound** (chosen) | Yes, under a minute | Only you (or CI) can add a hospital; the configuration grows one line per hospital |
| D1 per hospital, through Cloudflare's management API | No | Every sync becomes a slower, rate-limited management call, and the Worker would hold a key to every database on the account |
| One shared D1 | No | About 10 GB for everyone, and every query must filter by hospital correctly |
| A Durable Object per hospital | No | Not D1: no dashboard or `wrangler d1 execute` for looking at a hospital's data, and it needs the paid Workers plan. The fallback if self sign-up or hundreds of hospitals are ever wanted |

## The sync protocol

- **Push:** a background thread sends unpushed outbox entries in batches and marks them `pushed_at` when the relay confirms. Rows created before the outbox existed are back-filled into it once, at enrolment (ADR 0003, consequences).
- **Pull:** the device asks for changes after the last server sequence it saw. It applies them through an **inbox**, which skips outbox capture so they aren't re-queued. Then the HLC follows each received stamp.
- **Merge rules:**
  - **Append-only tables** (clinical, financial, stock movements, audit): the row is inserted if it's missing. Rows never conflict, because ids are UUIDv7.
  - **Mutable tables** (settings, masters, patient demographics, staff): the higher HLC wins per row. A conflict review screen comes later (PLAN M14).
- **What each branch receives:**
  - **Whole hospital:** patients and their clinical and billing records, staff and roles, masters (departments, doctors, service rates, medicine catalogue, reference data), module settings.
  - **Own branch only:** stores, stock batches and movements, GRNs, purchase orders, indents, beds and wards, policies set per branch.
  - The full list of tables, one by one, goes in `src/vshms/sync/scope.py` with a test that every syncable table is listed.
- **Status:** the sidebar's "Works offline" area shows "Synced 3 min ago", "Offline since 10:42" or "Device revoked".
- **Retries:** exponential backoff, and the device tolerates days offline. Nothing on a screen waits for sync.

## Work, in order

Each part is small, tested, and merged after the full check.

1. **ADR and spike** (no product code). **Local half done** (`spikes/cloud_relay/RESULTS.md`); the owner chose on 05-12-2026 to build parts 2–7 first and run the account checks before the first hospital goes live. **Account run 05-12-2026:** latency from India and where the databases land are measured (served from Mumbai, databases in APAC, 150–250 ms per database round trip; batches of 500 stay). Adding a hospital is also checked: the redeploy takes about 14 s, the new hospital answers after about 12 s, and other hospitals see no failed or slower requests. The account checks are done.
   The checks:
   - a Worker with the D1 control database and two hospital D1 databases;
   - the add-a-hospital script: time it, and check requests during the redeploy don't fail;
   - push and pull of 10,000 changes, and timing for a new device's first pull;
   - confirm D1 limits: size per database, how many D1 bindings one Worker may have, the Asia-Pacific location hint, and point-in-time restore (Time Travel);
   - TypeScript vs Python Workers.
2. **Done (05-12-2026). Local PIN table and cloud settings:** move the PIN to `core_device_pin`, add `VSHMS_CLOUD_URL` and `VSHMS_HOSPITAL_CODE`, and switch modes by them. Offline installs behave exactly as today.
3. **Done (05-12-2026). Relay: control database and enrolment.** The Worker lives in `relay/` (tests: `npm test`, also run by the main gate). Device codes are numbers unique across the hospital, because document numbers carry no branch code; an install that joins with records keeps its code if free. Enrolment locks for 15 minutes after 5 wrong hospital passwords. Also the provider script and the "Connect this computer" screen.
4. **Done (05-12-2026). Online sign-in.** The first time on a computer a person signs in with a password the relay checks; a temporary password is changed at once (with a one-time ticket from the relay, so no password is kept in the browser); then they choose a PIN for this computer. The same steps reset a forgotten PIN. The provider script makes the first administrator. On an online install the staff screen gives new people a temporary password instead of a PIN, and resets a forgotten password; the administrator confirms each change with their own password, and nothing is saved if the relay refuses or can't be reached. Settings → Computers lists the hospital's computers and revokes one; a revoked computer keeps working but stops syncing.
5. **Done (05-12-2026). Push.** A background thread in the app (not Huey: a desktop install is one process, and the outbox is already the queue) pushes unsent outbox entries in batches of 500 every minute, waiting up to 30 minutes between tries while offline. The relay ignores an entry it already holds, so a lost answer just means sending again. Before the first push every row without an outbox entry gets one (back-fill). The sidebar shows "Synced 3 min ago", "Offline since 10:42", "Not synced yet" or "Computer revoked".
6. **Done (05-12-2026). Pull.** After each push the background thread pulls the hospital's other changes page by page (1,000 at a time) and applies them without re-queuing them: append-only rows are inserted if missing, other rows take the higher HLC. Branch-only tables (`src/vshms/sync/scope.py`, with a test that every syncable table is listed) are skipped for other branches; beds, wards and OPD tokens stay hospital-wide because hospital-wide rows point at them. A change that can't be applied (a code both computers used, a table from a newer version) is set aside in `sync_parked`, retried at every pull, and counted on Settings → Computers. The audit log now has one hash chain per database, so every computer's log can be checked anywhere. On a later computer the first administrator arrives by sync; they are created locally only after a first pull finds the hospital empty. A new computer replays the whole change log; starting from `latest` instead is an optimisation left for later.
7. **Done (05-12-2026). Sync simulation and durability.** `tests/sync_sim/test_convergence.py`: three computers make, rename and audit with partitions, skewed clocks (up to two hours) and lost push answers; after a quiet round all hold the same rows, every audit event is everywhere, and the relay holds every outbox entry once (Hypothesis). `tests/durability/test_sync_kill.py` kills a computer mid-pull and mid-push: the database stays intact, a pull keeps only whole pages, nothing is marked sent that the relay doesn't have, and finishing afterwards leaves everything exactly once.

Tests: the Worker with vitest and Miniflare (local D1). The Python side runs against an in-process fake relay, mocking only the HTTP boundary (CLAUDE.md testing rules).

## Known gaps (found while building parts 2–6)

To check and fix before the first hospital goes live:

- **Fixed (05-12-2026): screens filter by branch.** The OPD queue, the bed board and ward settings show this branch's rows only. OPD tokens are unique per branch and day; the first computer of a branch issues plain tokens (A-07), the others add their code (A2-07), so tokens never clash even offline (owner's choice).
- **Fixed (05-12-2026): codes made on two computers.** If two computers make the same department, service, stock item or store code while apart, the second is set aside, and Settings → Computers lists it: an administrator gives the one made here a new code, which every computer then gets, and the set-aside record is saved (`sync.clashes`). Usernames and role codes are listed but not renamed there, since they are used to sign in and give access; online, the relay keeps usernames unique and roles come from one computer.
- **Fixed (05-12-2026): one-row settings.** The IPD and nursing policies and each module's on/off switch have a fixed id (`core.ids.fixed_id`), the same on every computer, so two computers that each make one make the same row and the later edit wins. Migration `e1a5c4d7f6b8` re-keys existing rows and their unsent outbox copies.
- **Seeded rows.** Default roles are made with random ids at first start. Only one computer may join bringing data, which avoids most clashes, but a computer that ran first-start before connecting has its own roles.
- **Fixed (05-12-2026): rows made before connecting** take the branch code the install joined (rows and unsent outbox copies), so its wards and stock belong to that branch. Their `device_id` keeps the old code; it is informational only.
- **Fixed (05-12-2026): a moved relay.** At start-up, a `VSHMS_CLOUD_URL` that differs from the address stored at connection replaces it (audited as `sync.relay_moved`); the device token stays valid.
- **Audit chains:** a database restored onto a second computer would share its chain id with the first. Someone with direct database access could add a whole forged chain; the mentor's security review should look at this.
- **Fixed (05-12-2026): the staff list** on an online install says "No PIN here yet" for someone who has not chosen a PIN on this computer. The connect and first sign-in screens are translated into Hindi, Bengali and Marathi.

## Still to decide

- **Compliance:** storing readable health data outside India. TODO(compliance): verify DPDP Act cross-border transfer rules and ABDM expectations with the mentor, and update the privacy notice.
- **Cost and limits:** the D1 and Workers plan, the size cap per hospital database (about 10 GB), the number of bindings per Worker (to confirm in the spike), and keeping the `change` log small (compacting it into `latest`).
- **Extra backup:** besides D1's own point-in-time restore, a nightly export of each hospital's database to R2 storage. Worth doing; it is not in v1.
- **Security review:** the mentor reviews enrolment, tokens and password handling, as was required for ADR 0007.
