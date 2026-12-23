"""assert_invariants(): the cross-table invariants of plan section 3, and #47.

The states are inserted directly; each invalid one breaks a single invariant on purpose, unless
one break implies another.
"""

import re
from datetime import UTC, date, datetime, timedelta

import pytest

from blood_bank.tests.builders import (
    AT,
    create_event,
    create_request,
    create_reservation,
    create_unit,
)
from blood_bank.tests.integrity import assert_invariants

pytestmark = pytest.mark.django_db

# 09:00 and 10:00 in Santiago, after AT (08:00).
T1 = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
HOLD_END = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
AFTER_HOLD = datetime(2026, 12, 17, 13, 0, tzinfo=UTC)
DECEMBER_16 = date(2026, 12, 16)
DECEMBER_17 = date(2026, 12, 17)
# Midnight of December 17 in Santiago.
DECEMBER_17_STARTS = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


def donated(status="available", **fields):
    unit = create_unit(status=status, **fields)
    create_event(unit=unit, occurred_at=AT)
    return unit


def reserve(unit, at=T1, **fields):
    request = create_request()
    reservation = create_reservation(
        unit=unit, request=request, created_at=at, expires_at=HOLD_END, **fields
    )
    create_event(
        unit=unit,
        from_status="available",
        to_status="reserved",
        reason="reserved",
        reservation=reservation,
        request=request,
        occurred_at=at,
    )
    return reservation


def close(reservation, to_status, reason, at=T2):
    return create_event(
        unit=reservation.unit,
        from_status="reserved",
        to_status=to_status,
        reason=reason,
        reservation=reservation,
        occurred_at=at,
    )


def test_a_coherent_inventory_passes():
    donated()

    reserve(donated("reserved"))

    transfused = reserve(donated("transfused"), status="transfused", finished_at=T2)
    close(transfused, "transfused", "transfused")

    # A reservation expires once its hold is over (R1 in the review: no earlier).
    released = reserve(donated(), status="expired", finished_at=HOLD_END)
    close(released, "available", "reservation_expired", at=HOLD_END)

    # Discarded on its expiry date (R5), while still reserved.
    expiring = donated("discarded", expires_on=DECEMBER_17)
    discarded = reserve(expiring, status="unit_discarded", finished_at=DECEMBER_17_STARTS)
    close(discarded, "discarded", "expired", at=DECEMBER_17_STARTS)

    legacy_unit = create_unit(status="reserved")
    legacy = create_reservation(unit=legacy_unit, origin="legacy_import", request=None)
    create_event(unit=legacy_unit, to_status="reserved", reason="imported", reservation=legacy)

    assert_invariants()


def test_47_an_expired_historical_donation_passes():
    """Two events of the same instant: registered as available, then discarded as expired."""
    unit = create_unit(status="discarded", expires_on=DECEMBER_16)
    create_event(unit=unit, occurred_at=AT)
    create_event(
        unit=unit,
        from_status="available",
        to_status="discarded",
        reason="expired",
        occurred_at=AT,
    )
    assert_invariants()


def test_a_reserved_unit_needs_an_active_reservation():
    unit = create_unit(status="reserved")
    create_event(unit=unit, to_status="reserved", reason="imported")
    with pytest.raises(AssertionError, match=f"{unit.unit_id} is reserved with 0 active"):
        assert_invariants()


def test_a_unit_that_is_not_reserved_has_no_active_reservation():
    unit = donated()
    reserve(unit)
    create_event(
        unit=unit,
        from_status="reserved",
        to_status="available",
        reason="reservation_expired",
        occurred_at=T2,
    )
    with pytest.raises(AssertionError, match=f"{unit.unit_id} is available with 1 active"):
        assert_invariants()


def test_every_unit_has_events():
    unit = create_unit()
    with pytest.raises(AssertionError, match=f"{unit.unit_id} has no events"):
        assert_invariants()


def test_the_latest_event_leads_to_the_stored_status():
    unit = donated("transfused")
    message = f"{unit.unit_id} is transfused but its latest event leads to available"
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def test_every_reservation_has_its_opening_event():
    unit = donated("reserved")
    reservation = create_reservation(unit=unit, created_at=T1, expires_at=HOLD_END)
    create_event(
        unit=unit, from_status="available", to_status="reserved", reason="reserved", occurred_at=T1
    )
    with pytest.raises(AssertionError, match=f"reservation {reservation.pk} has no reserved event"):
        assert_invariants()


def test_the_opening_event_happens_when_the_reservation_is_created():
    unit = donated("reserved")
    reservation = create_reservation(unit=unit, created_at=AT, expires_at=HOLD_END)
    create_event(
        unit=unit,
        from_status="available",
        to_status="reserved",
        reason="reserved",
        reservation=reservation,
        occurred_at=T1,
    )
    with pytest.raises(
        AssertionError, match=f"reservation {reservation.pk} is not opened at its creation instant"
    ):
        assert_invariants()


@pytest.mark.parametrize(
    ("status", "to_status", "wrong_reason"),
    [
        ("transfused", "transfused", "reservation_expired"),
        ("expired", "available", "transfused"),
        ("unit_discarded", "discarded", "reservation_expired"),
    ],
)
def test_every_closed_reservation_has_its_closing_event(status, to_status, wrong_reason):
    # An expired reservation finishes once its hold is over (CHECK since stage 8).
    at = HOLD_END if status == "expired" else T2
    reservation = reserve(donated(to_status), status=status, finished_at=at)
    close(reservation, to_status, wrong_reason, at=at)
    with pytest.raises(
        AssertionError, match=f"reservation {reservation.pk} is {status} without its closing event"
    ):
        assert_invariants()


def test_the_closing_event_happens_when_the_reservation_finishes():
    reservation = reserve(donated("transfused"), status="transfused", finished_at=T2)
    close(reservation, "transfused", "transfused", at=datetime(2026, 12, 16, 14, 0, tzinfo=UTC))
    with pytest.raises(
        AssertionError, match=f"reservation {reservation.pk} is not closed at its finish instant"
    ):
        assert_invariants()


def test_event_instants_never_decrease_in_write_order():
    """Walked by id: sorted by instant, the later-written earlier event would hide the problem.

    In the canonical order the history then also loses its continuity.
    """
    unit = create_unit(status="available")
    create_event(unit=unit, occurred_at=T2)
    create_event(
        unit=unit, from_status="available", to_status="reserved", reason="reserved", occurred_at=T1
    )
    with pytest.raises(AssertionError, match=f"{unit.unit_id}: event .* goes back in time"):
        assert_invariants()


def test_an_event_of_another_unit_cannot_belong_to_a_reservation():
    """H2: it used to be dropped before the check, next to a valid opening event."""
    reservation = reserve(donated("reserved"))
    other = donated("discarded")
    stray = create_event(
        unit=other,
        from_status="available",
        to_status="discarded",
        reason="manual_discard",
        reservation=reservation,
        occurred_at=T2,
    )
    message = (
        f"event {stray.pk} of reservation {reservation.pk} is about unit {other.unit_id}, "
        f"not {reservation.unit_id}"
    )
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def test_an_event_cannot_refer_to_another_request_than_its_reservation():
    unit = donated("reserved")
    reservation = create_reservation(unit=unit, created_at=T1, expires_at=HOLD_END)
    other = create_request(
        outcome="rejected",
        rejection_reason="no_compatible_units",
        available_compatible_units=0,
        reserved_quantity=0,
    )
    opening = create_event(
        unit=unit,
        from_status="available",
        to_status="reserved",
        reason="reserved",
        reservation=reservation,
        request=other,
        occurred_at=T1,
    )
    message = (
        f"event {opening.pk} of reservation {reservation.pk} refers to request "
        f"{other.request_id}, not {reservation.request_id}"
    )
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def test_a_reservation_for_a_request_is_not_opened_by_an_import():
    unit = create_unit(status="reserved")
    reservation = create_reservation(unit=unit)
    event = create_event(
        unit=unit, to_status="reserved", reason="imported", reservation=reservation
    )
    message = (
        rf"reservation {reservation.pk} of origin request is opened by event {event.pk} "
        r"\(imported\)"
    )
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def test_a_legacy_reservation_is_not_opened_by_a_request():
    unit = donated("reserved")
    reservation = create_reservation(
        unit=unit, origin="legacy_import", request=None, created_at=T1, expires_at=HOLD_END
    )
    event = create_event(
        unit=unit,
        from_status="available",
        to_status="reserved",
        reason="reserved",
        reservation=reservation,
        occurred_at=T1,
    )
    message = (
        rf"reservation {reservation.pk} of origin legacy_import is opened by event {event.pk} "
        r"\(reserved\)"
    )
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def consecutive_reservations(*, closed_first: bool):
    """Reservation A expires and B is made at the same instant; A is closed first or not."""
    unit = donated("transfused")
    first = reserve(unit, status="expired", finished_at=HOLD_END)
    second = create_reservation(
        unit=unit,
        status="transfused",
        created_at=HOLD_END,
        expires_at=datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
        finished_at=AFTER_HOLD,
    )

    def open_second():
        return create_event(
            unit=unit,
            from_status="available",
            to_status="reserved",
            reason="reserved",
            reservation=second,
            request=second.request,
            occurred_at=HOLD_END,
        )

    opened = None if closed_first else open_second()
    close(first, "available", "reservation_expired", at=HOLD_END)
    opened = opened or open_second()
    close(second, "transfused", "transfused", at=AFTER_HOLD)
    return unit, opened


def test_simultaneous_events_in_the_right_order_pass():
    consecutive_reservations(closed_first=True)
    assert_invariants()


def test_h3_each_event_starts_where_the_previous_one_left_the_unit():
    """Codex's counterexample: B is opened before A is closed, at the same instant."""
    unit, opened = consecutive_reservations(closed_first=False)
    message = (
        f"{unit.unit_id}: event {opened.pk} starts from available, "
        "but the previous event leads to reserved"
    )
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def test_h3_the_first_event_of_a_unit_has_no_previous_status():
    unit = create_unit(status="discarded")
    event = create_event(
        unit=unit, from_status="available", to_status="discarded", reason="manual_discard"
    )
    message = f"{unit.unit_id}: event {event.pk} starts from available, but it is the first event"
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def test_h3_only_the_first_event_has_no_previous_status():
    unit = donated()
    again = create_event(unit=unit, to_status="available", reason="imported", occurred_at=T1)
    message = (
        f"{unit.unit_id}: event {again.pk} starts from None, "
        "but the previous event leads to available"
    )
    with pytest.raises(AssertionError, match=message):
        assert_invariants()


def reserve_for(request, unit, **fields):
    """A reservation of unit for an existing request, opened at T1 with its event."""
    reservation = create_reservation(
        unit=unit, request=request, created_at=T1, expires_at=HOLD_END, **fields
    )
    create_event(
        unit=unit,
        from_status="available",
        to_status="reserved",
        reason="reserved",
        reservation=reservation,
        request=request,
        occurred_at=T1,
    )
    return reservation


def test_a_request_counts_its_active_and_closed_reservations():
    request = create_request(
        requested_quantity=2, available_compatible_units=2, reserved_quantity=2
    )
    reserve_for(request, donated("reserved"))
    released = reserve_for(request, donated(), status="expired", finished_at=HOLD_END)
    close(released, "available", "reservation_expired", at=HOLD_END)
    assert_invariants()


def test_a_request_has_as_many_reservations_as_it_reserved():
    request = create_request(
        requested_quantity=2, available_compatible_units=2, reserved_quantity=2
    )
    reserve_for(request, donated("reserved"))
    with pytest.raises(AssertionError, match=f"request {request.pk} reserved 2 units, but has 1"):
        assert_invariants()


def test_a_rejected_request_has_no_reservations():
    request = create_request(
        outcome="rejected",
        rejection_reason="no_compatible_units",
        available_compatible_units=0,
        reserved_quantity=0,
    )
    reserve_for(request, donated("reserved"))
    with pytest.raises(AssertionError, match=f"request {request.pk} reserved 0 units, but has 1"):
        assert_invariants()


# Each change, its reasons and when they apply (R2, R5): see EVENT_REASONS in integrity.py.


def violation(event, text):
    return re.escape(f"event {event.pk} ({event.reason}): {text}")


def test_r2_a_donation_registers_an_available_unit_only():
    unit = create_unit(status="discarded")
    event = create_event(unit=unit, to_status="discarded")
    message = f"event {event.pk}: donation_registered does not change a unit from None to discarded"
    with pytest.raises(AssertionError, match=re.escape(message)):
        assert_invariants()


@pytest.mark.parametrize("reason", ["reserved", "transfused", "reservation_expired"])
def test_r2_each_change_has_a_reason_that_causes_it(reason):
    unit = donated("discarded")
    event = close_unreserved(unit, "discarded", reason, T1)
    message = f"event {event.pk}: {reason} does not change a unit from available to discarded"
    with pytest.raises(AssertionError, match=re.escape(message)):
        assert_invariants()


def close_unreserved(unit, to_status, reason, at):
    return create_event(
        unit=unit, from_status="available", to_status=to_status, reason=reason, occurred_at=at
    )


@pytest.mark.parametrize("expires_on, expired", [(DECEMBER_17, False), (DECEMBER_16, True)])
def test_r5_a_unit_is_discarded_as_expired_from_its_expiry_date_on(expires_on, expired):
    unit = donated("discarded", expires_on=expires_on)
    event = close_unreserved(unit, "discarded", "expired", T1)
    if expired:
        assert_invariants()
    else:
        with pytest.raises(AssertionError, match=violation(event, "the unit has not expired")):
            assert_invariants()


def test_r5_the_expiry_date_starts_at_local_midnight():
    unit = donated("discarded", expires_on=DECEMBER_17)
    close_unreserved(unit, "discarded", "expired", DECEMBER_17_STARTS)
    assert_invariants()

    late = donated("discarded", expires_on=DECEMBER_17)
    event = close_unreserved(late, "discarded", "expired", DECEMBER_17_STARTS - MICROSECOND)
    with pytest.raises(AssertionError, match=violation(event, "the unit has not expired")):
        assert_invariants()


def test_r5_an_expired_unit_is_not_discarded_by_hand():
    unit = donated("discarded", expires_on=DECEMBER_16)
    event = close_unreserved(unit, "discarded", "manual_discard", T1)
    with pytest.raises(AssertionError, match=violation(event, "the unit had expired")):
        assert_invariants()


def test_r5_an_expired_unit_is_not_reserved():
    unit = donated("reserved", expires_on=DECEMBER_16)
    reserve(unit)
    event = unit.events.get(reason="reserved")
    with pytest.raises(AssertionError, match=violation(event, "the unit had expired")):
        assert_invariants()


@pytest.mark.parametrize(
    "to_status, reason, status, finished_at, at, problem",
    [
        (
            "available",
            "reservation_expired",
            "expired",
            HOLD_END,
            HOLD_END - MICROSECOND,
            "is not over",
        ),
        ("transfused", "transfused", "transfused", T2, HOLD_END, "is over"),
        ("discarded", "manual_discard", "unit_discarded", HOLD_END, HOLD_END, "is over"),
    ],
)
def test_r2_a_hold_is_released_once_it_is_over_and_used_only_before(
    to_status, reason, status, finished_at, at, problem
):
    """The event's own instant: PostgreSQL already rejects an expired or transfused reservation
    that finishes on the wrong side of expires_at (test_reservation_constraints.py)."""
    reservation = reserve(donated(to_status), status=status, finished_at=finished_at)
    event = close(reservation, to_status, reason, at=at)
    with pytest.raises(AssertionError, match=violation(event, f"the hold {problem}")):
        assert_invariants()
