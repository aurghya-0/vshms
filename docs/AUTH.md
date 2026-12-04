# Sign-in, sessions and access (task B3)

Status: built and tested; **needs the mentor's security review before it is merged to `main`** (docs/TASKS.md, B3).

## First run

```bash
uv run vshms create-admin --username owner --name "Owner Name"   # asks for a password twice
uv run vshms set-pin owner                                          # optional 4-digit PIN for quick switching
```

`create-admin` seeds the seven default roles and makes the first administrator. It refuses to run once any user exists. Until B4 (the admin screens) lands, `set-pin` and `set-password` are how PINs and passwords are set or reset; a reset also lifts a lockout. Each is written to the audit log.

## How it works

- **Passwords and PINs** are stored only as argon2id hashes (`argon2-cffi`). A password needs 8+ characters; a PIN is exactly 4 ASCII digits.
- **Sessions** are Starlette `SessionMiddleware` cookies, signed with a key generated on first run and kept in `<data_dir>/session.key` (mode 0600, never in the repository). The cookie holds only a user id, a last-activity time and a CSRF token; it is `HttpOnly`, `SameSite=Lax` and has no expiry, so it goes when the browser closes. `Secure` is off because the app is served over plain HTTP on the local machine or LAN: terminate TLS in front of it for any wider use.
- **Idle lock:** after `VSHMS_IDLE_LOCK_MINUTES` (default 10) with no click, the person is signed out and the sign-in screen opens on their name for the PIN. Another person may switch in instead.
- **Lockout:** 5 wrong PINs or passwords in a row lock the account for 15 minutes (`LOCKOUT` in `core/auth.py`; a workflow default, not a legal value). The count is shared between PIN and password. The right PIN is refused while locked. A successful sign-in or a console reset clears it.
- **CSRF:** every unsafe request (POST/PUT/PATCH/DELETE) must carry the session's token, in the `X-CSRF-Token` header (HTMX, set on `<body>`) or a `csrf_token` form field (a small script adds it to plain forms). Sign-in is always checked. Other requests that arrive with no session cookie have no ambient credential to abuse and are left to the sign-in check. The token is replaced at sign-in.
- **Access:** `require_ui("code")` (screens) and `require("code")` (JSON API) read the signed-in person's permissions from their roles on every request, so a role change or deactivation takes effect on the next click. Signed-out people are sent to `/login?next=...` (HTMX gets `HX-Redirect`, the API gets 401).
- **Audit:** `login.success`, `login.failed`, `login.locked`, `logout`, `user.created`, `user.pin_set`, `user.password_set`. Events hold IDs and the method only: never a typed username, PIN or password.

## Known limits

- A failed attempt against an unknown username is recorded with no actor (so a flood of guesses does not lock anyone out, and also does not name anyone).
- Locking is per account, not per device, so someone can lock a colleague out for 15 minutes by guessing wrongly. On a single-site offline system this trades availability for brute-force safety; an administrator can reset it at the console.
- The OPD patient, queue and billing screens run on the real database (patients, tokens, invoices); access is permission-checked.

## The admin screens (/admin)

SQLAdmin reuses this session: not signed in goes to `/login`; signed in without `admin.masters` is refused. Its forms carry no CSRF token, so a post whose `Origin` names another site is refused and the cookie is SameSite=Lax. **For the mentor's security review.** Nothing can be deleted there, hashes are never shown, and every create or change is audited (field names only).
