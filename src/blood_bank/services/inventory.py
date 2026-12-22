"""Inventory writes: the transaction protocol, the monotonic timeline, unit status transitions and
the expiries that must be persisted (plan sections 4, 5 and 7).

Every inventory write runs inside inventory_transaction() and receives its InventoryTransaction:
the effective instant, read after the lock, shared by the domain rules and every timestamp the
transaction writes. The lock is cooperative: it serializes the writers that follow this protocol.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Final

from django.db import connection, transaction
from django.db.models import Max

from blood_bank import clock
from blood_bank.domain.lifecycle import (
    RESERVATION_CLOSING_STATUS,
    ReservationStatus,
    TransitionReason,
    UnitStatus,
    effective_unit_status,
    ensure_transition,
    reservation_expires_at,
)
from blood_bank.errors import ErrorCode
from blood_bank.models import (
    BloodRequest,
    BloodUnit,
    BloodUnitEvent,
    Reservation,
    ReservationOrigin,
)

# The global transactional advisory lock of inventory writes; the initialization lock of bootstrap
# uses another key.
INVENTORY_LOCK_KEY: Final = 1_002
LOCK_TIMEOUT: Final = "5s"


# The reason recorded for each status an expiry leads to: the unit's own (R5) or its hold's (R2).
_EXPIRY_REASON: Final = {
    UnitStatus.DISCARDED: TransitionReason.EXPIRED,
    UnitStatus.AVAILABLE: TransitionReason.RESERVATION_EXPIRED,
}


class ClockRegressionError(Exception):
    """The effective instant precedes the latest recorded one: the clock went back."""

    code = ErrorCode.CLOCK_REGRESSION

    def __init__(self, at: datetime, latest: datetime) -> None:
        super().__init__(
            f"The effective instant {at.isoformat()} precedes the latest recorded instant "
            f"{latest.isoformat()}."
        )
        self.at = at
        self.latest = latest


class InventoryStateError(Exception):
    """A conditional write did not find the row in the state its caller read: a writer outside
    the protocol or a bug. A technical error: the whole transaction rolls back."""


@dataclass(eq=False)
class InventoryTransaction:
    """The effective instant of one inventory transaction, valid only inside its with block."""

    at: datetime
    today: date
    _open: bool = field(default=True, init=False, repr=False)
    _timeline_checked: bool = field(default=False, init=False, repr=False)


@contextmanager
def inventory_transaction(now: Callable[[], datetime]) -> Iterator[InventoryTransaction]:
    """Open an inventory transaction: atomic(), a lock timeout local to the transaction, the
    inventory advisory lock, and only then the effective instant at = now().

    READ COMMITTED, the default. Commit or rollback releases the lock. Inside an outer atomic()
    (a test) this is a savepoint and the lock, reentrant, lasts until the outer transaction ends.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [LOCK_TIMEOUT])
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [INVENTORY_LOCK_KEY])
        at = now()
        # Also rejects an instant without a timezone, before anything is written.
        tx = InventoryTransaction(at=at, today=clock.local_date(at))
        try:
            yield tx
        finally:
            tx._open = False


def ensure_monotonic(tx: InventoryTransaction) -> None:
    """Called before every timestamped write (event, reservation or request).

    tx must still be inside its block. The first call of a transaction checks that tx.at does not
    precede the latest recorded instant, so a transaction that writes nothing never fails here;
    equal instants are allowed. The instant is never adjusted: the clock must be fixed instead.
    """
    if not tx._open:
        raise RuntimeError("An InventoryTransaction is used only inside the block that created it.")
    if tx._timeline_checked:
        return
    # Reservation instants equal those of their events, so events and requests cover them all.
    recorded = (
        BloodUnitEvent.objects.aggregate(latest=Max("occurred_at"))["latest"],
        BloodRequest.objects.aggregate(latest=Max("processed_at"))["latest"],
    )
    latest = max((instant for instant in recorded if instant is not None), default=None)
    if latest is not None and tx.at < latest:
        raise ClockRegressionError(tx.at, latest)
    tx._timeline_checked = True


def transition_unit(
    tx: InventoryTransaction,
    unit_id: str,
    from_status: UnitStatus,
    to_status: UnitStatus,
    reason: TransitionReason,
    *,
    request: BloodRequest | None = None,
) -> BloodUnitEvent:
    """The only way a stored unit changes status (R2), with its event, in tx.

    from_status is the status the caller read: the UPDATE applies only if the unit still has it.
    Reserving opens a 24-hour reservation for request; leaving reserved closes the active
    reservation with the matching status. The event links both and takes tx.at, like the
    reservation, so a failure anywhere rolls the whole transition back.
    """
    ensure_transition(from_status, to_status)
    if (to_status == UnitStatus.RESERVED) != (request is not None):
        raise ValueError("A transition takes a request when it reserves the unit, and only then.")
    ensure_monotonic(tx)
    if BloodUnit.objects.filter(pk=unit_id, status=from_status).update(status=to_status) != 1:
        raise InventoryStateError(f"Unit {unit_id} is not stored as {from_status}.")
    reservation = None
    if from_status == UnitStatus.RESERVED:
        reservation = _close_reservation(tx, unit_id, RESERVATION_CLOSING_STATUS[to_status])
        request_id = reservation.request_id
    elif to_status == UnitStatus.RESERVED:
        reservation = Reservation.objects.create(
            unit_id=unit_id,
            request=request,
            origin=ReservationOrigin.REQUEST,
            status=ReservationStatus.ACTIVE,
            created_at=tx.at,
            expires_at=reservation_expires_at(tx.at),
        )
        request_id = request.pk
    else:
        request_id = None
    return BloodUnitEvent.objects.create(
        unit_id=unit_id,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        reservation=reservation,
        request_id=request_id,
        occurred_at=tx.at,
    )


def _close_reservation(
    tx: InventoryTransaction, unit_id: str, status: ReservationStatus
) -> Reservation:
    reservation = Reservation.objects.filter(
        unit_id=unit_id, status=ReservationStatus.ACTIVE
    ).first()
    closed = (
        reservation is not None
        and Reservation.objects.filter(pk=reservation.pk, status=ReservationStatus.ACTIVE).update(
            status=status, finished_at=tx.at
        )
        == 1
    )
    if not closed:
        raise InventoryStateError(f"Reserved unit {unit_id} has no active reservation.")
    return reservation


def apply_expirations(tx: InventoryTransaction) -> list[BloodUnitEvent]:
    """Persist the expiries the effective status applies at tx.at (R5, then R2), unit by unit.

    An expired unit is discarded, reserved or not, and its reservation closes as unit_discarded;
    a reservation whose 24 hours are over (expires_at <= tx.at) returns its unit to available.
    Both are recorded at tx.at, the processing instant. Running it again writes nothing.
    """
    hold_ends = dict(
        Reservation.objects.filter(status=ReservationStatus.ACTIVE).values_list(
            "unit_id", "expires_at"
        )
    )
    live = (
        BloodUnit.objects.filter(status__in=[UnitStatus.AVAILABLE, UnitStatus.RESERVED])
        .order_by("unit_id")
        .values_list("unit_id", "status", "expires_on")
    )
    events = []
    for unit_id, stored, expires_on in live:
        status = UnitStatus(stored)
        effective = effective_unit_status(
            status, expires_on, hold_ends.get(unit_id), at=tx.at, today=tx.today
        )
        if effective != status:
            reason = _EXPIRY_REASON[effective]
            events.append(transition_unit(tx, unit_id, status, effective, reason))
    return events
