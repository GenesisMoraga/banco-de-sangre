"""Registering donations: #2 (R1 and an expired historical donation), #35 and #47."""

from datetime import UTC, date, datetime

import pytest
from django.db import IntegrityError

from blood_bank.errors import BusinessRuleViolation
from blood_bank.models import BloodUnit, BloodUnitEvent, Donor
from blood_bank.services.donations import DonationInput, register_donation
from blood_bank.tests.builders import create_donor, create_unit
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db

# 10:00 on 16-12 in Santiago (UTC-3).
AT = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
# 23:30 on 16-12 in Santiago, already 17-12 in UTC.
LATE_EVENING = datetime(2026, 12, 17, 2, 30, tzinfo=UTC)


def donation(**fields) -> DonationInput:
    defaults = {
        "unit_id": "U-D1",
        "blood_group": "O-",
        "component": "red_cells",
        "collected_on": date(2026, 12, 1),
    }
    return DonationInput(**(defaults | fields))


def rejected_with(code: str, donation_input: DonationInput, at: datetime = AT) -> None:
    before = stored_rows()
    with pytest.raises(BusinessRuleViolation) as failure:
        register_donation(donation_input, FakeClock(at))
    assert failure.value.code == code
    assert stored_rows() == before


def history(unit_id: str) -> list[tuple]:
    return list(
        BloodUnitEvent.objects.filter(unit_id=unit_id)
        .chronological()
        .values_list("from_status", "to_status", "reason", "occurred_at")
    )


@pytest.mark.parametrize(
    ("component", "collected_on", "expires_on"),
    [
        # 42, 5 and 365 days (R1).
        ("red_cells", date(2026, 12, 1), date(2027, 1, 12)),
        ("platelets", date(2026, 12, 14), date(2026, 12, 19)),
        ("plasma", date(2026, 12, 1), date(2027, 12, 1)),
    ],
)
def test_2_a_donation_is_registered_available_with_its_expiry_date(
    component, collected_on, expires_on
):
    unit = register_donation(
        donation(component=component, collected_on=collected_on), FakeClock(AT)
    )

    stored = BloodUnit.objects.get(pk="U-D1")
    assert (unit.pk, unit.status) == ("U-D1", "available")
    assert (stored.component, stored.collected_on, stored.expires_on) == (
        component,
        collected_on,
        expires_on,
    )
    assert (stored.status, stored.created_at, stored.donor_id) == ("available", AT, None)
    assert history("U-D1") == [(None, "available", "donation_registered", AT)]
    assert_invariants()


def test_2_47_an_expired_historical_donation_is_registered_and_discarded_at_once():
    # 42 days after 04-11 is 16-12, the day of the registration: already expired (R5).
    unit = register_donation(donation(collected_on=date(2026, 11, 4)), FakeClock(AT))

    assert unit.status == "discarded"
    assert BloodUnit.objects.get(pk="U-D1").expires_on == date(2026, 12, 16)
    assert history("U-D1") == [
        (None, "available", "donation_registered", AT),
        ("available", "discarded", "expired", AT),
    ]
    events = list(BloodUnitEvent.objects.filter(unit_id="U-D1").chronological())
    assert events[0].pk < events[1].pk
    assert_invariants()


def test_2_a_unit_collected_on_the_local_date_is_registered_and_the_next_day_is_rejected():
    # The local date of 23:30 is still 16-12 (R5 dates are local).
    register_donation(donation(collected_on=date(2026, 12, 16)), FakeClock(LATE_EVENING))
    rejected_with(
        "COLLECTION_DATE_IN_FUTURE",
        donation(unit_id="U-D2", collected_on=date(2026, 12, 17)),
        at=LATE_EVENING,
    )


def test_a_unit_id_is_registered_once():
    create_unit(unit_id="U-D1")
    rejected_with("DUPLICATE_UNIT_ID", donation())


def test_an_unknown_donor_is_rejected():
    rejected_with("UNKNOWN_DONOR", donation(donor_id="D-NONE"))


def test_a_donor_gives_units_of_their_own_blood_group():
    create_donor(donor_id="D-1", blood_group="A+")
    rejected_with("DONOR_BLOOD_GROUP_MISMATCH", donation(donor_id="D-1"))


@pytest.mark.parametrize(
    ("collected_on", "last_donation_on"),
    [
        (date(2026, 12, 14), date(2026, 12, 14)),
        # An older donation registered late never moves the date back.
        (date(2026, 11, 20), date(2026, 12, 10)),
        (date(2026, 12, 10), date(2026, 12, 10)),
    ],
)
def test_35_the_last_donation_never_goes_back(collected_on, last_donation_on):
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 12, 10))

    unit = register_donation(donation(donor_id="D-1", collected_on=collected_on), FakeClock(AT))

    assert BloodUnit.objects.get(pk=unit.pk).donor_id == "D-1"
    assert Donor.objects.get(pk="D-1").last_donation_on == last_donation_on
    assert_invariants()


def test_a_deferred_donor_can_still_register_a_donation():
    """R8 decides whom to call, not which donations to register (no invented clinical rule)."""
    create_donor(donor_id="D-1", blood_group="O-", deferred=True)
    assert register_donation(donation(donor_id="D-1"), FakeClock(AT)).status == "available"


@pytest.mark.parametrize(
    "fields",
    [
        {"unit_id": ""},
        {"unit_id": "   "},
        {"unit_id": "U" * 33},
        {"blood_group": "O"},
        {"component": "whole_blood"},
    ],
)
def test_an_invalid_donation_is_rejected_before_anything_is_written(fields):
    with pytest.raises(ValueError):
        donation(**fields)


def test_12_a_technical_failure_rolls_the_whole_donation_back(monkeypatch):
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 9, 1))
    before = stored_rows()
    save = BloodUnitEvent.save

    def save_an_invalid_event(event, **kwargs):
        # A real PostgreSQL failure: the reason CHECK rejects the row.
        event.reason = "not_a_reason"
        save(event, **kwargs)

    monkeypatch.setattr(BloodUnitEvent, "save", save_an_invalid_event)
    with pytest.raises(IntegrityError):
        register_donation(donation(donor_id="D-1"), FakeClock(AT))

    monkeypatch.undo()
    assert stored_rows() == before
