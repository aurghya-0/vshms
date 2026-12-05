"""An in-process stand-in for the cloud relay (relay/ in this repository), for the Python tests.

It answers the same requests with the same JSON as the Worker, through an
``httpx.MockTransport``, so the app's own HTTP client runs unchanged: only the network boundary
is faked (CLAUDE.md testing rules). The Worker itself is tested in relay/test with Miniflare.
Synthetic hospitals and passwords only.
"""

import json
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

HOSPITAL_PHRASE = "test hospital phrase"  # synthetic
PERSON_PHRASE = "test person phrase"  # synthetic


@dataclass
class FakeLogin:
    user_id: str
    username: str
    full_name: str
    phrase: str = PERSON_PHRASE
    must_change: bool = False
    first_admin: bool = False
    active: bool = True
    ticket: str = ""


@dataclass
class FakeDevice:
    id: str
    site: str
    code: str
    label: str
    token: str
    brought_data: bool
    revoked: bool = False


@dataclass
class FakeRelay:
    hospital: str = "TST"
    name: str = "Test Hospital"
    password: str = HOSPITAL_PHRASE
    sites: dict[str, str] = field(default_factory=lambda: {"A": "Test Branch A"})
    devices: list[FakeDevice] = field(default_factory=list)
    logins: dict[str, FakeLogin] = field(default_factory=dict)
    requests: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    offline: bool = False
    # The hospital's change log, as the relay keeps it: one dict per stored change.
    changes: list[dict[str, Any]] = field(default_factory=list)
    url: str = "https://relay.example.test"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.offline:
            raise httpx.ConnectError("no internet", request=request)
        body = json.loads(request.content or b"{}")
        self.requests.append((f"{request.method} {request.url.path}", body))
        route = f"{request.method} {request.url.path}"
        if route == "POST /v1/enrol":
            return self.enrol(body)
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not any(d.token == token and not d.revoked for d in self.devices):
            return httpx.Response(401, json={"error": "device_revoked"})
        if route == "POST /v1/login":
            return self.login(body)
        if route == "POST /v1/password":
            return self.change_password(body)
        me = next(d for d in self.devices if d.token == token)
        if route == "GET /v1/ping":
            return httpx.Response(200, json={"ok": True})
        if route == "POST /v1/push":
            return self.push(me, body)
        if route == "GET /v1/pull":
            return self.pull(me, int(request.url.params.get("after", "0")))
        if route == "GET /v1/devices":
            listed = [{"id": d.id, "site": d.site, "site_name": self.sites[d.site], "code": d.code,
                       "label": d.label, "enrolled_at": "2026-12-05T06:00:00+00:00",
                       "revoked_at": "2026-12-05T07:00:00+00:00" if d.revoked else None,
                       "last_seen_at": None} for d in self.devices]  # fmt: skip
            return httpx.Response(200, json={"devices": listed, "this_device": me.id})
        if route in {"POST /v1/users", "POST /v1/devices/revoke"}:
            actor = self.logins.get(str(body.get("actor", "")))
            if actor is None or body.get("actor_password") != actor.phrase:
                return httpx.Response(401, json={"error": "wrong_password"})
            if route == "POST /v1/users":
                return self.set_login(body)
            target = next((d for d in self.devices if d.id == body.get("device_id")), None)
            if target is None:
                return httpx.Response(404, json={"error": "unknown_device"})
            target.revoked = True
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"error": "not_found"})

    def add_login(self, username: str, **options: Any) -> FakeLogin:
        found = FakeLogin(str(uuid.uuid4()), username, f"Test {username.title()}", **options)
        self.logins[username] = found
        return found

    def login(self, body: dict[str, Any]) -> httpx.Response:
        found = self.logins.get(str(body.get("username", "")).lower())
        if found is None or body.get("password") != found.phrase:
            return httpx.Response(401, json={"error": "wrong_password"})
        if not found.active:
            return httpx.Response(403, json={"error": "inactive"})
        answer = {"user_id": found.user_id, "username": found.username,
                  "full_name": found.full_name, "must_change": found.must_change,
                  "first_admin": found.first_admin}  # fmt: skip
        if found.must_change:
            found.ticket = secrets.token_urlsafe(16)
            answer["change_ticket"] = found.ticket
        return httpx.Response(200, json=answer)

    def change_password(self, body: dict[str, Any]) -> httpx.Response:
        found = self.logins.get(str(body.get("username", "")))
        if found is None or not found.ticket or body.get("change_ticket") != found.ticket:
            return httpx.Response(401, json={"error": "ticket_expired"})
        fresh = str(body.get("new_password", ""))
        if len(fresh) < 8:
            return httpx.Response(400, json={"error": "too_short", "min": 8})
        if fresh == found.phrase:
            return httpx.Response(400, json={"error": "same_password"})
        found.phrase, found.must_change, found.ticket = fresh, False, ""
        return httpx.Response(200, json={"ok": True})

    def enrol(self, body: dict[str, Any]) -> httpx.Response:
        if not body.get("hospital") or not body.get("password") or not body.get("label"):
            return httpx.Response(400, json={"error": "bad_request"})
        if body["hospital"].upper() != self.hospital or body["password"] != self.password:
            return httpx.Response(401, json={"error": "wrong_password"})
        wanted = str(body.get("site") or "").upper()
        if wanted and wanted not in self.sites:
            return httpx.Response(400, json={"error": "unknown_site"})
        if not wanted and len(self.sites) > 1:
            choose = [{"code": c, "name": n} for c, n in sorted(self.sites.items())]
            return httpx.Response(200, json={"choose_site": choose})
        site = wanted or next(iter(self.sites))
        if body.get("has_data") and any(d.brought_data or d.site == site for d in self.devices):
            return httpx.Response(409, json={"error": "has_data_refused"})
        used = {d.code for d in self.devices}
        kept = str(body.get("device_code") or "")
        code = kept if body.get("has_data") and kept.isdigit() and kept not in used else ""
        code = code or str(max((int(c) for c in used), default=0) + 1)
        found = FakeDevice(str(uuid.uuid4()), site, code, body["label"],
                           secrets.token_urlsafe(32), bool(body.get("has_data")))  # fmt: skip
        first = not any(d.site == site and not d.revoked for d in self.devices)
        self.devices.append(found)
        return httpx.Response(200, json={
            "token": found.token, "device_id": found.id, "device_code": code,
            "first_at_site": first,
            "site": {"code": site, "name": self.sites[site]},
            "hospital": {"code": self.hospital, "name": self.name},
        })  # fmt: skip

    def set_login(self, body: dict[str, Any]) -> httpx.Response:
        temporary = str(body.get("temporary_password", ""))
        if len(temporary) < 8:
            return httpx.Response(400, json={"error": "too_short", "min": 8})
        username = str(body["username"])
        clash = self.logins.get(username)
        if clash is not None and clash.user_id != body["user_id"]:
            return httpx.Response(409, json={"error": "username_taken"})
        self.logins[username] = FakeLogin(str(body["user_id"]), username, str(body["full_name"]),
                                          phrase=temporary, must_change=True)  # fmt: skip
        return httpx.Response(200, json={"ok": True})

    def push(self, me: FakeDevice, body: dict[str, Any]) -> httpx.Response:
        held = {(c["device"], c["outbox_seq"]) for c in self.changes}
        stored = 0
        for change in body["changes"]:
            if (me.id, change["outbox_seq"]) in held:
                continue
            self.changes.append({**change, "device": me.id, "site": me.site,
                                 "seq": len(self.changes) + 1})  # fmt: skip
            stored += 1
        return httpx.Response(
            200, json={"stored": stored, "ignored": len(body["changes"]) - stored}
        )

    page: int = 1000

    def pull(self, me: FakeDevice, after: int) -> httpx.Response:
        rows = [c for c in self.changes if c["seq"] > after][: self.page]
        last = rows[-1]["seq"] if rows else after
        mine = [c for c in rows if c["device"] != me.id]
        return httpx.Response(200, json={"changes": mine, "last": last,
                                         "more": len(rows) == self.page})  # fmt: skip
