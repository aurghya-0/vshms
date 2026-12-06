"""The administrator sets up bed categories, wards and beds (synthetic data only)."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from vshms.db import Base
from vshms.ipd.models import Bed, BedCategory, Ward


@pytest.fixture
def admin(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app) as client:
        yield client


def one(app: FastAPI, model: type) -> object:
    with app.state.session_factory() as session:
        return session.scalars(select(model)).one()


def set_up_ward(admin: TestClient, app: FastAPI) -> tuple[str, str]:
    admin.post("/settings/wards/categories",
               data={"name": "General ward", "bed_rate": "800", "nursing_rate": "300"})  # fmt: skip
    admin.post("/settings/wards", data={"name": "Female ward"})
    category, ward = one(app, BedCategory), one(app, Ward)
    return category.id, ward.id  # type: ignore[attr-defined]


def test_the_administrator_adds_a_category_a_ward_and_a_run_of_beds(
    admin: TestClient, app: FastAPI
) -> None:
    category_id, ward_id = set_up_ward(admin, app)

    response = admin.post(
        f"/settings/wards/{ward_id}/beds",
        data={"label": "G-01", "count": "4", "room": "", "category_id": category_id},
        follow_redirects=True,
    )

    assert "Added 4 bed(s): G-01 to G-04" in response.text
    page = admin.get("/settings/wards").text
    assert "Female ward" in page and "G-04" in page and "Beds in service: 4" in page
    assert 'value="800"' in page and 'value="300"' in page


def test_a_mistake_is_explained_and_nothing_is_saved(admin: TestClient, app: FastAPI) -> None:
    category_id, ward_id = set_up_ward(admin, app)

    bad_rate = admin.post(
        "/settings/wards/categories", data={"name": "ICU", "bed_rate": "lots"},
        follow_redirects=True,
    )  # fmt: skip
    bad_count = admin.post(
        f"/settings/wards/{ward_id}/beds",
        data={"label": "G-01", "count": "two", "category_id": category_id}, follow_redirects=True,
    )  # fmt: skip
    same_ward = admin.post("/settings/wards", data={"name": "female ward"}, follow_redirects=True)

    assert "amount in rupees" in bad_rate.text
    assert "how many beds" in bad_count.text
    assert "already a ward" in same_ward.text
    with app.state.session_factory() as session:
        assert session.scalars(select(Bed)).all() == []
        assert len(session.scalars(select(BedCategory)).all()) == 1


def test_new_rates_are_saved_for_a_category(admin: TestClient, app: FastAPI) -> None:
    category_id, _ward = set_up_ward(admin, app)

    response = admin.post(f"/settings/wards/categories/{category_id}",
                          data={"bed_rate": "950.50", "nursing_rate": "", "visit_rate": "400"},
                          follow_redirects=True)  # fmt: skip

    assert "keep the old rates" in response.text
    category = one(app, BedCategory)
    assert (category.bed_rate_paise, category.nursing_rate_paise, category.visit_rate_paise) == (  # type: ignore[attr-defined]
        95050, 0, 40000,
    )  # fmt: skip


def test_a_bed_can_be_taken_out_of_service_and_back(admin: TestClient, app: FastAPI) -> None:
    category_id, ward_id = set_up_ward(admin, app)
    admin.post(f"/settings/wards/{ward_id}/beds",
               data={"label": "7", "count": "1", "category_id": category_id})  # fmt: skip
    bed_id = one(app, Bed).id  # type: ignore[attr-defined]

    out = admin.post(f"/settings/wards/beds/{bed_id}/service", data={"in_service": "0"},
                     follow_redirects=True)  # fmt: skip
    back = admin.post(f"/settings/wards/beds/{bed_id}/service", data={"in_service": "1"},
                      follow_redirects=True)  # fmt: skip
    missing = admin.post("/settings/wards/beds/nope/service", data={"in_service": "1"},
                         follow_redirects=True)  # fmt: skip

    assert "Bed 7 is out of service" in out.text and "Bed 7 is back in service" in back.text
    assert "No such bed" in missing.text
    assert one(app, Bed).active is True  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/settings/wards"), ("post", "/settings/wards"),
     ("post", "/settings/wards/categories"), ("post", "/settings/wards/categories/x"),
     ("post", "/settings/wards/x/beds"), ("post", "/settings/wards/beds/x/service")],
)  # fmt: skip
def test_only_someone_with_admin_masters_may_set_up_wards(
    app: FastAPI, method: str, path: str
) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app, "patient.view", "stock.masters", "queue.manage") as client:
        response = getattr(client, method)(path)

    assert response.status_code == 403


def test_the_menu_shows_wards_and_beds_only_to_the_administrator(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app) as client:
        admin_page = client.get("/").text
        restrict(app, "patient.view")
        clerk_page = client.get("/").text

    assert 'href="/settings/wards"' in admin_page
    assert 'href="/settings/wards"' not in clerk_page


def test_the_administrator_chooses_how_bed_days_are_counted(
    admin: TestClient, app: FastAPI
) -> None:
    page = admin.get("/settings/wards").text
    assert 'value="calendar" checked' in page and 'value="at_discharge" checked' in page

    saved = admin.post(
        "/settings/wards/policy",
        data={"rule": "midnight", "billing_mode": "running", "cutoff_hour": "10",
              "grace_hours": "4"},
        follow_redirects=True,
    )  # fmt: skip

    assert "IPD settings saved" in saved.text
    assert 'value="midnight" checked' in saved.text and 'value="running" checked' in saved.text
    assert 'name="cutoff_hour" value="10"' in saved.text


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"rule": "weekly", "billing_mode": "running", "cutoff_hour": "12", "grace_hours": "6"},
         "Choose how bed days are counted"),
        ({"rule": "calendar", "billing_mode": "running", "cutoff_hour": "noon",
          "grace_hours": "6"}, "whole numbers"),
        ({"rule": "calendar", "billing_mode": "running", "cutoff_hour": "25",
          "grace_hours": "6"}, "between 0 and 23"),
    ],
)  # fmt: skip
def test_bad_ipd_settings_are_explained(
    admin: TestClient, data: dict[str, str], message: str
) -> None:
    response = admin.post("/settings/wards/policy", data=data, follow_redirects=True)

    assert message in response.text


def test_only_someone_with_admin_masters_may_change_ipd_settings(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app, "ipd.view", "ipd.admit") as client:
        response = client.post("/settings/wards/policy", data={"rule": "midnight"})

    assert response.status_code == 403


def test_adding_categories_wards_and_beds_are_keys_that_open_boxes(
    admin: TestClient, app: FastAPI
) -> None:
    empty = admin.get("/settings/wards").text
    set_up_ward(admin, app)

    ready = admin.get("/settings/wards").text

    assert 'data-key="Alt+C"' in empty and 'data-dialog="category"' in empty
    assert 'data-key="Alt+W"' in empty and 'data-dialog="ward"' in empty
    assert 'data-key="Alt+B"' not in empty  # no ward or category to put beds in yet
    assert 'data-key="Alt+B"' in ready and 'data-dialog="beds"' in ready
    assert "dialogData.ward + &#39;/beds&#39;" in ready  # the box posts to the chosen ward
