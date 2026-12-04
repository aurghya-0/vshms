from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import signed_in_client


def test_health_reports_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["mode"] == "solo"


def test_home_page_renders(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "OPD today" in response.text
