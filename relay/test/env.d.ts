// The bindings the tests see (wrangler.test.toml and vitest.config.ts).
import type { D1Migration } from "cloudflare:test";

declare global {
  namespace Cloudflare {
    interface Env {
      CONTROL: D1Database;
      H_ONE: D1Database;
      H_TWO: D1Database;
      CONTROL_MIGRATIONS: D1Migration[];
      HOSPITAL_MIGRATIONS: D1Migration[];
      PBKDF2_ITERATIONS: string;
    }
  }
}
