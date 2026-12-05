// What a hospital administrator does from the staff and computers screens (docs/SYNC.md, part 4).
// Each request names the administrator and carries their own password, checked here like a
// sign-in. Whether that person may manage staff is checked by the hospital computer, which
// holds the roles; the relay doesn't read roles yet. TODO(security): the mentor reviews this.
//
// POST /v1/users         {actor, actor_password, user_id, username, full_name, temporary_password}
//   Make a login, or give an existing one a new temporary password (unlocks it too).
//   200 {ok} · 401 wrong_password · 423 locked · 409 username_taken · 400 too_short
// GET  /v1/devices       the hospital's computers
// POST /v1/devices/revoke {actor, actor_password, device_id}
//   200 {ok} · 404 unknown_device

import { checkPassword, hashPassword } from "./crypto";
import { audit, type Device, type Env, json, readJson, refuse, text } from "./http";
import { find, iterations, type Login, MIN_PASSWORD_LENGTH, wrong } from "./login";

const USERNAME = /^[a-z0-9._-]{1,40}$/;

// The administrator behind a request, by their own password.
async function actor(env: Env, device: Device, body: Record<string, unknown>, now: Date): Promise<Login | Response> {
  const username = text(body, "actor", 40);
  const password = typeof body.actor_password === "string" ? body.actor_password : "";
  if (!username || !password) return refuse("bad_request", 400);
  const found = await find(env, device.hospital, username);
  if (found?.locked_until && found.locked_until > now.toISOString()) {
    return refuse("locked", 423, { until: found.locked_until });
  }
  if (!(await checkPassword(password, found?.password_hash ?? null)) || !found) return wrong(env, device, found, now);
  if (!found.active) return refuse("inactive", 403);
  return found;
}

export async function setLogin(request: Request, env: Env, device: Device, now: Date): Promise<Response> {
  const body = await readJson(request);
  if (!body) return refuse("bad_request", 400);
  const userId = text(body, "user_id", 36);
  const username = text(body, "username", 40).toLowerCase();
  const fullName = text(body, "full_name", 120);
  const temporary = typeof body.temporary_password === "string" ? body.temporary_password : "";
  if (!userId || !USERNAME.test(username) || !fullName || !temporary) return refuse("bad_request", 400);
  if (temporary.length < MIN_PASSWORD_LENGTH) return refuse("too_short", 400, { min: MIN_PASSWORD_LENGTH });
  const by = await actor(env, device, body, now);
  if (by instanceof Response) return by;

  const taken = await env.CONTROL.prepare(
    "SELECT user_id FROM user_login WHERE hospital = ? AND username = ? AND user_id != ?",
  )
    .bind(device.hospital, username, userId)
    .first();
  if (taken) return refuse("username_taken", 409);
  const at = now.toISOString();
  const hash = await hashPassword(temporary, iterations(env));
  await env.CONTROL.batch([
    env.CONTROL.prepare(
      `INSERT INTO user_login (hospital, user_id, username, full_name, password_hash, must_change, updated_at)
       VALUES (?, ?, ?, ?, ?, 1, ?)
       ON CONFLICT (hospital, user_id) DO UPDATE SET
         username = excluded.username, full_name = excluded.full_name,
         password_hash = excluded.password_hash, must_change = 1, active = 1, failures = 0,
         locked_until = NULL, change_ticket_hash = NULL, change_ticket_until = NULL,
         updated_at = excluded.updated_at`,
    ).bind(device.hospital, userId, username, fullName, hash, at),
    audit(env, at, device.hospital, "login.temporary_set", { user: userId, by: by.user_id }, device.id),
  ]);
  return json({ ok: true });
}

export async function listDevices(_request: Request, env: Env, device: Device): Promise<Response> {
  const { results } = await env.CONTROL.prepare(
    `SELECT d.id, d.site, s.name AS site_name, d.code, d.label, d.enrolled_at, d.revoked_at, d.last_seen_at
       FROM device d JOIN site s ON s.hospital = d.hospital AND s.code = d.site
      WHERE d.hospital = ? ORDER BY d.revoked_at IS NOT NULL, CAST(d.code AS INTEGER)`,
  )
    .bind(device.hospital)
    .all();
  return json({ devices: results, this_device: device.id });
}

export async function revokeDevice(request: Request, env: Env, device: Device, now: Date): Promise<Response> {
  const body = await readJson(request);
  if (!body) return refuse("bad_request", 400);
  const target = text(body, "device_id", 36);
  if (!target) return refuse("bad_request", 400);
  const by = await actor(env, device, body, now);
  if (by instanceof Response) return by;
  const at = now.toISOString();
  const result = await env.CONTROL.prepare(
    "UPDATE device SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ? AND hospital = ?",
  )
    .bind(at, target, device.hospital)
    .run();
  if (!result.meta.changes) return refuse("unknown_device", 404);
  await audit(env, at, device.hospital, "device.revoked", { device: target, by: by.user_id }, device.id).run();
  return json({ ok: true });
}
