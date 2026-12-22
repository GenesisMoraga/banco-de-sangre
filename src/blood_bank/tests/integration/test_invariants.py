"""assert_invariants(): the cross-table invariants of plan section 3, and #47.

The states are inserted directly; each invalid one breaks a single invariant on purpose.
"""

from datetime import UTC, datetime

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


def donated(status="available"):
    unit = create_unit(status=status)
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
    create_event(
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

    released = reserve(donated(), status="expired", finished_at=T2)
    close(released, "available", "reservation_expired")

    discarded = reserve(donated("discarded"), status="unit_discarded", finished_at=T2)
    close(discarded, "discarded", "expired")

    legacy_unit = create_unit(status="reserved")
    legacy = create_reservation(unit=legacy_unit, origin="legacy_import", request=None)
    create_event(unit=legacy_unit, to_status="reserved", reason="imported", reservation=legacy)

    assert_invariants()


def test_47_an_expired_historical_donation_passes():
    """Two events of the same instant: registered as available, then discarded as expired."""
    unit = create_unit(status="discarded")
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
    with pytest.raises(
        AssertionError, match=f"reservation {reservation.pk} has no reserved or imported event"
    ):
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
    reservation = reserve(donated(to_status), status=status, finished_at=T2)
    close(reservation, to_status, wrong_reason)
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
    """Walked by id: sorted by instant, the later-written earlier event would hide the problem."""
    unit = create_unit(status="available")
    create_event(unit=unit, occurred_at=T2)
    create_event(
        unit=unit, from_status="available", to_status="reserved", reason="reserved", occurred_at=T1
    )
    with pytest.raises(AssertionError, match=f"{unit.unit_id}: event .* goes back in time"):
        assert_invariants()
