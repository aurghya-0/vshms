"""``current_user`` and ``require("permission.code")``: the contract routes build against.

Task B2/B3 (roles, login, sessions) will provide the real authenticator. Until then the app has
none, so every protected route answers 401: closed by default, never open by accident. The
authenticator is a function stored on ``app.state.authenticate`` (no module-level state, CLAUDE.md
rule 10); it takes the request and returns a ``Principal`` or ``None``. Tests install their own.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException, Request, status


@dataclass(frozen=True)
class Principal:
    """The signed-in user as far as authorisation is concerned."""

    user_id: str
    permissions: frozenset[str] = field(default_factory=frozenset)


Authenticator = Callable[[Request], Principal | None]


def current_user(request: Request) -> Principal:
    authenticate: Authenticator | None = getattr(request.app.state, "authenticate", None)
    principal = authenticate(request) if authenticate else None
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in required")
    return principal


def require(permission: str) -> Callable[[Principal], Principal]:
    """Dependency factory: the user must hold ``permission`` (for example ``stock.receive``)."""

    def check(principal: Principal = Depends(current_user)) -> Principal:  # noqa: B008
        if permission not in principal.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have permission")
        return principal

    return check
