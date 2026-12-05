"""Setting up wards and beds: categories with daily rates, wards, beds (synthetic data only)."""

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.ipd import beds
from vshms.ipd.models import Bed, BedCategory, Ward

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
ACTOR = "admin-1"


def general(session: Session, bed: int = 80000) -> BedCategory:
    return beds.add_category(
        session, name="General ward", icu=False, rates=beds.Rates(bed, 30000, 50000),
        actor_id=ACTOR, now=NOW,
    )  # fmt: skip


def ward(session: Session, name: str = "Female ward") -> Ward:
    return beds.add_ward(session, name=name, actor_id=ACTOR, now=NOW)


# ---- amounts ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "paise"),
    [("1500", 150000), ("1,500.50", 150050), ("₹ 800", 80000), ("", 0), ("0", 0)],
)
def test_rupees_typed_by_a_person_become_paise(typed: str, paise: int) -> None:
    assert beds.parse_rupees(typed, what="bed charge") == paise


@pytest.mark.parametrize("typed", ["abc", "-5", "12.345", "NaN", "Infinity", "99999999999"])
def test_a_wrong_amount_is_refused_in_plain_words(typed: str) -> None:
    with pytest.raises(beds.WardError, match="bed charge"):
        beds.parse_rupees(typed, what="bed charge")


def test_a_required_amount_left_blank_is_refused() -> None:
    with pytest.raises(beds.WardError, match="Enter the bed charge"):
        beds.parse_rupees(" ", what="bed charge", required=True)


# ---- categories -------------------------------------------------------------------------------


def test_a_category_holds_its_three_daily_rates_and_is_audited(session: Session) -> None:
    category = general(session)

    assert (category.bed_rate_paise, category.nursing_rate_paise, category.visit_rate_paise) == (
        80000, 30000, 50000,
    )  # fmt: skip
    actions = [e.action for e in session.scalars(select(audit.AuditEvent))]
    assert actions == ["ipd.category.created"]


def test_a_category_needs_a_bed_rate_and_a_new_name(session: Session) -> None:
    general(session)

    with pytest.raises(beds.WardError, match="already a category"):
        beds.add_category(session, name="  general   WARD ", icu=False, rates=beds.Rates(1),
                          actor_id=ACTOR, now=NOW)  # fmt: skip
    with pytest.raises(beds.WardError, match="bed charge per day"):
        beds.add_category(session, name="ICU", icu=True, rates=beds.Rates(0), actor_id=ACTOR,
                          now=NOW)  # fmt: skip
    with pytest.raises(beds.WardError, match="category name"):
        beds.add_category(session, name=" ", icu=False, rates=beds.Rates(1), actor_id=ACTOR,
                          now=NOW)  # fmt: skip


def test_changing_rates_is_audited_only_when_something_changed(session: Session) -> None:
    category = general(session)

    beds.change_rates(session, category_id=category.id, rates=beds.Rates(90000, 30000, 50000),
                      actor_id=ACTOR, now=NOW)  # fmt: skip
    beds.change_rates(session, category_id=category.id, rates=beds.Rates(90000, 30000, 50000),
                      actor_id=ACTOR, now=NOW)  # fmt: skip

    assert category.bed_rate_paise == 90000
    changes = [e for e in session.scalars(select(audit.AuditEvent))
               if e.action == "ipd.category.rates_changed"]  # fmt: skip
    assert len(changes) == 1
    with pytest.raises(beds.WardError, match="No such bed category"):
        beds.change_rates(session, category_id="missing", rates=beds.Rates(1), actor_id=ACTOR,
                          now=NOW)  # fmt: skip


# ---- wards and beds ---------------------------------------------------------------------------


def test_a_ward_name_must_be_new(session: Session) -> None:
    ward(session)

    with pytest.raises(beds.WardError, match="already a ward"):
        ward(session, "female WARD")


def test_a_run_of_beds_is_numbered_on_from_the_first(session: Session) -> None:
    category, female = general(session), ward(session)

    added = beds.add_beds(session, ward_id=female.id, first_label="g-08", count=3, room="101",
                          category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip

    assert [b.label for b in added] == ["G-08", "G-09", "G-10"]
    assert {b.room for b in added} == {"101"}
    listed = beds.wards(session)
    assert [b.label for b, _c in listed[0].beds] == ["G-08", "G-09", "G-10"]
    assert beds.bed_count(session) == 3


def test_beds_are_listed_in_number_order_not_text_order(session: Session) -> None:
    category, female = general(session), ward(session)

    beds.add_beds(session, ward_id=female.id, first_label="8", count=4, room="",
                  category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip

    assert [b.label for b, _c in beds.wards(session)[0].beds] == ["8", "9", "10", "11"]


def test_the_same_bed_number_twice_in_a_ward_is_refused_and_nothing_is_added(
    session: Session,
) -> None:
    category, female = general(session), ward(session)
    beds.add_beds(session, ward_id=female.id, first_label="G-02", count=1, room="",
                  category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip

    with pytest.raises(beds.WardError, match="already has bed G-02"):
        beds.add_beds(session, ward_id=female.id, first_label="G-01", count=3, room="",
                      category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip

    assert beds.bed_count(session) == 1


def test_the_same_bed_number_in_two_wards_is_fine(session: Session) -> None:
    category = general(session)
    female, male = ward(session), ward(session, "Male ward")

    for w in (female, male):
        beds.add_beds(session, ward_id=w.id, first_label="1", count=1, room="",
                      category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip

    assert beds.bed_count(session) == 2


@pytest.mark.parametrize(
    ("first", "count", "message"),
    [("", 1, "bed number"), ("G-A", 2, "end the first bed number"), ("G-01", 0, "between 1"),
     ("G-01", 101, "between 1"), ("X" * 17, 1, "under 16"), ("X" * 15 + "9", 2, "under 16")],
)  # fmt: skip
def test_bad_bed_numbers_are_refused(first: str, count: int, message: str) -> None:
    with pytest.raises(beds.WardError, match=message):
        beds.bed_labels(first, count)


def test_beds_need_a_real_ward_and_an_active_category(session: Session) -> None:
    category, female = general(session), ward(session)

    with pytest.raises(beds.WardError, match="No such ward"):
        beds.add_beds(session, ward_id="missing", first_label="1", count=1, room="",
                      category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip
    with pytest.raises(beds.WardError, match="Choose a bed category"):
        beds.add_beds(session, ward_id=female.id, first_label="1", count=1, room="",
                      category_id="missing", actor_id=ACTOR, now=NOW)  # fmt: skip
    with pytest.raises(beds.WardError, match="room number"):
        beds.add_beds(session, ward_id=female.id, first_label="1", count=1, room="R" * 17,
                      category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip


def test_a_bed_taken_out_of_service_stays_on_record(session: Session) -> None:
    category, female = general(session), ward(session)
    (bed,) = beds.add_beds(session, ward_id=female.id, first_label="1", count=1, room="",
                           category_id=category.id, actor_id=ACTOR, now=NOW)  # fmt: skip

    beds.set_bed_in_service(session, bed_id=bed.id, in_service=False, actor_id=ACTOR, now=NOW)
    beds.set_bed_in_service(session, bed_id=bed.id, in_service=False, actor_id=ACTOR, now=NOW)

    assert beds.bed_count(session) == 0
    assert session.scalars(select(Bed)).one().active is False
    actions = [e.action for e in session.scalars(select(audit.AuditEvent))]
    assert actions.count("ipd.bed.out_of_service") == 1
    with pytest.raises(beds.WardError, match="No such bed"):
        beds.set_bed_in_service(session, bed_id="missing", in_service=True, actor_id=ACTOR,
                                now=NOW)  # fmt: skip


@given(
    prefix=st.sampled_from(["", "G-", "ICU ", "B"]),
    start=st.integers(min_value=0, max_value=9999),
    width=st.integers(min_value=1, max_value=4),
    count=st.integers(min_value=2, max_value=100),
)
def test_a_run_of_bed_numbers_is_distinct_consecutive_and_keeps_its_prefix(
    prefix: str, start: int, width: int, count: int
) -> None:
    """Invariant: n distinct labels, all with the same prefix, whose numbers run start..start+n-1
    and are never narrower than the first label's zero-padding."""
    first = f"{prefix}{start:0{width}d}"

    labels = beds.bed_labels(first, count)

    assert len(set(labels)) == count
    numbers = [int(x[len(prefix) :]) for x in labels]
    assert all(x.startswith(prefix.upper()) for x in labels)
    assert numbers == list(range(start, start + count))
    assert all(len(x) - len(prefix) >= len(f"{start:0{width}d}") for x in labels)


def test_each_branch_sees_only_its_own_wards_and_beds(session: Session) -> None:
    from vshms.db import make_session_factory

    general(session)
    session.commit()
    category_id = session.scalars(select(BedCategory.id)).one()
    bind = session.get_bind()
    branch_a = make_session_factory(bind, site_id="A", device_id="1")()  # type: ignore[arg-type]
    branch_b = make_session_factory(bind, site_id="B", device_id="2")()  # type: ignore[arg-type]
    for branch, name in ((branch_a, "Test ward A"), (branch_b, "Test ward B")):
        made = beds.add_ward(branch, name=name, actor_id="", now=NOW)
        beds.add_beds(branch, ward_id=made.id, first_label="1", count=2, room="",
                      category_id=category_id, actor_id="", now=NOW)  # fmt: skip
        branch.commit()

    seen_a = [w.ward.name for w in beds.wards(branch_a)]
    same_name_in_b = beds.add_ward(branch_b, name="Test ward A", actor_id="", now=NOW)

    assert seen_a == ["Test ward A"] and beds.bed_count(branch_a) == 2
    assert same_name_in_b.name == "Test ward A"  # names only need to differ within a branch
    branch_a.close()
    branch_b.close()
