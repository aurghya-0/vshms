// Migrates the test databases once per file, and empties them before every test: this version
// of the Workers test plugin keeps storage between tests, and tests must not depend on order.
import { applyD1Migrations, env } from "cloudflare:test";
import { beforeEach } from "vitest";

await applyD1Migrations(env.CONTROL, env.CONTROL_MIGRATIONS);
await applyD1Migrations(env.H_ONE, env.HOSPITAL_MIGRATIONS);
await applyD1Migrations(env.H_TWO, env.HOSPITAL_MIGRATIONS);

beforeEach(async () => {
  await env.CONTROL.batch(
    ["audit", "user_login", "device", "site", "hospital"].map((t) => env.CONTROL.prepare(`DELETE FROM ${t}`)),
  );
  for (const db of [env.H_ONE, env.H_TWO]) {
    await db.batch(["change", "latest"].map((t) => db.prepare(`DELETE FROM ${t}`)));
  }
});
