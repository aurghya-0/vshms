import { cloudflareTest, readD1Migrations } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig(async () => {
  const control = await readD1Migrations("migrations/control");
  const hospital = await readD1Migrations("migrations/hospital");
  return {
    plugins: [
      cloudflareTest({
        wrangler: { configPath: "./wrangler.test.toml" },
        miniflare: {
          bindings: { CONTROL_MIGRATIONS: control, HOSPITAL_MIGRATIONS: hospital, PBKDF2_ITERATIONS: "1000" },
        },
      }),
    ],
    test: { setupFiles: ["./test/setup.ts"] },
  };
});
