// POST /v1/enrol: connect a computer to its hospital (docs/SYNC.md, "Sign-in", step 1).
//
// Body: {hospital, password, site?, label, device_code?, has_data}
//   hospital, password  the hospital code and hospital password, typed by an administrator
//   site                the branch; may be left out when the hospital has only one
//   label               what to call this computer, e.g. "Reception PC"
//   has_data            this install already has records (an offline install joining)
//   device_code         its current device code, kept if it has records
//
// Answers:
//   200 {token, device_id, device_code, first_at_site, site: {code, name}, hospital: {code, name}}
//   200 {choose_site: [{code, name}, ...]}   the password was right; ask which branch
//   401 wrong_password (also for an unknown hospital) · 423 locked {until}
//   400 bad_request · unknown_site · 409 has_data_refused · 503 hospital_not_ready

import { checkPassword, newToken, sha256 } from "./crypto";
import { audit, type Env, json, readJson, refuse, text } from "./http";

export const MAX_FAILURES = 5;
export const LOCKOUT_MINUTES = 15;
const MAX_DEVICE_CODE = 999; // document numbers hold at most three characters for it

interface Hospital {
  code: string;
  name: string;
  binding: string;
  password_hash: string;
  failures: number;
  locked_until: string | null;
}

async function nextDeviceCode(env: Env, hospital: string): Promise<string | null> {
  const row = await env.CONTROL.prepare(
    `SELECT MAX(CAST(code AS INTEGER)) AS top FROM device WHERE hospital = ? AND code GLOB '[0-9]*'`,
  )
    .bind(hospital)
    .first<{ top: number | null }>();
  const next = (row?.top ?? 0) + 1;
  return next > MAX_DEVICE_CODE ? null : String(next);
}

export async function enrol(request: Request, env: Env, now: Date): Promise<Response> {
  const body = await readJson(request);
  if (!body) return refuse("bad_request", 400);
  const code = text(body, "hospital", 16).toUpperCase();
  const password = typeof body.password === "string" ? body.password : "";
  const label = text(body, "label", 60);
  const hasData = body.has_data === true;
  if (!code || !password || !label) return refuse("bad_request", 400);
  const at = now.toISOString();

  const hospital = await env.CONTROL.prepare(
    "SELECT code, name, binding, password_hash, failures, locked_until FROM hospital WHERE code = ? AND active = 1",
  )
    .bind(code)
    .first<Hospital>();
  if (hospital?.locked_until && hospital.locked_until > at) {
    return refuse("locked", 423, { until: hospital.locked_until });
  }
  if (!(await checkPassword(password, hospital?.password_hash ?? null)) || !hospital) {
    if (hospital) {
      const failures = hospital.failures + 1;
      const locked = failures >= MAX_FAILURES;
      const until = new Date(now.getTime() + LOCKOUT_MINUTES * 60_000).toISOString();
      await env.CONTROL.batch([
        env.CONTROL.prepare("UPDATE hospital SET failures = ?, locked_until = ? WHERE code = ?").bind(
          locked ? 0 : failures,
          locked ? until : null,
          hospital.code,
        ),
        audit(env, at, hospital.code, locked ? "enrol.locked" : "enrol.wrong_password"),
      ]);
      if (locked) return refuse("locked", 423, { until });
    }
    return refuse("wrong_password", 401);
  }
  if (hospital.failures) {
    await env.CONTROL.prepare("UPDATE hospital SET failures = 0 WHERE code = ?").bind(code).run();
  }
  if (!env[hospital.binding]) return refuse("hospital_not_ready", 503);

  const { results: sites } = await env.CONTROL.prepare(
    "SELECT code, name FROM site WHERE hospital = ? ORDER BY name",
  )
    .bind(code)
    .all<{ code: string; name: string }>();
  const wanted = text(body, "site", 16).toUpperCase();
  const site = wanted ? sites.find((s) => s.code === wanted) : sites.length === 1 ? sites[0] : undefined;
  if (wanted && !site) return refuse("unknown_site", 400);
  if (!site) return json({ choose_site: sites });

  // Only one install with records of its own may join a hospital, and only as the first
  // computer of its branch: a second one's masters and UHIDs would clash (docs/SYNC.md).
  let kept = "";
  if (hasData) {
    const others = await env.CONTROL.prepare(
      `SELECT SUM(brought_data) AS brought, SUM(site = ?) AS here FROM device WHERE hospital = ?`,
    )
      .bind(site.code, code)
      .first<{ brought: number | null; here: number | null }>();
    if ((others?.brought ?? 0) > 0 || (others?.here ?? 0) > 0) {
      await audit(env, at, code, "enrol.has_data_refused", { site: site.code }).run();
      return refuse("has_data_refused", 409);
    }
    // Keep its device code if free, so its document number series carries on unchanged.
    const asked = text(body, "device_code", 3).toUpperCase();
    if (/^[1-9][0-9]{0,2}$/.test(asked)) kept = asked;
  }

  const token = newToken();
  const tokenHash = await sha256(token);
  const id = crypto.randomUUID();
  // Two computers enrolling at once may pick the same next code: the UNIQUE constraint refuses
  // the second, which then tries the following number.
  for (let attempt = 0; attempt < 5; attempt++) {
    const deviceCode = attempt === 0 && kept ? kept : await nextDeviceCode(env, code);
    if (!deviceCode) return refuse("too_many_devices", 409);
    try {
      await env.CONTROL.batch([
        env.CONTROL.prepare(
          `INSERT INTO device (id, hospital, site, code, label, token_hash, brought_data, enrolled_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
        ).bind(id, code, site.code, deviceCode, label, tokenHash, hasData ? 1 : 0, at),
        audit(env, at, code, "device.enrolled", { site: site.code, code: deviceCode, has_data: hasData }, id),
      ]);
    } catch (error) {
      if (String(error).includes("UNIQUE")) continue;
      throw error;
    }
    // The first working computer of a branch issues plain OPD tokens (A-07); others add their
    // code (A2-07). Decided after the insert, so two computers enrolling at once can't both be first.
    const first = await env.CONTROL.prepare(
      `SELECT id FROM device WHERE hospital = ? AND site = ? AND revoked_at IS NULL
        ORDER BY enrolled_at, rowid LIMIT 1`,
    )
      .bind(code, site.code)
      .first<{ id: string }>();
    return json({
      token,
      device_id: id,
      device_code: deviceCode,
      first_at_site: first?.id === id,
      site,
      hospital: { code: hospital.code, name: hospital.name },
    });
  }
  return refuse("busy", 503);
}
