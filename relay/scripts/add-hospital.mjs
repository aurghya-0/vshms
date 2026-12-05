// Adds a hospital to the relay (docs/SYNC.md, "Adding a hospital"). Run by the provider from a
// computer with Cloudflare access (`npx wrangler login` first):
//
//   npm run add-hospital -- --code KMH --name "Test Hospital" --site A="Main branch" [--site B="Town branch"] //       --admin admin.kmh --admin-name "Full name of the first administrator"
//   npm run add-hospital -- --local ...     (wrangler's local D1 only: no deploy, no git)
//
// It creates the hospital's D1 (Asia-Pacific location hint) and applies the hospital schema,
// adds the binding to wrangler.toml, commits that and redeploys the Worker, then records the
// hospital, its branches, the hospital password's hash and the first administrator in the
// control database. The administrator gets a temporary password, changed at first sign-in.
// Passwords are asked for here and never stored in plain text or written to a file.

import { execFileSync } from "node:child_process";
import { pbkdf2Sync, randomBytes, randomUUID } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const CONFIG = `${ROOT}wrangler.toml`;
const ITERATIONS = 100_000; // as src/crypto.ts
const MIN_PASSWORD = 12; // the hospital password
const MIN_ADMIN_PASSWORD = 8; // as src/login.ts

function fail(message) {
  console.error(`Not added: ${message}`);
  process.exit(1);
}

function parse(argv) {
  const out = { sites: [], local: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--local") out.local = true;
    else if (arg === "--code") out.code = (argv[++i] ?? "").toUpperCase();
    else if (arg === "--name") out.name = argv[++i] ?? "";
    else if (arg === "--admin") out.admin = (argv[++i] ?? "").toLowerCase();
    else if (arg === "--admin-name") out.adminName = (argv[++i] ?? "").trim();
    else if (arg === "--site") {
      const [code, ...name] = (argv[++i] ?? "").split("=");
      out.sites.push([code.toUpperCase(), name.join("=").trim()]);
    } else fail(`unknown option ${arg}`);
  }
  if (!/^[A-Z0-9]{2,16}$/.test(out.code ?? "")) fail("--code must be 2 to 16 letters or digits");
  if (!out.name?.trim()) fail("--name is required");
  if (!out.sites.length) fail("give at least one --site CODE=Name");
  // Usernames as on the staff screen: lower case letters, digits, dot, dash or underscore.
  if (!/^[a-z0-9._-]{3,40}$/.test(out.admin ?? "")) fail("--admin must be a username of 3 to 40 letters, digits, . - or _");
  if (!out.adminName) fail("--admin-name is required");
  for (const [code, name] of out.sites) {
    // The branch code goes into every UHID made there, with the device code.
    if (!/^[A-Z0-9]{1,4}$/.test(code)) fail(`branch code ${code} must be 1 to 4 letters or digits`);
    if (!name) fail(`branch ${code} needs a name`);
  }
  return out;
}

function run(command, args, options = {}) {
  return execFileSync(command, args, { cwd: ROOT, encoding: "utf8", shell: process.platform === "win32", ...options });
}

function wrangler(args, options) {
  return run("npx", ["wrangler", ...args], options);
}

function sql(value) {
  return `'${String(value).replace(/'/g, "''")}'`;
}

function b64url(buffer) {
  return buffer.toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// A UUIDv7, like the ids of synced rows (vshms.core.sync_base): this is the administrator's
// core_user id on every computer.
export function uuid7(now = Date.now()) {
  const bytes = randomBytes(16);
  bytes.writeUIntBE(now, 0, 6);
  bytes[6] = (bytes[6] & 0x0f) | 0x70;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = bytes.toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function hashPassword(secret, iterations = ITERATIONS) {
  const salt = randomBytes(16);
  const hash = pbkdf2Sync(secret, salt, iterations, 32, "sha256");
  return `pbkdf2_sha256$${iterations}$${b64url(salt)}$${b64url(hash)}`;
}

function ask(question) {
  // Reads a line without echoing it, so the password doesn't stay on the screen.
  return new Promise((resolve) => {
    const rl = createInterface({ input: process.stdin, output: process.stdout, terminal: true });
    rl._writeToOutput = (text) => {
      if (text.includes(question)) process.stdout.write(text);
    };
    rl.question(question, (answer) => {
      rl.close();
      process.stdout.write("\n");
      resolve(answer);
    });
  });
}

function checkGit() {
  // Deploying from anything but a clean, up-to-date main would ship unreleased relay code.
  const branch = run("git", ["rev-parse", "--abbrev-ref", "HEAD"]).trim();
  if (branch !== "main") fail("switch to main first");
  if (run("git", ["status", "--porcelain"]).trim()) fail("commit or stash your changes first");
  run("git", ["fetch", "--quiet", "origin", "main"]);
  if (run("git", ["rev-parse", "HEAD"]).trim() !== run("git", ["rev-parse", "origin/main"]).trim()) {
    fail("main is not the same as origin/main; pull or push first");
  }
}

async function main() {
  const args = parse(process.argv.slice(2));
  const where = args.local ? "--local" : "--remote";
  const binding = `H_${args.code}`;
  const database = `vshms-h-${args.code.toLowerCase()}`;
  const config = readFileSync(CONFIG, "utf8");
  if (config.includes(`binding = "${binding}"`)) fail(`${binding} is already in wrangler.toml`);
  if (!args.local) checkGit();

  const password = process.env.VSHMS_HOSPITAL_PASSWORD ?? (await ask("Hospital password: "));
  if (password.length < MIN_PASSWORD) fail(`the hospital password needs at least ${MIN_PASSWORD} characters`);
  const adminPassword = process.env.VSHMS_ADMIN_PASSWORD ?? (await ask(`Temporary password for ${args.admin}: `));
  if (adminPassword.length < MIN_ADMIN_PASSWORD) fail(`the administrator's password needs at least ${MIN_ADMIN_PASSWORD} characters`);
  if (adminPassword === password) fail("the administrator's password must differ from the hospital password");
  const started = Date.now();

  const quiet = { stdio: "inherit", env: { ...process.env, CI: "1" } }; // CI: no prompts
  wrangler(["d1", "migrations", "apply", "vshms-control", where], quiet);

  let id = randomUUID(); // local runs: any id, but not the control database's
  if (!args.local) {
    const created = wrangler(["d1", "create", database, "--location", "apac"]);
    id = created.match(/"?database_id"?\s*[=:]\s*"([0-9a-f-]{36})"/)?.[1] ?? fail("no database id in wrangler's answer");
  }
  writeFileSync(
    CONFIG,
    `${config.trimEnd()}\n\n[[d1_databases]]\nbinding = "${binding}"\ndatabase_name = "${database}"\ndatabase_id = "${id}"\nmigrations_dir = "migrations/hospital"\n`,
  );
  wrangler(["d1", "migrations", "apply", database, where], quiet);

  if (!args.local) {
    run("git", ["add", "wrangler.toml"]);
    run("git", ["commit", "--quiet", "-m", `Relay: add hospital ${args.code}`]);
    wrangler(["deploy"], { stdio: "inherit" });
    run("git", ["push", "--quiet", "origin", "main"]);
  }

  const now = new Date().toISOString();
  const statements = [
    `INSERT INTO hospital (code, name, binding, password_hash, created_at) VALUES (${sql(args.code)}, ${sql(args.name.trim())}, ${sql(binding)}, ${sql(hashPassword(password))}, ${sql(now)});`,
    ...args.sites.map(([code, name]) => `INSERT INTO site (hospital, code, name) VALUES (${sql(args.code)}, ${sql(code)}, ${sql(name)});`),
    `INSERT INTO user_login (hospital, user_id, username, full_name, password_hash, must_change, first_admin, updated_at) VALUES (${sql(args.code)}, ${sql(uuid7())}, ${sql(args.admin)}, ${sql(args.adminName)}, ${sql(hashPassword(adminPassword))}, 1, 1, ${sql(now)});`,
    `INSERT INTO audit (at, hospital, action, detail) VALUES (${sql(now)}, ${sql(args.code)}, 'hospital.added', ${sql(JSON.stringify({ sites: args.sites.length }))});`,
  ];
  // Through a file: the shell would mangle quotes in a --command. It holds only the hash.
  const folder = mkdtempSync(join(tmpdir(), "vshms-relay-"));
  try {
    writeFileSync(join(folder, "add.sql"), statements.join("\n"));
    wrangler(["d1", "execute", "vshms-control", where, "--yes", "--file", join(folder, "add.sql")]);
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
  console.log(`Added ${args.code} with ${args.sites.length} branch(es) in ${((Date.now() - started) / 1000).toFixed(1)} s.`);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  await main();
}
