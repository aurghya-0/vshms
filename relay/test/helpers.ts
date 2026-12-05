// Small factories for the relay tests. Synthetic hospitals, people and passwords only.
import { env, SELF } from "cloudflare:test";
import { hashPassword } from "../src/crypto";

export const HOSPITAL_PASSWORD = "test hospital phrase";
const ITERATIONS = 1000; // fast in tests; the hash records its own count

export async function addHospital(
  code: string,
  binding: string,
  sites: [string, string][] = [["A", "Test Branch A"]],
  password = HOSPITAL_PASSWORD,
): Promise<void> {
  await env.CONTROL.prepare(
    "INSERT INTO hospital (code, name, binding, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
  )
    .bind(code, `Test Hospital ${code}`, binding, await hashPassword(password, ITERATIONS), "2026-12-05T00:00:00Z")
    .run();
  for (const [site, name] of sites) {
    await env.CONTROL.prepare("INSERT INTO site (hospital, code, name) VALUES (?, ?, ?)").bind(code, site, name).run();
  }
}

export async function call(
  path: string,
  body?: unknown,
  token?: string,
): Promise<{ status: number; body: Record<string, any> }> {
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (token) headers.authorization = `Bearer ${token}`;
  const response = await SELF.fetch(`https://relay.test${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: response.status, body: (await response.json()) as Record<string, any> };
}

export function enrolBody(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { hospital: "ONE", password: HOSPITAL_PASSWORD, label: "Test reception PC", has_data: false, ...extra };
}

export const PERSON_PHRASE = "test person phrase";

// A login as the provider script or the staff screen would make it.
export async function addLogin(
  username: string,
  options: { hospital?: string; userId?: string; mustChange?: boolean; firstAdmin?: boolean; active?: boolean } = {},
): Promise<string> {
  const userId = options.userId ?? crypto.randomUUID();
  await env.CONTROL.prepare(
    `INSERT INTO user_login (hospital, user_id, username, full_name, password_hash, must_change, first_admin, active, updated_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(
      options.hospital ?? "ONE",
      userId,
      username,
      `Test ${username}`,
      await hashPassword(PERSON_PHRASE, ITERATIONS),
      options.mustChange ? 1 : 0,
      options.firstAdmin ? 1 : 0,
      options.active === false ? 0 : 1,
      "2026-12-05T00:00:00Z",
    )
    .run();
  return userId;
}

// An enrolled computer's token.
export async function enrolled(hospital = "ONE", site?: string): Promise<string> {
  const answer = await call("/v1/enrol", enrolBody({ hospital, ...(site ? { site } : {}) }));
  if (answer.status !== 200) throw new Error(`enrol: ${answer.status} ${JSON.stringify(answer.body)}`);
  return answer.body.token as string;
}
