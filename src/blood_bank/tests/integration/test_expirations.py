"""apply_expirations: the expiries the effective status applies, persisted (#3, #15, #16, #17, #32).

R5 before R2: an expired unit is discarded even when its reservation also ended. expires_at is
when a reservation stops holding its unit; finished_at is when the system records it.
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from blood_bank.integrations.dataset import read_dataset
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.dataset_import import import_dataset
from blood_bank.services.inventory import apply_expirations, inventory_transaction
from blood_bank.tests.builders import (
    AT,
    create_available_unit,
    create_event,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.integration.test_dataset_import import (
    EXPIRED_BUT_AVAILABLE_ON_DECEMBER_16,
    LEGACY_RESERVED_UNITS,
)
from blood_bank.tests.integrity import assert_invariants, stored_rows
from config.paths import ORIGINAL_DATASET_DIR

pytestmark = pytest.mark.django_db

# AT is 08:00 in Santiago on 16-12 (UTC-3 in December); a reservation made then ends at HOLD_END.
HOLD_END = AT + timedelta(hours=24)
MICROSECOND = timedelta(microseconds=1)


def expire(at: datetime) -> list[BloodUnitEvent]:
    with inventory_transaction(lambda: at) as tx:
        return apply_expirations(tx)


def status_of(unit_id: str) -> str:
    return BloodUnit.objects.get(pk=unit_id).status


@pytest.mark.parametrize(
    ("expires_on", "at", "expected"),
    [
        # R5: a unit is expired from its expiry date on (today == expires_on), in Santiago.
        (date(2026, 12, 16), AT, "discarded"),
        (date(2026, 12, 17), AT, "available"),
        (date(2026, 12, 17), datetime(2026, 12, 17, 2, 59, 59, tzinfo=UTC), "available"),
        (date(2026, 12, 17), datetime(2026, 12, 17, 3, 0, tzinfo=UTC), "discarded"),
    ],
)
def test_3_an_available_unit_is_discarded_from_its_expiry_date_on(expires_on, at, expected):
    unit = create_available_unit(expires_on=expires_on)

    events = expire(at)

    assert status_of(unit.unit_id) == expected
    if expected == "discarded":
        assert [(event.unit_id, event.reason, event.occurred_at) for event in events] == [
            (unit.unit_id, "expired", at)
        ]
    else:
        assert events == []
    assert_invariants()


@pytest.mark.parametrize("origin", ["request", "legacy_import"])
def test_15_17_a_reservation_ends_exactly_24_hours_after_it_was_made(origin):
    reservation = create_reserved_unit(origin=origin)

    assert expire(HOLD_END - MICROSECOND) == []
    assert Reservation.objects.get(pk=reservation.pk).status == "active"

    [event] = expire(HOLD_END)
    released = Reservation.objects.get(pk=reservation.pk)
    assert (released.status, released.finished_at) == ("expired", HOLD_END)
    assert status_of(reservation.unit_id) == "available"
    assert (event.reason, event.reservation_id, event.request_id) == (
        "reservation_expired",
        reservation.pk,
        reservation.request_id,
    )
    assert_invariants()


def test_15_a_late_release_records_when_it_was_processed_not_when_the_hold_ended():
    reservation = create_reserved_unit()
    processed_at = HOLD_END + timedelta(hours=6)

    expire(processed_at)

    released = Reservation.objects.get(pk=reservation.pk)
    assert (released.expires_at, released.finished_at) == (HOLD_END, processed_at)
    assert BloodUnitEvent.objects.filter(reservation=released).last().occurred_at == processed_at
    assert_invariants()


@pytest.mark.parametrize(
    "at",
    [
        pytest.param(HOLD_END, id="unit and reservation expire together"),
        pytest.param(HOLD_END - timedelta(hours=1), id="unit expires while held"),
    ],
)
def test_16_an_expired_reserved_unit_is_discarded_not_released(at):
    # Expires on 17-12, which starts at 03:00 UTC: before HOLD_END (11:00 UTC).
    reservation = create_reserved_unit(expires_on=date(2026, 12, 17))

    [event] = expire(at)

    assert status_of(reservation.unit_id) == "discarded"
    closed = Reservation.objects.get(pk=reservation.pk)
    assert (closed.status, closed.finished_at) == ("unit_discarded", at)
    assert (event.from_status, event.to_status) == ("reserved", "discarded")
    assert event.reason == "expired"
    assert_invariants()


def test_units_in_a_terminal_status_never_change():
    for status in ("transfused", "discarded"):
        unit = create_unit(
            status=status, collected_on=date(2026, 10, 20), expires_on=date(2026, 12, 1)
        )
        create_event(unit=unit, to_status=status, reason="imported")
    before = stored_rows()

    assert expire(HOLD_END) == []
    assert stored_rows() == before


def test_32_processing_again_changes_nothing_and_records_no_event():
    create_available_unit(expires_on=date(2026, 12, 16))
    create_reserved_unit()
    expire(HOLD_END)
    after_first = stored_rows()

    assert expire(HOLD_END) == []
    assert expire(HOLD_END + timedelta(days=1)) == []
    assert stored_rows() == after_first


def test_nothing_to_process_at_an_earlier_instant_is_not_a_clock_regression():
    """The monotonic guard runs on the first timestamped write: no write, no check."""
    create_available_unit(expires_on=date(2026, 12, 16))
    expire(HOLD_END)
    before = stored_rows()

    assert expire(AT) == []
    assert stored_rows() == before


def test_3_16_17_the_original_dataset_after_its_import_and_after_the_legacy_holds():
    import_dataset(read_dataset(ORIGINAL_DATASET_DIR), now=lambda: AT)

    discarded = expire(AT)
    assert {event.unit_id for event in discarded} == EXPIRED_BUT_AVAILABLE_ON_DECEMBER_16
    assert {event.reason for event in discarded} == {"expired"}
    assert_invariants()

    # Computed independently from unidades.csv: of the 14 reserved units, only U-1094 (red cells
    # collected on 05-11) expires on 17-12, the day the legacy holds end.
    # Available units that expire on 17-12 are discarded too; only reservations matter here.
    closed = [event for event in expire(HOLD_END) if event.reservation_id is not None]
    assert {event.unit_id for event in closed} == LEGACY_RESERVED_UNITS
    assert {event.unit_id for event in closed if event.reason == "expired"} == {"U-1094"}
    assert dict(Reservation.objects.values_list("unit_id", "status"))["U-1094"] == "unit_discarded"
    assert set(
        Reservation.objects.exclude(unit_id="U-1094").values_list("status", "finished_at")
    ) == {("expired", HOLD_END)}
    assert_invariants()
