# 0007. PIN-only sign-in on the hospital computer

Status: **accepted by the project owner (December 2026). Needs the mentor's security review**, as B3 does.

Still applies to offline installs. Installs connected to the cloud relay sign in with a password the first time on each device and then a device-only PIN: see [ADR 0008](0008-cloud-relay-on-cloudflare-d1.md).

## Decision

On the local app, everyone signs in by choosing their name and typing a 4-digit PIN. There is no password screen. `create-admin` asks for a PIN; `set-password` is gone from the console. The password functions stay in `core/auth.py` for the cloud relay, which is reachable from the internet and must not rely on four digits.

This replaces the line in ADR 0002 that "the password still guards the account" for the local app.

## Why

Small hospitals share one or two computers among people who switch many times a shift. A password nobody remembers gets written on the monitor, which is worse than a PIN.

## What keeps a PIN reasonable

- The app is served on the local machine or LAN only, never on the internet.
- Five wrong PINs lock the account for 15 minutes, so 10,000 combinations cannot be tried quickly.
- PINs that are one repeated digit or a straight run (`0000`, `1234`, `4321`), the most common choices, are refused.
- PINs are stored only as argon2id hashes.
- The idle lock signs a person out after 10 minutes without a click.
- Every sign-in, failure, lockout and staff change is audited.

## Risks for the review

- Anyone who sees a colleague type their PIN can act as them. Training and the idle lock are the controls.
- Someone can lock a colleague out for 15 minutes by guessing wrongly. An administrator can give a new PIN on Staff.
- If a site later exposes the app beyond its LAN, it needs passwords or a second factor again.
