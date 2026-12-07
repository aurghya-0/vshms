# Sign-in, sessions and access (task B3)

Status: built and tested; **needs the mentor's security review before it is merged to `main`** (docs/TASKS.md, B3).

## First run

In the installed program, the sign-in screen asks for the first administrator (full name, username and a 4-digit PIN twice) while no one has been set up on the computer, then signs them in. It is not offered on a computer connected to the cloud, where people come from the hospital's records. From a development copy, the console does the same:

```bash
uv run vshms create-admin --username owner --name "Owner Name"   # asks for a 4-digit PIN twice
uv run vshms set-pin owner                                          # resets a PIN (and lifts a lockout)
```

`create-admin` seeds the default roles and makes the first administrator. It refuses to run once any user exists. After that, the administrator adds everyone else on **Staff** (`/settings/staff`): a name, a PIN and one or more roles. `set-pin` stays as the console fallback if the only administrator forgets their PIN. Every change is written to the audit log.

## PIN only on the hospital computer

Everyone signs in by choosing their name and typing a 4-digit PIN; there is no password screen. PINs made of one repeated digit or a straight run (`0000`, `1234`, `4321`) are refused (`is_guessable_pin` in `core/auth.py`). The password functions remain in `core/auth.py` for the cloud relay, which is reached over the internet and must not rely on a 4-digit PIN.

## Staff and roles

One person may hold several roles (a nurse who also covers reception) and may do whatever any of them allows. The default roles (`DEFAULT_ROLES` in `core/permissions.py`):

| Role | May do |
|---|---|
| Administrator | everything, including Staff, Doctors, modules and voiding stock |
| Manager | see patients, bills and stock; approve purchase orders and indents |
| Doctor | see patients and the OPD queue; listed in the queue (a linked `Practitioner`) |
| Nurse | dispense ordinary medicines, see stock, request stock from the store |
| Reception | register patients, issue tokens, make bills, dispense ordinary medicines, see stock |
| Pharmacist | add and manage medicines, suppliers and stores; receive, adjust and issue stock; order; dispense every medicine including scheduled drugs |
| Billing | make bills and refunds |
| Laboratory | see patients |

- Dispensing Schedule H, H1, X and NDPS drugs needs `pharmacy.dispense_scheduled` (pharmacist and administrator by default). `TODO(compliance): verify` with the mentor that this matches the Drugs and Cosmetics Rules, 1945 and the Pharmacy Act, 1948 for small hospitals.
- The last active administrator can be neither switched off nor lose the Administrator role, so the hospital cannot lock itself out.
- People are never deleted: they are switched off, and their past work keeps their name. A doctor who loses the Doctor role or is switched off stays on old bills but takes no new tokens.
- A visiting consultant who never signs in is added on **Doctors** (`/settings/doctors`) instead.
- Migration `890d2db9cd13` gives databases set up before this the new default grants and the Manager role, but leaves any grant an administrator removed by hand removed.

## How it works

- **PINs** (and relay passwords) are stored only as argon2id hashes (`argon2-cffi`). A PIN is exactly 4 ASCII digits and not guessable; a password needs 8+ characters.
- **Sessions** are Starlette `SessionMiddleware` cookies, signed with a key generated on first run and kept in `<data_dir>/session.key` (mode 0600, never in the repository). The cookie holds only a user id, a last-activity time and a CSRF token; it is `HttpOnly`, `SameSite=Lax` and has no expiry, so it goes when the browser closes. `Secure` is off because the app is served over plain HTTP on the local machine or LAN: terminate TLS in front of it for any wider use.
- **Idle lock:** after `VSHMS_IDLE_LOCK_MINUTES` (default 10) with no click, the person is signed out and the sign-in screen opens on their name for the PIN. Another person may switch in instead.
- **Lockout:** 5 wrong PINs in a row lock the account for 15 minutes (`LOCKOUT` in `core/auth.py`; a workflow default, not a legal value). The right PIN is refused while locked. A successful sign-in, or a new PIN set on Staff or at the console, clears it.
- **CSRF:** every unsafe request (POST/PUT/PATCH/DELETE) must carry the session's token, in the `X-CSRF-Token` header (HTMX, set on `<body>`) or a `csrf_token` form field (a small script adds it to plain forms). Sign-in is always checked. Other requests that arrive with no session cookie have no ambient credential to abuse and are left to the sign-in check. The token is replaced at sign-in.
- **Access:** `require_ui("code")` (screens) and `require("code")` (JSON API) read the signed-in person's permissions from their roles on every request, so a role change or deactivation takes effect on the next click. Signed-out people are sent to `/login?next=...` (HTMX gets `HX-Redirect`, the API gets 401).
- **Audit:** `login.success`, `login.failed`, `login.locked`, `logout`, `user.created`, `user.changed`, `user.activated`, `user.deactivated`, `user.pin_set`, `practitioner.created`, `practitioner.available`, `practitioner.unavailable`. Events hold IDs and the method only: never a typed username, PIN or password.

## Known limits

- A failed attempt against an unknown username is recorded with no actor (so a flood of guesses does not lock anyone out, and also does not name anyone).
- Locking is per account, not per device, so someone can lock a colleague out for 15 minutes by guessing wrongly. On a single-site offline system this trades availability for brute-force safety; an administrator can give a new PIN on Staff.
- The OPD patient, queue and billing screens run on the real database (patients, tokens, invoices); access is permission-checked.

## The admin screens (/admin)

SQLAdmin reuses this session: not signed in goes to `/login`; signed in without `admin.masters` is refused. Its forms carry no CSRF token, so a post whose `Origin` names another site is refused and the cookie is SameSite=Lax. **For the mentor's security review.** Nothing can be deleted there, hashes are never shown, and every create or change is audited (field names only).
