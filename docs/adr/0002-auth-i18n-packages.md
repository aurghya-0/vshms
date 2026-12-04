# 0002. Packages for login, admin screens and translations

Status: accepted (approved by the project owner when Phase 0 was resumed).

We add four packages, all already named in PLAN.md section 4:

| Package | Used for | Notes |
|---|---|---|
| `argon2-cffi` | Hashing passwords and PINs (B3) | Wheels for Windows, macOS and Linux |
| `itsdangerous` | Signing session cookies (Starlette `SessionMiddleware`, B3) | Pure Python |
| `sqladmin` | Master-data screens at `/admin` (B4) | Pulls in `wtforms`; pure Python |
| `babel` | Translation catalogues and Indian number formats (B5) | Pure Python |

Passwords and PINs are never stored in plain text or with a fast hash. PINs are only four digits, so they are hashed as well, but they are a convenience for switching users on a shared PC, not a second factor: five wrong attempts lock the PIN, and the password still guards the account.

## Later approvals

`greenlet` (needed by `sqladmin`), `pywebview` (extra `desktop`), `sqlcipher3-binary` (extra `encrypted`) and `pyinstaller` (group `build`) were approved when the work reached B4, C1, C2 and C3.
