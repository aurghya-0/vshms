// First sign-in on a computer, and changing one's own password (docs/SYNC.md, "Sign-in").
// Both need an enrolled computer's token, so nobody can guess passwords from the internet.
//
// POST /v1/login     {username, password}
//   200 {user_id, username, full_name, must_change, first_admin, change_ticket?}
//   401 wrong_password (also for an unknown name) · 423 locked {until} · 403 inactive
// POST /v1/password  {username, new_password, password | change_ticket}
//   200 {ok: true} · 401 wrong_password · 423 locked · 400 too_short · same_password

import { checkPassword, hashPassword, newToken, sha256 } from "./crypto";
import { audit, type Device, type Env, hospitalDb, json, readJson, refuse, text } from "./http";

export const MAX_FAILURES = 5;
export const LOCKOUT_MINUTES = 15;
export const MIN_PASSWORD_LENGTH = 8; // as vshms.core.auth.MIN_PASSWORD_LENGTH
const TICKET_MINUTES = 10;

export interface Login {
  user_id: string;
  username: string;
  full_name: string;
  password_hash: string;
  must_change: number;
  first_admin: number;
  active: number;
  failures: number;
  locked_until: string | null;
  change_ticket_hash: string | null;
  change_ticket_until: string | null;
}

export function iterations(env: Env): number | undefined {
  const value = Number(env.PBKDF2_ITERATIONS);
  return Number.isInteger(value) && value > 0 ? value : undefined;
}

export async function find(env: Env, hospital: string, username: string): Promise<Login | null> {
  return env.CONTROL.prepare(
    `SELECT user_id, username, full_name, password_hash, must_change, first_admin, active, failures,
            locked_until, change_ticket_hash, change_ticket_until
       FROM user_login WHERE hospital = ? AND username = ?`,
  )
    .bind(hospital, username.toLowerCase())
    .first<Login>();
}

// A wrong password: count it, and lock the login after MAX_FAILURES in a row.
export async function wrong(env: Env, device: Device, login: Login | null, at: Date): Promise<Response> {
  if (!login) return refuse("wrong_password", 401);
  const failures = login.failures + 1;
  const locked = failures >= MAX_FAILURES;
  const until = new Date(at.getTime() + LOCKOUT_MINUTES * 60_000).toISOString();
  await env.CONTROL.batch([
    env.CONTROL.prepare(
      "UPDATE user_login SET failures = ?, locked_until = ? WHERE hospital = ? AND user_id = ?",
    ).bind(locked ? 0 : failures, locked ? until : null, device.hospital, login.user_id),
    audit(env, at.toISOString(), device.hospital, locked ? "login.locked" : "login.failed",
      { user: login.user_id }, device.id),
  ]);
  return locked ? refuse("locked", 423, { until }) : refuse("wrong_password", 401);
}

// Switched off on a computer (core_user.active), as last pushed to the relay.
async function switchedOff(env: Env, device: Device, userId: string): Promise<boolean> {
  const db = hospitalDb(env, device);
  if (db instanceof Response) return false;
  const row = await db
    .prepare("SELECT snapshot FROM latest WHERE tbl = 'core_user' AND row_id = ?")
    .bind(userId)
    .first<{ snapshot: string }>();
  if (!row) return false;
  const user = JSON.parse(row.snapshot) as { active?: boolean | number; deleted?: boolean | number };
  return user.active === false || user.active === 0 || user.deleted === true || user.deleted === 1;
}

export async function login(request: Request, env: Env, device: Device, now: Date): Promise<Response> {
  const body = await readJson(request);
  const username = body ? text(body, "username", 40) : "";
  const password = body && typeof body.password === "string" ? body.password : "";
  if (!username || !password) return refuse("bad_request", 400);
  const at = now.toISOString();
  const found = await find(env, device.hospital, username);
  if (found?.locked_until && found.locked_until > at) return refuse("locked", 423, { until: found.locked_until });
  if (!(await checkPassword(password, found?.password_hash ?? null)) || !found) {
    return wrong(env, device, found, now);
  }
  if (!found.active || (await switchedOff(env, device, found.user_id))) {
    await audit(env, at, device.hospital, "login.inactive", { user: found.user_id }, device.id).run();
    return refuse("inactive", 403);
  }
  let ticket: string | undefined;
  const updates = ["failures = 0", "locked_until = NULL"];
  const values: (string | null)[] = [];
  if (found.must_change) {
    ticket = newToken();
    updates.push("change_ticket_hash = ?", "change_ticket_until = ?");
    values.push(await sha256(ticket), new Date(now.getTime() + TICKET_MINUTES * 60_000).toISOString());
  }
  await env.CONTROL.batch([
    env.CONTROL.prepare(
      `UPDATE user_login SET ${updates.join(", ")} WHERE hospital = ? AND user_id = ?`,
    ).bind(...values, device.hospital, found.user_id),
    audit(env, at, device.hospital, "login.success", { user: found.user_id }, device.id),
  ]);
  return json({
    user_id: found.user_id,
    username: found.username,
    full_name: found.full_name,
    must_change: Boolean(found.must_change),
    first_admin: Boolean(found.first_admin),
    ...(ticket ? { change_ticket: ticket } : {}),
  });
}

export async function changePassword(
  request: Request,
  env: Env,
  device: Device,
  now: Date,
): Promise<Response> {
  const body = await readJson(request);
  if (!body) return refuse("bad_request", 400);
  const username = text(body, "username", 40);
  const fresh = typeof body.new_password === "string" ? body.new_password : "";
  const current = typeof body.password === "string" ? body.password : "";
  const ticket = typeof body.change_ticket === "string" ? body.change_ticket : "";
  if (!username || !fresh || (!current && !ticket)) return refuse("bad_request", 400);
  if (fresh.length < MIN_PASSWORD_LENGTH) return refuse("too_short", 400, { min: MIN_PASSWORD_LENGTH });
  const at = now.toISOString();
  const found = await find(env, device.hospital, username);
  if (found?.locked_until && found.locked_until > at) return refuse("locked", 423, { until: found.locked_until });

  let allowed = false;
  if (ticket) {
    allowed =
      !!found?.change_ticket_hash &&
      !!found.change_ticket_until &&
      found.change_ticket_until > at &&
      found.change_ticket_hash === (await sha256(ticket));
    if (!allowed) return refuse("ticket_expired", 401);
  } else {
    allowed = (await checkPassword(current, found?.password_hash ?? null)) && !!found;
    if (!allowed) return wrong(env, device, found, now);
  }
  if (!found || !found.active) return refuse("inactive", 403);
  if (await checkPassword(fresh, found.password_hash)) return refuse("same_password", 400);

  await env.CONTROL.batch([
    env.CONTROL.prepare(
      `UPDATE user_login SET password_hash = ?, must_change = 0, failures = 0, locked_until = NULL,
              change_ticket_hash = NULL, change_ticket_until = NULL, updated_at = ?
        WHERE hospital = ? AND user_id = ?`,
    ).bind(await hashPassword(fresh, iterations(env)), at, device.hospital, found.user_id),
    audit(env, at, device.hospital, "password.changed", { user: found.user_id }, device.id),
  ]);
  return json({ ok: true });
}
