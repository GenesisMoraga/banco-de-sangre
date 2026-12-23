"""#40: reads report effective statuses without maintenance and never write (plan section 6)."""

from collections.abc import Callable
from datetime import date, datetime, timedelta

import pytest

from blood_bank.models import BloodUnitEvent, Reservation
from blood_bank.services import reporting
from blood_bank.services.allocation import allocate
from blood_bank.services.reporting import request_view, unit_view
from blood_bank.services.reservations import discard_unit
from blood_bank.tests.builders import (
    AT,
    create_available_unit,
    create_event,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.concurrency import TIMEOUT_SECONDS, Worker
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integration.test_allocation_service import new_request, red_cells
from blood_bank.tests.integrity import stored_rows

pytestmark = pytest.mark.django_db

HOLD_END = AT + timedelta(hours=24)
MICROSECOND = timedelta(microseconds=1)


@pytest.mark.parametrize(
    ("expires_on", "when", "effective"),
    [
        (date(2027, 1, 12), HOLD_END - MICROSECOND, "reserved"),
        (date(2027, 1, 12), HOLD_END, "available"),
        # R5 before R2.
        (date(2026, 12, 17), HOLD_END, "discarded"),
    ],
    ids=["hold current", "hold over", "unit expired"],
)
def test_40_a_reserved_unit_is_read_with_its_effective_status(expires_on, when, effective):
    unit_id = create_reserved_unit(reserved_at=AT, expires_on=expires_on).unit_id
    before = stored_rows()

    view = unit_view(unit_id, FakeClock(when))

    assert (view.unit.unit_id, view.unit.status, view.status) == (unit_id, "reserved", effective)
    assert stored_rows() == before


@pytest.mark.parametrize(
    ("status", "expires_on", "effective"),
    [
        ("available", date(2026, 12, 17), "available"),
        ("available", date(2026, 12, 16), "discarded"),
        # Terminal statuses never change, expired or not.
        ("transfused", date(2026, 12, 16), "transfused"),
        ("discarded", date(2027, 1, 12), "discarded"),
    ],
)
def test_40_an_unreserved_unit_is_read_with_its_effective_status(status, expires_on, effective):
    unit = create_unit(status=status, expires_on=expires_on)
    create_event(unit=unit, to_status=status, reason="imported")

    assert unit_view(unit.unit_id, FakeClock(AT)).status == effective


def test_a_unit_is_read_with_its_history_in_the_canonical_order():
    unit = create_unit(status="discarded", expires_on=date(2026, 12, 16))
    registered = create_event(unit=unit, occurred_at=AT)
    expired = create_event(
        unit=unit, from_status="available", to_status="discarded", reason="expired", occurred_at=AT
    )

    view = unit_view(unit.unit_id, FakeClock(AT))

    assert [event.pk for event in view.events] == [registered.pk, expired.pk]
    assert all(isinstance(event, BloodUnitEvent) for event in view.events)


def test_an_unknown_unit_or_request_reads_as_none():
    assert unit_view("U-NONE", FakeClock(AT)) is None
    assert request_view("REQ-NONE", FakeClock(AT)) is None


@pytest.mark.parametrize(
    ("expires_on", "effective"),
    [(date(2026, 12, 30), "expired"), (date(2026, 12, 17), "unit_discarded")],
)
def test_40_a_request_is_read_with_its_original_outcome_and_effective_reservations(
    facility, fake_clock, expires_on, effective
):
    red_cells("S-1", "O+", expires_on)
    red_cells("S-2", "O+", date(2026, 12, 31))
    result = allocate(new_request(facility, requested_quantity=2), fake_clock)
    before = stored_rows()
    later = fake_clock.current + timedelta(hours=24)

    view = request_view(result.request.request_id, FakeClock(later))

    assert (view.request.outcome, view.request.reserved_quantity, view.at) == (
        "fulfilled",
        2,
        later,
    )
    assert [(r.unit_id, status) for r, status in view.reservations] == [
        ("S-1", effective),
        ("S-2", "expired"),
    ]
    assert stored_rows() == before
    assert set(Reservation.objects.values_list("status", flat=True)) == {"active"}


def test_a_read_at_an_instant_before_the_latest_write_is_not_a_clock_regression(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 30))
    result = allocate(new_request(facility), fake_clock)

    an_hour_earlier = FakeClock(fake_clock.current - timedelta(hours=1))
    view = request_view(result.request.request_id, an_hour_earlier)

    assert [status for _, status in view.reservations] == ["active"]


def test_reads_take_a_fixed_number_of_queries(facility, fake_clock, django_assert_num_queries):
    for n in range(1, 6):
        red_cells(f"S-{n}", "O+", date(2026, 12, 30))
    request_id = allocate(new_request(facility, requested_quantity=5), fake_clock).request.pk
    unit_id = create_available_unit().unit_id

    # The request, then its reservations with their units.
    with django_assert_num_queries(2):
        request_view(request_id, fake_clock)
    # The unit with its hold end, then its events.
    with django_assert_num_queries(2):
        unit_view(unit_id, fake_clock)


def committed_meanwhile(write) -> None:
    """Run write in another connection and wait for its commit."""
    worker = Worker(write)
    worker.start()
    worker.join(TIMEOUT_SECONDS)
    worker.value()


class CommitRightAfterReading:
    """The clock of a read (D11): it answers at, then, on its first call, lets write commit in
    another connection before the read goes on, as a commit landing right after the read took
    its instant. calls counts the instants the read took."""

    def __init__(self, at: datetime, write: Callable[[], object]) -> None:
        self.at = at
        self._write = write
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        if self.calls == 1:
            committed_meanwhile(self._write)
        return self.at


@pytest.mark.django_db(transaction=True)
def test_d5_a_unit_and_its_history_are_read_from_one_snapshot(monkeypatch):
    unit_id = create_available_unit().unit_id
    noon = AT + timedelta(hours=4)
    read_status = reporting.effective_status

    def discarded_between_the_two_queries(unit, **kwargs):
        committed_meanwhile(lambda: discard_unit(unit_id, "Bag damaged", FakeClock(noon)))
        return read_status(unit, **kwargs)

    monkeypatch.setattr(reporting, "effective_status", discarded_between_the_two_queries)
    view = unit_view(unit_id, FakeClock(noon))

    assert view.status == "available"
    assert [event.reason for event in view.events] == ["donation_registered"]

    monkeypatch.undo()
    later = unit_view(unit_id, FakeClock(noon))
    assert later.status == "discarded"
    assert [event.reason for event in later.events] == ["donation_registered", "manual_discard"]
