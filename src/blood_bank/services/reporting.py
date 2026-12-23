"""Reads at an instant (plan section 6): effective statuses, never a write.

Nothing here takes the inventory lock, runs the monotonic guard or persists an expiry: each read
applies the due expiries in memory with the domain's effective statuses, so it is right whether
or not the maintenance has run. A read of several statements runs in one snapshot (_snapshot).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from django.db import connection, transaction

from blood_bank import clock
from blood_bank.domain.lifecycle import ReservationStatus, UnitStatus
from blood_bank.models import BloodRequest, BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.allocation import effective_reservations
from blood_bank.services.inventory import effective_status


@dataclass(frozen=True)
class UnitView:
    unit: BloodUnit
    # The effective status at the instant of the read.
    status: UnitStatus
    # The persisted history, in the canonical order (occurred_at, id).
    events: tuple[BloodUnitEvent, ...]


@dataclass(frozen=True)
class RequestView:
    """A stored request, its original outcome unchanged, and its reservations at `at`."""

    request: BloodRequest
    at: datetime
    # In priority order, each with its effective status at `at`.
    reservations: tuple[tuple[Reservation, ReservationStatus], ...]


@contextmanager
def _snapshot() -> Iterator[None]:
    """One read-only view of the database for the statements of a read (D5).

    In READ COMMITTED each statement sees the latest commits, so a write committed between two
    statements would mix two states that never existed together. REPEATABLE READ makes every
    statement see the database as of the first one; READ ONLY makes PostgreSQL refuse a write.
    Only the outermost transaction can set them: inside an outer atomic() (a test's) the read
    runs in that transaction, with its isolation, so callers must not wrap reads in one.
    """
    if connection.in_atomic_block:
        yield
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield


def unit_view(unit_id: str, at: datetime) -> UnitView | None:
    """A unit with its effective status at at and its history; None if it does not exist."""
    with _snapshot():
        unit = BloodUnit.objects.with_hold_end().filter(pk=unit_id).first()
        if unit is None:
            return None
        status = effective_status(unit, at=at, today=clock.local_date(at))
        return UnitView(unit=unit, status=status, events=tuple(unit.events.chronological()))


def request_view(request_id: str, at: datetime) -> RequestView | None:
    """A stored request as allocate() answered it, read at at; None if it does not exist."""
    with _snapshot():
        stored = BloodRequest.objects.filter(pk=request_id).first()
        if stored is None:
            return None
        reservations = effective_reservations(stored, at=at, today=clock.local_date(at))
        return RequestView(request=stored, at=at, reservations=reservations)
