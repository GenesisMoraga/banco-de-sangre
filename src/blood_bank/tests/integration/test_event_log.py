"""#10 and #47: the unit event log, its constraints and its canonical order."""

from datetime import UTC, datetime

import pytest
from django.db import IntegrityError, models, transaction
from django.db.models import ProtectedError
from psycopg.errors import NotNullViolation

from blood_bank.models import BloodUnitEvent
from blood_bank.tests.builders import AT, create_event, create_reservation, create_unit
from blood_bank.tests.integrity import assert_violates

pytestmark = pytest.mark.django_db

UNIT_STATUSES = ["available", "reserved", "transfused", "discarded"]
CREATION_REASONS = ["donation_registered", "imported"]
CHANGE_REASONS = ["reserved", "reservation_expired", "transfused", "expired", "manual_discard"]
FROM_STATUS_RULE = "bloodunitevent_from_status_matches_reason"


@pytest.mark.parametrize(
    ("reason", "from_status"),
    [(reason, None) for reason in CREATION_REASONS]
    + [(reason, "available") for reason in CHANGE_REASONS],
)
def test_every_approved_reason_is_accepted(reason, from_status):
    create_event(from_status=from_status, reason=reason)


def test_every_unit_status_is_accepted_before_and_after_a_change():
    for status in UNIT_STATUSES:
        create_event(from_status=status, to_status=status, reason="manual_discard")


def test_the_event_that_creates_a_unit_has_no_previous_status():
    assert create_event(from_status=None).from_status is None


@pytest.mark.parametrize("status", UNIT_STATUSES)
def test_an_imported_unit_starts_in_its_original_status(status):
    """The import records each unit as found in the file, transfused and discarded included."""
    create_event(from_status=None, to_status=status, reason="imported")


@pytest.mark.parametrize("from_status", UNIT_STATUSES)
@pytest.mark.parametrize("reason", CREATION_REASONS)
def test_an_event_that_creates_a_unit_rejects_a_previous_status(reason, from_status):
    assert_violates(lambda: create_event(from_status=from_status, reason=reason), FROM_STATUS_RULE)


@pytest.mark.parametrize("reason", CHANGE_REASONS)
def test_an_event_that_changes_a_status_requires_the_previous_one(reason):
    assert_violates(lambda: create_event(from_status=None, reason=reason), FROM_STATUS_RULE)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reason", "lost"),
        ("reason", ""),
        ("from_status", "lost"),
        ("from_status", ""),
        ("to_status", "lost"),
        ("to_status", ""),
    ],
)
def test_an_event_rejects_a_value_outside_its_enum(field, value):
    # A previous status and a change reason: the row breaks only the enum check under test.
    fields = {"from_status": "available", "reason": "reserved", field: value}
    assert_violates(lambda: create_event(**fields), f"bloodunitevent_{field}_valid")


def test_an_event_always_has_a_new_status():
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        create_event(to_status=None)
    assert isinstance(caught.value.__cause__, NotNullViolation)
    assert caught.value.__cause__.diag.column_name == "to_status"


def test_an_event_may_link_its_reservation_and_request():
    reservation = create_reservation()
    event = create_event(
        unit=reservation.unit,
        from_status="available",
        to_status="reserved",
        reason="reserved",
        reservation=reservation,
        request=reservation.request,
    )
    assert (event.reservation, event.request) == (reservation, reservation.request)


def test_an_event_needs_neither_a_reservation_nor_a_request():
    event = create_event()
    assert (event.reservation, event.request) == (None, None)


def test_a_unit_with_events_cannot_be_deleted():
    event = create_event()
    with pytest.raises(ProtectedError):
        event.unit.delete()


def test_a_reservation_with_events_cannot_be_deleted():
    reservation = create_reservation()
    create_event(unit=reservation.unit, reservation=reservation)
    with pytest.raises(ProtectedError):
        reservation.delete()


def test_47_events_of_the_same_instant_follow_their_id():
    """Inserted in the reverse order of their ids, so storage order cannot pass for the rule."""
    unit = create_unit(status="discarded")
    expired = create_event(
        id=10**12 + 2, unit=unit, from_status="available", to_status="discarded", reason="expired"
    )
    registered = create_event(id=10**12 + 1, unit=unit)
    assert list(unit.events.all()) == [registered, expired]
    assert list(unit.events.chronological()) == [registered, expired]


def test_47_the_latest_event_of_an_instant_is_the_last_written():
    unit = create_unit(status="discarded")
    create_event(unit=unit)
    expired = create_event(
        unit=unit, from_status="available", to_status="discarded", reason="expired"
    )
    assert unit.events.chronological().last() == expired


def test_the_instant_orders_events_before_the_id():
    unit = create_unit()
    later = create_event(unit=unit, occurred_at=datetime(2026, 12, 16, 15, 0, tzinfo=UTC))
    earlier = create_event(unit=unit, occurred_at=AT)
    assert list(unit.events.chronological()) == [earlier, later]


def test_47_the_id_that_breaks_ties_is_a_big_auto_field():
    assert isinstance(BloodUnitEvent._meta.pk, models.BigAutoField)
