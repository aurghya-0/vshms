"""The main menu: which jobs show for which modules and permissions (synthetic data only)."""

from vshms.ui import gateway

EVERYTHING = frozenset({"opd", "pharmacy", "stock", "ipd"})
ALL_PERMISSIONS = frozenset({"billing.create", "billing.view", "stock.masters", "stock.adjust",
                             "admin.masters", "settings.modules"})  # fmt: skip


def labels(seen: gateway.Seen) -> set[str]:
    return {item.label for _, items in gateway.visible(seen) for item in items}


def test_every_letter_opens_exactly_one_job() -> None:
    letters = [item.letter for section in gateway.SECTIONS for item in section.items]

    assert len(letters) == len(set(letters))
    assert all(len(x) == 1 and x.isupper() for x in letters)


def test_a_pharmacy_only_hospital_sees_no_patient_or_ward_jobs() -> None:
    seen = gateway.Seen(frozenset({"pharmacy", "stock"}), ALL_PERMISSIONS, online=False)

    shown = labels(seen)

    assert {"Sell medicines", "Goods received", "Stock in hand", "Modules"} <= shown
    assert not {"OPD queue", "Register patient", "Bed board", "Doctors", "Wards and beds"} & shown


def test_ipd_billing_without_the_opd_offers_registering_bills_and_doctors() -> None:
    seen = gateway.Seen(frozenset({"ipdbill"}), ALL_PERMISSIONS, online=False)

    shown = labels(seen)

    assert {"IPD bill", "Register patient", "Bills", "Doctors", "Tariff card"} <= shown
    assert not {"OPD queue", "Billing", "Bed board"} & shown


def test_settings_need_their_permissions() -> None:
    clerk = gateway.Seen(EVERYTHING, frozenset(), online=True)

    shown = labels(clerk)

    assert not {"Staff", "Modules", "Computers", "Bills", "Medicine list"} & shown
    assert "My account" in shown


def test_computers_show_only_when_connected_to_the_cloud() -> None:
    solo = gateway.Seen(EVERYTHING, ALL_PERMISSIONS, online=False)
    connected = gateway.Seen(EVERYTHING, ALL_PERMISSIONS, online=True)

    assert "Computers" not in labels(solo) and "Computers" in labels(connected)


def test_an_empty_section_is_left_out() -> None:
    seen = gateway.Seen(frozenset({"pharmacy", "stock"}), frozenset(), online=False)

    titles = [section.title for section, _ in gateway.visible(seen)]

    assert titles == ["Daily work", "Records", "Settings"]  # Settings keeps My account
