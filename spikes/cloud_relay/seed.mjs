// Creates the spike's tables and test devices. Synthetic tokens only.
//   node seed.mjs --local        (wrangler's local D1)
//   node seed.mjs --remote       (the account run)
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";

const where = process.argv.includes("--remote") ? "--remote" : "--local";
const hash = (t) => createHash("sha256").update(t).digest("hex");
const run = (db, args) =>
  execFileSync("npx", ["wrangler", "d1", "execute", db, where, "--yes", ...args], { stdio: "inherit", shell: true });

run("vshms-spike-control", ["--file", "sql/control.sql"]);
run("vshms-spike-h-a", ["--file", "sql/hospital.sql"]);
run("vshms-spike-h-b", ["--file", "sql/hospital.sql"]);
const devices = [
  ["tok-a1", "A", "1", "1", 0],
  ["tok-a2", "A", "1", "2", 0],
  ["tok-b1", "B", "1", "1", 0],
  ["tok-c1", "C", "1", "1", 0], // hospital C has no binding deployed: "not ready"
  ["tok-revoked", "A", "1", "9", 1],
];
const sql = [
  "INSERT OR REPLACE INTO hospital (code, binding) VALUES ('A','H_A'),('B','H_B'),('C','H_C');",
  ...devices.map(([t, h, s, d, r]) =>
    `INSERT OR REPLACE INTO device (token_hash, hospital, site, device, revoked) VALUES ('${hash(t)}','${h}','${s}','${d}',${r});`),
].join(" ");
run("vshms-spike-control", ["--command", `"${sql}"`]);
