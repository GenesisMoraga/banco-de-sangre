"""Assertions about database integrity, shared by integration and acceptance tests."""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from typing import Final

import pytest
from django.db import IntegrityError, transaction

from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation

OPENING_REASONS: Final = {"reserved", "imported"}
CLOSING_REASONS: Final = {
    "transfused": {"transfused"},
    "expired": {"reservation_expired"},
    "unit_discarded": {"expired", "manual_discard"},
}


def assert_violates(create: Callable[[], object], *constraints: str) -> None:
    """create() must fail on one of the named PostgreSQL constraints.

    Name every constraint the row violates: PostgreSQL reports only one of them. The test
    transaction stays usable afterwards.
    """
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        create()
    assert caught.value.__cause__.diag.constraint_name in constraints


def assert_invariants() -> None:
    """Invariants across units, reservations and events that PostgreSQL cannot express without
    triggers (plan section 3).

    For states the services produce: call it after service, concurrency and dataset tests, not
    after tests that build partial or invalid states on purpose.
    """
    violations = [*_unit_violations(), *_reservation_violations(), *_event_order_violations()]
    assert not violations, "Invariant violations:\n" + "\n".join(violations)


def _unit_violations() -> Iterator[str]:
    active = Counter(Reservation.objects.filter(status="active").values_list("unit_id", flat=True))
    latest = {event.unit_id: event for event in BloodUnitEvent.objects.chronological()}
    for unit_id, status in BloodUnit.objects.values_list("unit_id", "status"):
        expected_active = 1 if status == "reserved" else 0
        if active[unit_id] != expected_active:
            yield f"{unit_id} is {status} with {active[unit_id]} active reservations"
        event = latest.get(unit_id)
        if event is None:
            yield f"{unit_id} has no events"
        elif event.to_status != status:
            yield f"{unit_id} is {status} but its latest event leads to {event.to_status}"


def _reservation_violations() -> Iterator[str]:
    events = defaultdict(list)
    for event in BloodUnitEvent.objects.filter(reservation__isnull=False):
        events[event.reservation_id].append(event)
    for reservation in Reservation.objects.all():
        own = [event for event in events[reservation.pk] if event.unit_id == reservation.unit_id]
        opening = [event for event in own if event.reason in OPENING_REASONS]
        if not opening:
            yield f"reservation {reservation.pk} has no reserved or imported event"
        elif all(event.occurred_at != reservation.created_at for event in opening):
            yield f"reservation {reservation.pk} is not opened at its creation instant"
        if reservation.status == "active":
            continue
        closing = [event for event in own if event.reason in CLOSING_REASONS[reservation.status]]
        if not closing:
            yield f"reservation {reservation.pk} is {reservation.status} without its closing event"
        elif all(event.occurred_at != reservation.finished_at for event in closing):
            yield f"reservation {reservation.pk} is not closed at its finish instant"


def _event_order_violations() -> Iterator[str]:
    # In id (write) order on purpose: sorting by instant would hide an instant that goes back.
    previous = {}
    for event in BloodUnitEvent.objects.order_by("id"):
        before = previous.get(event.unit_id)
        if before is not None and event.occurred_at < before.occurred_at:
            yield (
                f"{event.unit_id}: event {event.pk} at {event.occurred_at.isoformat()} goes back "
                f"in time from event {before.pk} at {before.occurred_at.isoformat()}"
            )
        previous[event.unit_id] = event
