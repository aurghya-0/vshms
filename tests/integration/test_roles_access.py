"""Allowed and denied access for every default role on a sample route (task B2)."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from vshms.core import accounts
from vshms.core.permissions import DEFAULT_ROLES, Principal
from vshms.db import Base

# (path, permission it needs, a role that must be allowed)
ROUTES = [
    ("GET", "/api/stock/stores", "stock.view"),
    ("POST", "/api/stock/purchase-orders/none/approve", "purchasing.approve"),
]


def _authenticate(request: Request) -> Principal | None:
    user_id = request.headers.get("x-test-user")
    if not user_id:
        return None
    with request.app.state.session_factory() as session:
        return accounts.principal_for(session, user_id)


@pytest.fixture
def world(app: FastAPI) -> Iterator[tuple[TestClient, dict[str, str]]]:
    Base.metadata.create_all(app.state.engine)
    app.state.authenticate = _authenticate
    ids: dict[str, str] = {}
    with app.state.session_factory() as session:
        accounts.seed_default_roles(session)
        for role in DEFAULT_ROLES:
            ids[role] = accounts.create_user(
                session, username=f"user-{role}", full_name=f"Test {role}", role_codes=[role]
            ).id
        session.commit()
    with TestClient(app) as client:
        yield client, ids


@pytest.mark.parametrize(("method", "path", "needed"), ROUTES)
@pytest.mark.parametrize("role", list(DEFAULT_ROLES))
def test_each_default_role_is_allowed_or_denied_by_its_permissions(
    world: tuple[TestClient, dict[str, str]], role: str, method: str, path: str, needed: str
) -> None:
    client, ids = world

    response = client.request(method, path, headers={"x-test-user": ids[role]})

    if needed in DEFAULT_ROLES[role][1]:
        assert response.status_code not in {401, 403}, (role, path)
    else:
        assert response.status_code == 403, (role, path)


def test_an_unknown_user_is_not_signed_in(world: tuple[TestClient, dict[str, str]]) -> None:
    client, _ = world

    assert client.get("/api/stock/stores", headers={"x-test-user": "nobody"}).status_code == 401


def test_a_deactivated_user_loses_access_at_once(
    app: FastAPI, world: tuple[TestClient, dict[str, str]]
) -> None:
    client, ids = world
    with app.state.session_factory() as session:
        user = session.get(accounts.User, ids["admin"])
        assert user is not None
        user.active = False
        session.commit()

    assert client.get("/api/stock/stores", headers={"x-test-user": ids["admin"]}).status_code == 401
