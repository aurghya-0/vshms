// Staff passwords and computers, done by a hospital administrator (docs/SYNC.md, part 4).
import { env } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { addHospital, addLogin, call, enrolBody, enrolled, PERSON_PHRASE } from "./helpers";

const TEMPORARY = "a temporary phrase";
let token: string;

beforeEach(async () => {
  await addHospital("ONE", "H_ONE");
  await addHospital("TWO", "H_TWO");
  token = await enrolled("ONE");
  await addLogin("admin.one");
});

function staffBody(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    actor: "admin.one",
    actor_password: PERSON_PHRASE,
    user_id: "u-ravi",
    username: "ravi",
    full_name: "Test Ravi",
    temporary_password: TEMPORARY,
    ...extra,
  };
}

describe("giving a person a temporary password", () => {
  it("makes a login that must be changed at first sign-in", async () => {
    const made = await call("/v1/users", staffBody(), token);
    const first = await call("/v1/login", { username: "ravi", password: TEMPORARY }, token);

    expect(made).toEqual({ status: 200, body: { ok: true } });
    expect(first.body).toMatchObject({ user_id: "u-ravi", must_change: true, first_admin: false });
  });

  it("resets a forgotten password and unlocks the login", async () => {
    await addLogin("ravi", { userId: "u-ravi" });
    for (let i = 0; i < 5; i++) await call("/v1/login", { username: "ravi", password: "guess" }, token);

    await call("/v1/users", staffBody(), token);
    const after = await call("/v1/login", { username: "ravi", password: TEMPORARY }, token);

    expect(after.status).toBe(200);
    expect(after.body.must_change).toBe(true);
  });

  it("needs the administrator's own password, and counts a wrong one", async () => {
    const wrong = await call("/v1/users", staffBody({ actor_password: "guess" }), token);

    expect(wrong).toEqual({ status: 401, body: { error: "wrong_password" } });
    const row = await env.CONTROL.prepare("SELECT failures FROM user_login WHERE username = 'admin.one'").first<{ failures: number }>();
    expect(row?.failures).toBe(1);
    const none = await env.CONTROL.prepare("SELECT COUNT(*) AS n FROM user_login WHERE username = 'ravi'").first<{ n: number }>();
    expect(none?.n).toBe(0);
  });

  it("refuses a username another person has", async () => {
    await addLogin("ravi", { userId: "u-other" });

    const answer = await call("/v1/users", staffBody(), token);

    expect(answer).toEqual({ status: 409, body: { error: "username_taken" } });
  });

  it("refuses a short temporary password", async () => {
    const answer = await call("/v1/users", staffBody({ temporary_password: "short" }), token);

    expect(answer.body.error).toBe("too_short");
  });

  it("never stores or audits the password in plain text", async () => {
    await call("/v1/users", staffBody(), token);

    const stored = await env.CONTROL.prepare("SELECT password_hash FROM user_login WHERE username = 'ravi'").first<{ password_hash: string }>();
    const { results } = await env.CONTROL.prepare("SELECT detail FROM audit").all<{ detail: string }>();
    expect(stored?.password_hash.startsWith("pbkdf2_sha256$")).toBe(true);
    expect(results.some((r: { detail: string }) => r.detail.includes("phrase"))).toBe(false);
  });
});

describe("the hospital's computers", () => {
  it("lists every computer of the hospital, and says which one is asking", async () => {
    await call("/v1/enrol", enrolBody({ label: "Ward PC" }));
    await call("/v1/enrol", enrolBody({ hospital: "TWO", label: "Other hospital PC" }));

    const answer = await call("/v1/devices", undefined, token);

    expect(answer.body.devices.map((d: { label: string; code: string }) => [d.label, d.code])).toEqual([
      ["Test reception PC", "1"],
      ["Ward PC", "2"],
    ]);
    expect(answer.body.devices[0].id).toBe(answer.body.this_device);
    expect(answer.body.devices[0].last_seen_at).not.toBeNull();
  });

  it("revokes a computer: its token stops working at once", async () => {
    const other = await enrolled("ONE");
    const list = await call("/v1/devices", undefined, token);
    const target = list.body.devices[1].id;

    const revoked = await call("/v1/devices/revoke", { actor: "admin.one", actor_password: PERSON_PHRASE, device_id: target }, token);
    const after = await call("/v1/devices", undefined, other);

    expect(revoked).toEqual({ status: 200, body: { ok: true } });
    expect(after).toEqual({ status: 401, body: { error: "device_revoked" } });
  });

  it("cannot revoke another hospital's computer", async () => {
    const theirs = await enrolled("TWO");
    const list = await call("/v1/devices", undefined, theirs);

    const answer = await call("/v1/devices/revoke", { actor: "admin.one", actor_password: PERSON_PHRASE, device_id: list.body.devices[0].id }, token);

    expect(answer).toEqual({ status: 404, body: { error: "unknown_device" } });
  });
});
