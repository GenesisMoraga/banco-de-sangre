"""Assertions about database integrity, shared by integration and acceptance tests."""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from typing import Final
from zoneinfo import ZoneInfo

import pytest
from django.db import IntegrityError, transaction

from blood_bank.models import (
    BloodRequest,
    BloodUnit,
    BloodUnitEvent,
    Donor,
    HealthcareFacility,
    Reservation,
)

# The event that opens a reservation, by its origin.
OPENING_REASON: Final = {"request": "reserved", "legacy_import": "imported"}
CLOSING_REASONS: Final = {
    "transfused": {"transfused"},
    "expired": {"reservation_expired"},
    "unit_discarded": {"expired", "manual_discard"},
}
# Each change of a unit's status with the reasons that cause it (R2), written out here rather than
# taken from the domain, so the check stays independent. None is the status before creation.
EVENT_REASONS: Final = {
    (None, "available"): {"donation_registered", "imported"},
    (None, "reserved"): {"imported"},
    (None, "transfused"): {"imported"},
    (None, "discarded"): {"imported"},
    ("available", "reserved"): {"reserved"},
    ("reserved", "transfused"): {"transfused"},
    ("reserved", "available"): {"reservation_expired"},
    ("available", "discarded"): {"expired", "manual_discard"},
    ("reserved", "discarded"): {"expired", "manual_discard"},
}
# Unit expiry uses the local date (R5).
LOCAL_ZONE: Final = ZoneInfo("America/Santiago")


def assert_violates(create: Callable[[], object], *constraints: str) -> None:
    """create() must fail on one of the named PostgreSQL constraints.

    Name every constraint the row violates: PostgreSQL reports only one of them. The test
    transaction stays usable afterwards.
    """
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        create()
    assert caught.value.__cause__.diag.constraint_name in constraints


def stored_rows() -> dict[str, list[dict]]:
    """Every stored row, to prove an operation wrote nothing or rolled back completely."""
    models = (Donor, HealthcareFacility, BloodUnit, BloodRequest, Reservation, BloodUnitEvent)
    return {model.__name__: list(model.objects.order_by("pk").values()) for model in models}


def assert_invariants() -> None:
    """Invariants across units, reservations and events that PostgreSQL cannot express without
    triggers (plan section 3).

    For states the services produce: call it after service, concurrency and dataset tests, not
    after tests that build partial or invalid states on purpose.
    """
    violations = [
        *_unit_violations(),
        *_request_violations(),
        *_reservation_violations(),
        *_history_violations(),
        *_reason_violations(),
        *_event_order_violations(),
    ]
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


def _request_violations() -> Iterator[str]:
    """A request keeps every reservation it made, active or closed: a rejected one has none."""
    made = Counter(
        Reservation.objects.filter(request__isnull=False).values_list("request_id", flat=True)
    )
    for request_id, reserved in BloodRequest.objects.values_list("request_id", "reserved_quantity"):
        if made[request_id] != reserved:
            yield f"request {request_id} reserved {reserved} units, but has {made[request_id]}"


def _reservation_violations() -> Iterator[str]:
    events = defaultdict(list)
    for event in BloodUnitEvent.objects.filter(reservation__isnull=False):
        events[event.reservation_id].append(event)
    for reservation in Reservation.objects.all():
        own = []
        for event in events[reservation.pk]:
            if event.unit_id != reservation.unit_id:
                yield (
                    f"event {event.pk} of reservation {reservation.pk} is about unit "
                    f"{event.unit_id}, not {reservation.unit_id}"
                )
                continue
            # The request is optional on an event, but when present it is the reservation's.
            if event.request_id is not None and event.request_id != reservation.request_id:
                yield (
                    f"event {event.pk} of reservation {reservation.pk} refers to request "
                    f"{event.request_id}, not {reservation.request_id}"
                )
            own.append(event)
        yield from _opening_violations(reservation, own)
        if reservation.status == "active":
            continue
        closing = [event for event in own if event.reason in CLOSING_REASONS[reservation.status]]
        if not closing:
            yield f"reservation {reservation.pk} is {reservation.status} without its closing event"
        elif all(event.occurred_at != reservation.finished_at for event in closing):
            yield f"reservation {reservation.pk} is not closed at its finish instant"


def _opening_violations(reservation: Reservation, events: list) -> Iterator[str]:
    expected = OPENING_REASON[reservation.origin]
    for event in events:
        if event.reason in OPENING_REASON.values() and event.reason != expected:
            yield (
                f"reservation {reservation.pk} of origin {reservation.origin} is opened by "
                f"event {event.pk} ({event.reason})"
            )
    opening = [event for event in events if event.reason == expected]
    if not opening:
        yield f"reservation {reservation.pk} has no {expected} event"
    elif all(event.occurred_at != reservation.created_at for event in opening):
        yield f"reservation {reservation.pk} is not opened at its creation instant"


def _history_violations() -> Iterator[str]:
    """In the canonical order, each event starts where the previous one left its unit."""
    previous = {}
    for event in BloodUnitEvent.objects.chronological():
        before = previous.get(event.unit_id)
        expected = None if before is None else before.to_status
        if event.from_status != expected:
            where = (
                "it is the first event"
                if before is None
                else f"the previous event leads to {before.to_status}"
            )
            yield f"{event.unit_id}: event {event.pk} starts from {event.from_status}, but {where}"
        previous[event.unit_id] = event


def _reason_violations() -> Iterator[str]:
    """Each event has a reason that causes its change, at an instant when it applies (R2, R5)."""
    for event in BloodUnitEvent.objects.select_related("unit", "reservation"):
        if event.reason not in EVENT_REASONS.get((event.from_status, event.to_status), ()):
            yield (
                f"event {event.pk}: {event.reason} does not change a unit from "
                f"{event.from_status} to {event.to_status}"
            )
        # A creation records the status the unit has, expired or not.
        elif event.from_status is not None and (problem := _timing_violation(event)):
            yield f"event {event.pk} ({event.reason}): {problem}"


def _timing_violation(event: BloodUnitEvent) -> str | None:
    # An expired unit is discarded, whatever its hold (R5 takes precedence).
    expired = event.occurred_at.astimezone(LOCAL_ZONE).date() >= event.unit.expires_on
    if event.reason == "expired":
        return None if expired else "the unit has not expired"
    if expired:
        return "the unit had expired"
    if event.from_status != "reserved" or event.reservation is None:
        return None
    # Only the hold's end releases it; a transfusion or a manual discard needs it current (R2).
    over = event.occurred_at >= event.reservation.expires_at
    if over != (event.reason == "reservation_expired"):
        return "the hold is over" if over else "the hold is not over"
    return None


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
