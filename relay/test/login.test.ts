// First sign-in with a password, and changing it (docs/SYNC.md, part 4).
import { env } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { MAX_FAILURES } from "../src/login";
import { addHospital, addLogin, call, enrolled, PERSON_PHRASE } from "./helpers";

const NEW_PHRASE = "a new test phrase";
let token: string;

beforeEach(async () => {
  await addHospital("ONE", "H_ONE");
  await addHospital("TWO", "H_TWO");
  token = await enrolled("ONE");
});

describe("signing in for the first time on a computer", () => {
  it("answers who the person is", async () => {
    const id = await addLogin("asha", { firstAdmin: true });

    const answer = await call("/v1/login", { username: "Asha", password: PERSON_PHRASE }, token);

    expect(answer).toEqual({
      status: 200,
      body: { user_id: id, username: "asha", full_name: "Test asha", must_change: false, first_admin: true },
    });
  });

  it("needs an enrolled computer", async () => {
    await addLogin("asha");

    const none = await call("/v1/login", { username: "asha", password: PERSON_PHRASE });
    const unknown = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, "not-a-token");

    expect(none.status).toBe(401);
    expect(unknown).toEqual({ status: 401, body: { error: "device_revoked" } });
  });

  it("only knows the people of the computer's own hospital", async () => {
    await addLogin("ravi", { hospital: "TWO" });

    const answer = await call("/v1/login", { username: "ravi", password: PERSON_PHRASE }, token);

    expect(answer).toEqual({ status: 401, body: { error: "wrong_password" } });
  });

  it("locks the login after five wrong passwords in a row", async () => {
    await addLogin("asha");
    for (let i = 1; i < MAX_FAILURES; i++) {
      expect((await call("/v1/login", { username: "asha", password: "guess" }, token)).status).toBe(401);
    }

    const fifth = await call("/v1/login", { username: "asha", password: "guess" }, token);
    const right = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);

    expect(fifth.status).toBe(423);
    expect(right.status).toBe(423);
  });

  it("refuses a person switched off by the hospital", async () => {
    await addLogin("asha", { active: false });

    const answer = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);

    expect(answer).toEqual({ status: 403, body: { error: "inactive" } });
  });

  it("refuses a person switched off on a computer, once that change has reached the relay", async () => {
    const id = await addLogin("asha");
    await env.H_ONE.prepare("INSERT INTO latest (tbl, row_id, hlc, snapshot, site, seq) VALUES ('core_user', ?, 'h', ?, 'A', 1)")
      .bind(id, JSON.stringify({ id, active: false, deleted: false }))
      .run();

    const answer = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);

    expect(answer.status).toBe(403);
  });

  it("audits sign-ins by person id, never the password", async () => {
    const id = await addLogin("asha");

    await call("/v1/login", { username: "asha", password: "guess" }, token);
    await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);

    const { results } = await env.CONTROL.prepare("SELECT action, detail FROM audit WHERE action LIKE 'login.%' ORDER BY seq").all<{ action: string; detail: string }>();
    expect(results.map((r: { action: string }) => r.action)).toEqual(["login.failed", "login.success"]);
    expect(results.every((r: { detail: string }) => r.detail.includes(id) && !r.detail.includes("phrase"))).toBe(true);
  });
});

describe("a temporary password", () => {
  it("must be changed: the sign-in gives a one-time ticket for that", async () => {
    await addLogin("asha", { mustChange: true });
    const first = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);

    const changed = await call("/v1/password", { username: "asha", change_ticket: first.body.change_ticket, new_password: NEW_PHRASE }, token);
    const again = await call("/v1/password", { username: "asha", change_ticket: first.body.change_ticket, new_password: "yet another phrase" }, token);
    const old = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);
    const fresh = await call("/v1/login", { username: "asha", password: NEW_PHRASE }, token);

    expect(first.body.must_change).toBe(true);
    expect(changed).toEqual({ status: 200, body: { ok: true } });
    expect(again).toEqual({ status: 401, body: { error: "ticket_expired" } });
    expect(old.status).toBe(401);
    expect(fresh.body).toMatchObject({ must_change: false });
    expect(fresh.body.change_ticket).toBeUndefined();
  });

  it("can't be kept by choosing it again, or by a short password", async () => {
    await addLogin("asha", { mustChange: true });
    const first = await call("/v1/login", { username: "asha", password: PERSON_PHRASE }, token);

    const same = await call("/v1/password", { username: "asha", change_ticket: first.body.change_ticket, new_password: PERSON_PHRASE }, token);
    const short = await call("/v1/password", { username: "asha", change_ticket: first.body.change_ticket, new_password: "short" }, token);

    expect(same).toEqual({ status: 400, body: { error: "same_password" } });
    expect(short.body.error).toBe("too_short");
  });
});

describe("changing one's own password", () => {
  it("needs the current password", async () => {
    await addLogin("asha");

    const wrong = await call("/v1/password", { username: "asha", password: "guess", new_password: NEW_PHRASE }, token);
    const right = await call("/v1/password", { username: "asha", password: PERSON_PHRASE, new_password: NEW_PHRASE }, token);

    expect(wrong.status).toBe(401);
    expect(right.status).toBe(200);
    expect((await call("/v1/login", { username: "asha", password: NEW_PHRASE }, token)).status).toBe(200);
  });
});
