# 0008. Cloud relay on a Cloudflare Worker with D1, and device-only PINs

Status: **accepted by the owner** (05-12-2026), pending the spike. Owner's decisions are in [docs/SYNC.md](../SYNC.md); needs a spike (SYNC.md part 1) and the mentor's security and compliance review.

## Decision

- The cloud relay is a Cloudflare Worker (`relay/`, TypeScript). Hospitals, branches, devices and passwords are in one D1 control database. Each hospital's data is in its own D1 database, bound to the Worker. Adding a hospital is a provider script that creates the database, adds the binding and redeploys (under a minute, no downtime). This replaces "the same FastAPI app on PostgreSQL in an Indian region" in PLAN.md §4–5 for the relay. Devices keep SQLite and the outbox protocol of ADR 0003.
- Online mode is switched on by `VSHMS_CLOUD_URL` in `.env`. Without it, an install is fully offline and ADR 0007 (PIN-only) applies unchanged.
- In online mode a device is enrolled once with the hospital code and hospital password and keeps only a revocable device token. A person's first sign-in on each device uses their password, checked by the relay; after that they use a PIN that is stored only on that device and never synced.
- Rows are stored readable in D1, outside India (no India location exists for D1).

## Why

The owner wants off-site backup, sync without a LAN hub, branches and remote access, and prefers Cloudflare to running a server. Passwords protect anything that crosses the internet; PINs stay for the fast switching a shared computer needs (ADR 0007).

## Consequences

- PIN fields move off the synced `core_user` table to a local table.
- Only someone with Cloudflare access can add a hospital, and the Worker configuration grows one binding per hospital. The owner accepted this over a Durable Object per hospital, which avoids the redeploy but loses D1's tools (docs/SYNC.md, "Why D1 per hospital, with a redeploy"). Durable Objects remain the fallback for self sign-up or hundreds of hospitals.
- A second language (TypeScript) and Node tooling (`wrangler`) enter the repository for `relay/`, approved by the owner.
- A device that hasn't reached the relay for 7 days warns but never blocks sign-in, so revocations may lag on a computer that stays offline.
- Data residency changes from PLAN.md's "India region"; the privacy notice must say so. TODO(compliance): verify with the mentor.
