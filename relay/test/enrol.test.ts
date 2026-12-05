// Enrolling a computer with the hospital code and hospital password (docs/SYNC.md, part 3).
import { env } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { sha256 } from "../src/crypto";
import { MAX_FAILURES } from "../src/enrol";
import { addHospital, call, enrolBody } from "./helpers";

beforeEach(async () => {
  await addHospital("ONE", "H_ONE");
});

describe("enrolling a computer", () => {
  it("gives a token, a branch and a device code, and stores only the token's hash", async () => {
    const answer = await call("/v1/enrol", enrolBody());

    expect(answer.status).toBe(200);
    expect(answer.body).toMatchObject({
      device_code: "1",
      site: { code: "A", name: "Test Branch A" },
      hospital: { code: "ONE", name: "Test Hospital ONE" },
    });
    const stored = await env.CONTROL.prepare("SELECT token_hash FROM device").all<{ token_hash: string }>();
    expect(stored.results).toEqual([{ token_hash: await sha256(answer.body.token) }]);
    const audit = await env.CONTROL.prepare("SELECT action, detail FROM audit").all<{ action: string; detail: string }>();
    expect(audit.results.map((r: { action: string }) => r.action)).toEqual(["device.enrolled"]);
    expect(audit.results[0].detail).not.toContain(answer.body.token);
  });

  it("numbers devices across the whole hospital, since document numbers hold no branch", async () => {
    await env.CONTROL.prepare("INSERT INTO site (hospital, code, name) VALUES ('ONE', 'B', 'Test Branch B')").run();

    const first = await call("/v1/enrol", enrolBody({ site: "A" }));
    const second = await call("/v1/enrol", enrolBody({ site: "B" }));
    const third = await call("/v1/enrol", enrolBody({ site: "a" }));

    expect([first.body.device_code, second.body.device_code, third.body.device_code]).toEqual(["1", "2", "3"]);
    expect(second.body.site.code).toBe("B");
    expect(third.body.site.code).toBe("A");
  });

  it("says which computer is the first working one of its branch (plain OPD tokens)", async () => {
    await env.CONTROL.prepare("INSERT INTO site (hospital, code, name) VALUES ('ONE', 'B', 'Test Branch B')").run();

    const a1 = await call("/v1/enrol", enrolBody({ site: "A" }));
    const b1 = await call("/v1/enrol", enrolBody({ site: "B" }));
    const a2 = await call("/v1/enrol", enrolBody({ site: "A" }));
    await env.CONTROL.prepare("UPDATE device SET revoked_at = '2026-12-05T00:00:00Z' WHERE id = ?").bind(a1.body.device_id).run();
    const a3 = await call("/v1/enrol", enrolBody({ site: "A" }));

    expect([a1, b1, a2, a3].map((r) => r.body.first_at_site)).toEqual([true, true, false, false]);
  });

  it("asks which branch when the hospital has several and none was given", async () => {
    await env.CONTROL.prepare("INSERT INTO site (hospital, code, name) VALUES ('ONE', 'B', 'Test Branch B')").run();

    const answer = await call("/v1/enrol", enrolBody());

    expect(answer.status).toBe(200);
    expect(answer.body).toEqual({
      choose_site: [
        { code: "A", name: "Test Branch A" },
        { code: "B", name: "Test Branch B" },
      ],
    });
    const devices = await env.CONTROL.prepare("SELECT COUNT(*) AS n FROM device").first<{ n: number }>();
    expect(devices?.n).toBe(0);
  });

  it("refuses an unknown branch", async () => {
    const answer = await call("/v1/enrol", enrolBody({ site: "Z" }));

    expect(answer).toEqual({ status: 400, body: { error: "unknown_site" } });
  });

  it("answers a wrong password and an unknown hospital the same way", async () => {
    const wrong = await call("/v1/enrol", enrolBody({ password: "not the phrase" }));
    const unknown = await call("/v1/enrol", enrolBody({ hospital: "NOPE" }));

    expect(wrong).toEqual({ status: 401, body: { error: "wrong_password" } });
    expect(unknown).toEqual({ status: 401, body: { error: "wrong_password" } });
  });

  it("locks enrolment after five wrong passwords in a row, even for the right one", async () => {
    for (let i = 1; i < MAX_FAILURES; i++) {
      expect((await call("/v1/enrol", enrolBody({ password: "guess" }))).status).toBe(401);
    }

    const fifth = await call("/v1/enrol", enrolBody({ password: "guess" }));
    const right = await call("/v1/enrol", enrolBody());

    expect(fifth.status).toBe(423);
    expect(right.status).toBe(423);
    expect(right.body.until).toBe(fifth.body.until);
  });

  it("forgets earlier wrong passwords after a right one", async () => {
    for (let i = 1; i < MAX_FAILURES; i++) await call("/v1/enrol", enrolBody({ password: "guess" }));

    await call("/v1/enrol", enrolBody());
    const after = await call("/v1/enrol", enrolBody({ password: "guess" }));

    expect(after.status).toBe(401);
  });

  it("refuses a hospital that is turned off", async () => {
    await env.CONTROL.prepare("UPDATE hospital SET active = 0 WHERE code = 'ONE'").run();

    const answer = await call("/v1/enrol", enrolBody());

    expect(answer.status).toBe(401);
  });

  it("says not ready when the hospital's database isn't deployed yet", async () => {
    await addHospital("NEW", "H_NEW");

    const answer = await call("/v1/enrol", enrolBody({ hospital: "NEW" }));

    expect(answer).toEqual({ status: 503, body: { error: "hospital_not_ready" } });
  });

  it("refuses a request without the hospital, password or label", async () => {
    for (const missing of ["hospital", "password", "label"]) {
      const answer = await call("/v1/enrol", enrolBody({ [missing]: "" }));
      expect(answer).toEqual({ status: 400, body: { error: "bad_request" } });
    }
  });
});

describe("joining with records already on the computer", () => {
  it("lets the first computer of the hospital join and keep its device code", async () => {
    const answer = await call("/v1/enrol", enrolBody({ has_data: true, device_code: "4" }));

    expect(answer.status).toBe(200);
    expect(answer.body.device_code).toBe("4");
  });

  it("refuses a second computer with records", async () => {
    await env.CONTROL.prepare("INSERT INTO site (hospital, code, name) VALUES ('ONE', 'B', 'Test Branch B')").run();
    await call("/v1/enrol", enrolBody({ site: "A", has_data: true }));

    const answer = await call("/v1/enrol", enrolBody({ site: "B", has_data: true }));

    expect(answer).toEqual({ status: 409, body: { error: "has_data_refused" } });
  });

  it("refuses a computer with records joining a branch that already has computers", async () => {
    await call("/v1/enrol", enrolBody());

    const answer = await call("/v1/enrol", enrolBody({ has_data: true }));

    expect(answer.status).toBe(409);
  });

  it("gives a new code when the one it had is taken in another branch", async () => {
    await env.CONTROL.prepare("INSERT INTO site (hospital, code, name) VALUES ('ONE', 'B', 'Test Branch B')").run();
    await call("/v1/enrol", enrolBody({ site: "B" }));

    const answer = await call("/v1/enrol", enrolBody({ site: "A", has_data: true, device_code: "1" }));

    expect(answer.status).toBe(200);
    expect(answer.body.device_code).toBe("2");
  });
});
