"""Talking to the cloud relay (docs/SYNC.md). Only the sync screens and the background sync job
call it; no other screen waits on the internet (CLAUDE.md rule 1).

Answers from the relay carry a short ``error`` code; ``RelayError.code`` holds it, or
``"offline"`` when the relay could not be reached at all. Tests pass an ``httpx.MockTransport``
that plays the relay, so only the HTTP boundary is faked.
"""

from typing import Any

import httpx

TIMEOUT_SECONDS = 20.0


class RelayError(Exception):
    """The relay refused, or could not be reached (``code == "offline"``)."""

    def __init__(self, code: str, status: int = 0, detail: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail = detail or {}


class RelayClient:
    def __init__(
        self, base_url: str, *, token: str = "", transport: httpx.BaseTransport | None = None
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.transport = transport

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            with httpx.Client(
                base_url=self.base_url, timeout=TIMEOUT_SECONDS, transport=self.transport
            ) as client:
                response = client.request(method, path, json=body, headers=headers)
        except httpx.HTTPError as error:
            raise RelayError("offline") from error
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if not isinstance(answer, dict):
            answer = {}
        if response.status_code >= 400:
            raise RelayError(
                str(answer.get("error") or "relay_error"), response.status_code, answer
            )
        return answer

    def enrol(
        self, *, hospital: str, password: str, label: str, site: str = "", has_data: bool = False,
        device_code: str = "",
    ) -> dict[str, Any]:  # fmt: skip
        body = {"hospital": hospital, "password": password, "label": label, "site": site,
                "has_data": has_data, "device_code": device_code}  # fmt: skip
        return self._call("POST", "/v1/enrol", body)

    def login(self, *, username: str, password: str) -> dict[str, Any]:
        return self._call("POST", "/v1/login", {"username": username, "password": password})

    def set_login(
        self, *, actor: str, actor_password: str, user_id: str, username: str, full_name: str,
        temporary_password: str,
    ) -> dict[str, Any]:  # fmt: skip
        body = {"actor": actor, "actor_password": actor_password, "user_id": user_id,
                "username": username, "full_name": full_name,
                "temporary_password": temporary_password}  # fmt: skip
        return self._call("POST", "/v1/users", body)

    def push(self, changes: list[dict[str, Any]]) -> dict[str, Any]:
        return self._call("POST", "/v1/push", {"changes": changes})

    def pull(self, *, after: int) -> dict[str, Any]:
        return self._call("GET", f"/v1/pull?after={int(after)}")

    def ping(self) -> dict[str, Any]:
        """Checks the relay answers and still accepts this computer's token."""
        return self._call("GET", "/v1/ping")

    def devices(self) -> dict[str, Any]:
        return self._call("GET", "/v1/devices")

    def revoke(self, *, actor: str, actor_password: str, device_id: str) -> dict[str, Any]:
        body = {"actor": actor, "actor_password": actor_password, "device_id": device_id}
        return self._call("POST", "/v1/devices/revoke", body)

    def change_password(
        self, *, username: str, new_password: str, password: str = "", change_ticket: str = ""
    ) -> dict[str, Any]:
        body = {"username": username, "new_password": new_password}
        body |= {"change_ticket": change_ticket} if change_ticket else {"password": password}
        return self._call("POST", "/v1/password", body)
