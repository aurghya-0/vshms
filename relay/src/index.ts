// The VSHMS relay (docs/SYNC.md): stores and hands out each hospital's changes. Every device
// stays a full offline node; nothing on a hospital screen waits for this Worker.

import { listDevices, revokeDevice, setLogin } from "./admin";
import { enrol } from "./enrol";
import { type Device, deviceFor, type Env, json, refuse } from "./http";
import { changePassword, login } from "./login";
import { pull, push } from "./sync";

export type { Env } from "./http";

type Handler = (request: Request, env: Env, device: Device, now: Date) => Promise<Response>;

// Everything except enrolment needs an enrolled, not revoked, computer's token.
const withDevice: Record<string, Handler> = {
  "POST /v1/login": login,
  "POST /v1/password": changePassword,
  "POST /v1/users": setLogin,
  "GET /v1/devices": listDevices,
  "POST /v1/devices/revoke": revokeDevice,
  "POST /v1/push": push,
  "GET /v1/pull": pull,
  "GET /v1/ping": async () => json({ ok: true }),
};

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const now = new Date();
    const route = `${request.method} ${url.pathname}`;
    try {
      if (route === "GET /health") return json({ ok: true });
      if (route === "POST /v1/enrol") return await enrol(request, env, now);
      const handler = withDevice[route];
      if (!handler) return refuse("not_found", 404);
      const device = await deviceFor(request, env);
      if (device instanceof Response) return device;
      return await handler(request, env, device, now);
    } catch (error) {
      console.error(route, error instanceof Error ? error.message : "error"); // never request data
      return refuse("relay_error", 500);
    }
  },
} satisfies ExportedHandler<Env>;
