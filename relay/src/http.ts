// What every handler shares: the bindings, JSON answers, the audit log and device look-up.

import { sha256 } from "./crypto";

export interface Env {
  CONTROL: D1Database;
  PBKDF2_ITERATIONS?: string; // tests lower it; production uses the default
  [binding: string]: unknown;
}

export interface Device {
  id: string;
  hospital: string;
  site: string;
  code: string;
  binding: string;
}

// Answers carry a short machine-readable `error` code; the desktop app words it for people.
export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

export function refuse(error: string, status: number, extra: Record<string, unknown> = {}): Response {
  return json({ error, ...extra }, status);
}

export async function readJson(request: Request): Promise<Record<string, unknown> | null> {
  try {
    const body = await request.json();
    return body !== null && typeof body === "object" && !Array.isArray(body)
      ? (body as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

export function text(body: Record<string, unknown>, key: string, max = 200): string {
  const value = body[key];
  return typeof value === "string" ? value.trim().slice(0, max) : "";
}

export function audit(
  env: Env,
  at: string,
  hospital: string,
  action: string,
  detail: Record<string, string | number | boolean> = {},
  device = "",
): D1PreparedStatement {
  return env.CONTROL.prepare(
    "INSERT INTO audit (at, hospital, device, action, detail) VALUES (?, ?, ?, ?, ?)",
  ).bind(at, hospital, device, action, JSON.stringify(detail));
}

const SEEN_EVERY_MS = 5 * 60_000; // "last seen" is written at most this often

// The device behind a request's bearer token, or a refusal. A revoked device, or one whose
// hospital is turned off, is refused the same way as an unknown token.
export async function deviceFor(request: Request, env: Env): Promise<Device | Response> {
  const header = request.headers.get("authorization") ?? "";
  const token = header.startsWith("Bearer ") ? header.slice(7).trim() : "";
  if (!token) return refuse("no_token", 401);
  const found = await env.CONTROL.prepare(
    `SELECT d.id, d.hospital, d.site, d.code, h.binding, d.last_seen_at FROM device d
       JOIN hospital h ON h.code = d.hospital
      WHERE d.token_hash = ? AND d.revoked_at IS NULL AND h.active = 1`,
  )
    .bind(await sha256(token))
    .first<Device & { last_seen_at: string | null }>();
  if (!found) return refuse("device_revoked", 401);
  const now = new Date();
  if (!found.last_seen_at || now.getTime() - Date.parse(found.last_seen_at) > SEEN_EVERY_MS) {
    await env.CONTROL.prepare("UPDATE device SET last_seen_at = ? WHERE id = ?").bind(now.toISOString(), found.id).run();
  }
  const { last_seen_at: _seen, ...device } = found;
  return device;
}

// The hospital's own D1, looked up by the binding name the control database holds. A hospital
// whose binding isn't deployed yet gets "not ready", not an error.
export function hospitalDb(env: Env, device: Device): D1Database | Response {
  const db = env[device.binding];
  return db ? (db as D1Database) : refuse("hospital_not_ready", 503);
}
