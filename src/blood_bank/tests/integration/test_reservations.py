"""Transfusion and manual discard (R2, R5; #14, #17, #18 and plan section 8).

A rejection is a result, committed with the expiries the evaluation recorded, so they stay even
inside an outer transaction. A missing row raises before anything is written; a technical error
rolls everything back.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import IntegrityError, transaction

from blood_bank.errors import BusinessRuleViolation
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.allocation import allocate
from blood_bank.services.reservations import discard_unit, transfuse
from blood_bank.tests.builders import (
    AT,
    create_available_unit,
    create_event,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integration.test_allocation_service import new_request, red_cells
from blood_bank.tests.integrity import assert_invariants, stored_rows

# AT is 08:00 on 16-12 in Santiago (UTC-3); a reservation made then is held for 24 hours.
HOLD_END = AT + timedelta(hours=24)
MICROSECOND = timedelta(microseconds=1)
NOON = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
# Midnight of 17-12 in Santiago: a unit that expires on 17-12 is expired from then on.
DECEMBER_17 = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)


def at(instant: datetime) -> FakeClock:
    return FakeClock(instant)


def rejection(result, code: str) -> BusinessRuleViolation:
    """The result's rejection, which must have this code."""
    assert result.rejection is not None, "the operation was not rejected"
    assert result.rejection.code == code
    return result.rejection


def events_of(unit_id: str) -> list[tuple]:
    return list(
        BloodUnitEvent.objects.filter(unit_id=unit_id)
        .chronological()
        .values_list("from_status", "to_status", "reason", "occurred_at")
    )


# --- transfuse ---------------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("when", [NOON, HOLD_END - MICROSECOND], ids=["noon", "last microsecond"])
def test_r2_an_active_reservation_is_transfused(when):
    reservation = create_reserved_unit(reserved_at=AT)

    result = transfuse(reservation.pk, at(when))

    assert result.rejection is None
    transfused = result.reservation
    assert (transfused.pk, transfused.status, transfused.finished_at) == (
        reservation.pk,
        "transfused",
        when,
    )
    stored = Reservation.objects.get(pk=reservation.pk)
    assert (stored.status, stored.finished_at) == ("transfused", when)
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "transfused"
    event = BloodUnitEvent.objects.filter(unit_id=reservation.unit_id).chronological().last()
    assert (event.reason, event.reservation_id, event.request_id, event.occurred_at) == (
        "transfused",
        reservation.pk,
        reservation.request_id,
        when,
    )
    assert_invariants()


@pytest.mark.django_db
def test_r2_a_transfused_reservation_is_not_transfused_again():
    reservation = create_reserved_unit(reserved_at=AT)
    transfuse(reservation.pk, at(NOON))
    before = stored_rows()

    result = transfuse(reservation.pk, at(NOON + timedelta(minutes=5)))

    failure = rejection(result, "RESERVATION_NOT_ACTIVE")
    assert failure.details == {"reservation_id": reservation.pk, "status": "transfused"}
    assert result.reservation.status == "transfused"
    assert stored_rows() == before


@pytest.mark.django_db
def test_an_unknown_reservation_is_not_found_and_nothing_is_written():
    # A unit expired on 16-12, pending: an operation that is not found evaluates nothing.
    create_available_unit(expires_on=date(2026, 12, 16))
    before = stored_rows()

    with pytest.raises(BusinessRuleViolation) as failure:
        transfuse(999_999, at(NOON))

    assert failure.value.code == "RESERVATION_NOT_FOUND"

    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("when", [HOLD_END, HOLD_END + timedelta(hours=1)], ids=["24 h", "25 h"])
def test_r2_an_ended_hold_is_not_transfused_and_its_release_is_committed(when):
    reservation = create_reserved_unit(reserved_at=AT)

    result = transfuse(reservation.pk, at(when))

    rejection(result, "RESERVATION_EXPIRED")
    assert (result.reservation.status, result.reservation.finished_at) == ("expired", when)

    stored = Reservation.objects.get(pk=reservation.pk)
    assert (stored.status, stored.finished_at) == ("expired", when)
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "available"
    assert events_of(reservation.unit_id)[-1] == (
        "reserved",
        "available",
        "reservation_expired",
        when,
    )
    assert_invariants()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("expires_on", "when"),
    [
        # Expires on 17-12, while the hold lasts until 08:00.
        (date(2026, 12, 17), DECEMBER_17),
        # Both end at once: R5 first, the unit is discarded and not released.
        (date(2026, 12, 17), HOLD_END),
    ],
    ids=["unit expired, hold current", "both expired"],
)
def test_r5_an_expired_unit_is_not_transfused_and_its_discard_is_committed(expires_on, when):
    reservation = create_reserved_unit(reserved_at=AT, expires_on=expires_on)

    rejection(transfuse(reservation.pk, at(when)), "UNIT_EXPIRED")

    stored = Reservation.objects.get(pk=reservation.pk)
    assert (stored.status, stored.finished_at) == ("unit_discarded", when)
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "discarded"
    assert events_of(reservation.unit_id)[-1] == ("reserved", "discarded", "expired", when)
    assert_invariants()


@pytest.mark.django_db
def test_18_an_old_reservation_never_transfuses_a_unit_reassigned_to_another_request(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 30))
    first = allocate(new_request(facility), fake_clock)
    fake_clock.advance(timedelta(hours=24))
    # The first hold is over: this evaluation releases S-1 and reserves it again.
    second = allocate(new_request(facility, request_id="REQ-S2"), fake_clock)
    (old, _), (new, _) = first.reservations[0], second.reservations[0]
    assert (old.unit_id, new.unit_id) == ("S-1", "S-1")
    before = stored_rows()

    fake_clock.advance(timedelta(minutes=1))
    rejection(transfuse(old.pk, fake_clock), "RESERVATION_EXPIRED")

    assert stored_rows() == before
    assert Reservation.objects.get(pk=new.pk).status == "active"
    assert BloodUnit.objects.get(pk="S-1").status == "reserved"

    assert transfuse(new.pk, fake_clock).rejection is None
    assert BloodUnit.objects.get(pk="S-1").status == "transfused"
    assert_invariants()


@pytest.mark.django_db
def test_r2_a_reservation_whose_unit_was_withdrawn_is_not_active():
    reservation = create_reserved_unit(reserved_at=AT)
    discard_unit(reservation.unit_id, "Bag damaged", at(NOON))

    result = transfuse(reservation.pk, at(NOON + timedelta(minutes=1)))

    assert rejection(result, "RESERVATION_NOT_ACTIVE").details["status"] == "unit_discarded"


@pytest.mark.django_db
def test_17_a_legacy_reservation_is_transfused_without_a_request():
    reservation = create_reserved_unit(origin="legacy_import", reserved_at=AT)

    transfuse(reservation.pk, at(NOON))

    event = BloodUnitEvent.objects.filter(unit_id=reservation.unit_id).chronological().last()
    assert (event.reason, event.reservation_id, event.request_id) == (
        "transfused",
        reservation.pk,
        None,
    )
    assert_invariants()


@pytest.mark.django_db
def test_12_a_failure_writing_the_transfusion_event_rolls_everything_back(monkeypatch):
    reservation = create_reserved_unit(reserved_at=AT)
    # Pending expiry of another unit: rolled back with the rest.
    create_available_unit(expires_on=date(2026, 12, 16))
    before = stored_rows()
    save = BloodUnitEvent.save

    def fail_on_the_transfusion(event, **kwargs):
        if event.reason == "transfused":
            # A real PostgreSQL failure: the reason CHECK rejects the row.
            event.reason = "not_a_reason"
        save(event, **kwargs)

    monkeypatch.setattr(BloodUnitEvent, "save", fail_on_the_transfusion)
    with pytest.raises(IntegrityError):
        transfuse(reservation.pk, at(NOON))

    monkeypatch.undo()
    assert stored_rows() == before


# --- discard_unit ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_r2_an_available_unit_is_discarded_by_hand_with_its_reason():
    unit = create_available_unit()

    result = discard_unit(unit.unit_id, "Bag damaged", at(NOON))

    assert result.rejection is None
    event = result.event

    assert (event.from_status, event.to_status, event.reason, event.note) == (
        "available",
        "discarded",
        "manual_discard",
        "Bag damaged",
    )
    assert (event.reservation_id, event.request_id, event.occurred_at) == (None, None, NOON)
    assert BloodUnit.objects.get(pk=unit.pk).status == "discarded"
    assert_invariants()


@pytest.mark.django_db
def test_r2_a_reserved_unit_discarded_by_hand_closes_its_reservation():
    reservation = create_reserved_unit(reserved_at=AT)

    event = discard_unit(reservation.unit_id, "Bag damaged", at(NOON)).event

    assert (event.from_status, event.reason, event.reservation_id, event.request_id) == (
        "reserved",
        "manual_discard",
        reservation.pk,
        reservation.request_id,
    )
    stored = Reservation.objects.get(pk=reservation.pk)
    assert (stored.status, stored.finished_at) == ("unit_discarded", NOON)
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "discarded"
    assert_invariants()


@pytest.mark.django_db
def test_r2_a_unit_whose_hold_ended_is_released_then_discarded_by_hand():
    reservation = create_reserved_unit(reserved_at=AT)

    discard_unit(reservation.unit_id, "Bag damaged", at(HOLD_END))

    assert [event[1:3] for event in events_of(reservation.unit_id)[-2:]] == [
        ("available", "reservation_expired"),
        ("discarded", "manual_discard"),
    ]
    assert Reservation.objects.get(pk=reservation.pk).status == "expired"
    assert_invariants()


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["discarded", "transfused"])
def test_r2_a_unit_in_a_terminal_status_never_changes(status):
    unit = create_unit(status=status)
    create_event(unit=unit, to_status=status, reason="imported")
    before = stored_rows()

    result = discard_unit(unit.unit_id, "Bag damaged", at(NOON))

    failure = rejection(result, "INVALID_STATE_TRANSITION")
    assert failure.details == {"unit_id": unit.unit_id, "status": status}
    assert result.event is None
    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("reserved", [False, True], ids=["available", "reserved"])
def test_r5_an_expired_unit_is_discarded_as_expired_not_by_hand(reserved):
    if reserved:
        unit_id = create_reserved_unit(reserved_at=AT, expires_on=date(2026, 12, 17)).unit_id
    else:
        unit_id = create_available_unit(expires_on=date(2026, 12, 17)).unit_id
    previous = "reserved" if reserved else "available"

    # R5 first: the expiry is recorded and the unit is no longer one that can be withdrawn.
    result = discard_unit(unit_id, "Bag damaged", at(DECEMBER_17))

    failure = rejection(result, "INVALID_STATE_TRANSITION")
    assert failure.details == {"unit_id": unit_id, "status": "discarded"}
    assert BloodUnit.objects.get(pk=unit_id).status == "discarded"
    assert events_of(unit_id)[-1] == (previous, "discarded", "expired", DECEMBER_17)
    assert_invariants()


@pytest.mark.django_db
def test_an_unknown_unit_is_not_found_and_nothing_is_written():
    create_available_unit(expires_on=date(2026, 12, 16))
    before = stored_rows()

    with pytest.raises(BusinessRuleViolation) as failure:
        discard_unit("U-NONE", "Bag damaged", at(NOON))

    assert failure.value.code == "UNIT_NOT_FOUND"

    assert stored_rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["", "   "])
def test_a_manual_discard_needs_a_reason(reason):
    unit = create_available_unit()
    before = stored_rows()

    with pytest.raises(ValueError):
        discard_unit(unit.unit_id, reason, at(NOON))

    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
def test_r5_a_rejection_inside_an_outer_transaction_keeps_the_expiries_it_recorded():
    """The /code-review scenario: an outer atomic() commits what the rejection recorded."""
    reservation = create_reserved_unit(reserved_at=AT, expires_on=date(2026, 12, 17))
    available_id = create_available_unit(expires_on=date(2026, 12, 17)).unit_id

    with transaction.atomic():
        transfused = transfuse(reservation.pk, at(DECEMBER_17))
        discarded = discard_unit(available_id, "Bag damaged", at(DECEMBER_17))

    assert (transfused.rejection.code, discarded.rejection.code) == (
        "UNIT_EXPIRED",
        "INVALID_STATE_TRANSITION",
    )
    assert Reservation.objects.get(pk=reservation.pk).status == "unit_discarded"
    assert set(
        BloodUnit.objects.filter(pk__in=[reservation.unit_id, available_id]).values_list(
            "status", flat=True
        )
    ) == {"discarded"}
    assert_invariants()
