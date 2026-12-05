// Pushing outbox entries (docs/SYNC.md, part 5). Synthetic rows only.
import { env } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { addHospital, call, enrolled } from "./helpers";

let token: string;

beforeEach(async () => {
  await addHospital("ONE", "H_ONE");
  await addHospital("TWO", "H_TWO");
  token = await enrolled("ONE");
});

function change(seq: number, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    outbox_seq: seq,
    tbl: "patient",
    row_id: "row-1",
    hlc: `0000000000${seq}:0000:dev`,
    op: seq === 1 ? "insert" : "update",
    snapshot: JSON.stringify({ id: "row-1", name: `Test version ${seq}` }),
    ...extra,
  };
}

describe("pushing changes", () => {
  it("stores every change in order and keeps the newest version of each row", async () => {
    const answer = await call("/v1/push", { changes: [change(1), change(2)] }, token);

    expect(answer).toEqual({ status: 200, body: { stored: 2, ignored: 0 } });
    const { results } = await env.H_ONE.prepare("SELECT outbox_seq, op FROM change ORDER BY seq").all();
    expect(results).toEqual([{ outbox_seq: 1, op: "insert" }, { outbox_seq: 2, op: "update" }]);
    const latest = await env.H_ONE.prepare("SELECT snapshot, site FROM latest").first<{ snapshot: string; site: string }>();
    expect(JSON.parse(latest!.snapshot).name).toBe("Test version 2");
    expect(latest!.site).toBe("A");
  });

  it("ignores a retried push instead of storing it twice", async () => {
    await call("/v1/push", { changes: [change(1)] }, token);

    const again = await call("/v1/push", { changes: [change(1), change(2)] }, token);

    expect(again.body).toEqual({ stored: 1, ignored: 1 });
    const n = await env.H_ONE.prepare("SELECT COUNT(*) AS n FROM change").first<{ n: number }>();
    expect(n!.n).toBe(2);
  });

  it("keeps the higher clock in latest when an older change arrives later", async () => {
    const other = await enrolled("ONE");
    await call("/v1/push", { changes: [change(5, { hlc: "0000000000900:0000:b" })] }, other);

    await call("/v1/push", { changes: [change(1, { hlc: "0000000000100:0000:a" })] }, token);

    const latest = await env.H_ONE.prepare("SELECT hlc FROM latest").first<{ hlc: string }>();
    expect(latest!.hlc).toBe("0000000000900:0000:b");
    const n = await env.H_ONE.prepare("SELECT COUNT(*) AS n FROM change").first<{ n: number }>();
    expect(n!.n).toBe(2); // the change log keeps both
  });

  it("writes only to the pushing computer's own hospital", async () => {
    await call("/v1/push", { changes: [change(1)] }, token);

    const theirs = await env.H_TWO.prepare("SELECT COUNT(*) AS n FROM change").first<{ n: number }>();
    expect(theirs!.n).toBe(0);
  });

  it("refuses an empty, oversized or malformed batch and stores nothing", async () => {
    const empty = await call("/v1/push", { changes: [] }, token);
    const huge = await call("/v1/push", { changes: Array.from({ length: 501 }, (_, i) => change(i + 1)) }, token);
    const bad = await call("/v1/push", { changes: [change(1), change(2, { tbl: "Patient; DROP" })] }, token);

    expect([empty.body.error, huge.body.error, bad.body.error]).toEqual(["bad_batch", "bad_batch", "bad_change"]);
    const n = await env.H_ONE.prepare("SELECT COUNT(*) AS n FROM change").first<{ n: number }>();
    expect(n!.n).toBe(0);
  });

  it("refuses a revoked computer and a hospital whose database isn't deployed", async () => {
    const theirs = await enrolled("TWO");
    await env.CONTROL.prepare("UPDATE hospital SET binding = 'H_MISSING' WHERE code = 'TWO'").run();
    await env.CONTROL.prepare("UPDATE device SET revoked_at = '2026-12-05T00:00:00Z' WHERE hospital = 'ONE'").run();

    const revoked = await call("/v1/push", { changes: [change(1)] }, token);
    const notReady = await call("/v1/push", { changes: [change(1)] }, theirs);

    expect(revoked).toEqual({ status: 401, body: { error: "device_revoked" } });
    expect(notReady).toEqual({ status: 503, body: { error: "hospital_not_ready" } });
  });

  it("answers a ping only for a computer it still accepts", async () => {
    const ok = await call("/v1/ping", undefined, token);
    await env.CONTROL.prepare("UPDATE device SET revoked_at = '2026-12-05T00:00:00Z'").run();
    const revoked = await call("/v1/ping", undefined, token);

    expect(ok).toEqual({ status: 200, body: { ok: true } });
    expect(revoked.status).toBe(401);
  });
});

describe("pulling changes", () => {
  it("gives other computers' changes in order, leaves out its own, and moves past them", async () => {
    const other = await enrolled("ONE");
    await call("/v1/push", { changes: [change(1)] }, token);
    await call("/v1/push", { changes: [change(1, { row_id: "row-2" }), change(2, { row_id: "row-3" })] }, other);

    const mine = await call("/v1/pull?after=0", undefined, token);
    const theirs = await call("/v1/pull?after=0", undefined, other);
    const later = await call(`/v1/pull?after=${mine.body.last}`, undefined, token);

    expect(mine.body.changes.map((c: { row_id: string }) => c.row_id)).toEqual(["row-2", "row-3"]);
    const head = await env.H_ONE.prepare("SELECT MAX(seq) AS s FROM change").first<{ s: number }>();
    expect(mine.body).toMatchObject({ last: head!.s, more: false });
    expect(theirs.body.changes.map((c: { row_id: string }) => c.row_id)).toEqual(["row-1"]);
    expect(later.body).toEqual({ changes: [], last: head!.s, more: false });
  });

  it("never gives another hospital's changes", async () => {
    const theirs = await enrolled("TWO");
    await call("/v1/push", { changes: [change(1)] }, token);

    const answer = await call("/v1/pull?after=0", undefined, theirs);

    expect(answer.body.changes).toEqual([]);
  });

  it("refuses a bad starting point", async () => {
    const answer = await call("/v1/pull?after=-1", undefined, token);

    expect(answer).toEqual({ status: 400, body: { error: "bad_after" } });
  });
});
