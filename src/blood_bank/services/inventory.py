"""Inventory writes: the transaction protocol, the monotonic timeline, unit status transitions and
the expiries that must be persisted (plan sections 4, 5 and 7).

Every inventory write runs inside inventory_transaction() and receives its InventoryTransaction:
the effective instant, read after the lock, shared by the domain rules and every timestamp the
transaction writes. The lock is cooperative: it serializes the writers that follow this protocol.

One use case opens one inventory transaction, and every helper it calls receives that same tx: a
service never opens an inventory transaction inside another one, which would give one operation
two instants and two monotonic checks. Under an outer atomic() that is not an inventory transaction
(a test's) the writes still work, but they only commit if the outer transaction does. That is why
the services return business rejections as results instead of raising them: an exception escaping
the outer block would roll back the expiries the rejection must keep. Production callers (views,
commands) do not wrap the services in a transaction.
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Final

from django.db import OperationalError, connection, transaction
from django.db.models import Max, QuerySet

from blood_bank import clock
from blood_bank.domain.lifecycle import (
    EXPIRY_REASONS,
    RESERVATION_CLOSING_STATUS,
    ReservationStatus,
    TransitionReason,
    UnitStatus,
    effective_unit_status,
    ensure_effective_transition,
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
# SQLSTATE of the lock failures that leave nothing written and can be retried.
LOCK_NOT_AVAILABLE: Final = "55P03"
DEADLOCK_DETECTED: Final = "40P01"

logger = logging.getLogger(__name__)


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


class InventoryBusyError(Exception):
    """The inventory could not be locked in time, or PostgreSQL broke a deadlock. Everything was
    rolled back: the operation can be retried, with the same request_id for a request."""

    code = ErrorCode.INVENTORY_BUSY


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
    (a test) this is a savepoint: what it writes commits, and the lock, reentrant, is released,
    only when the outer transaction ends.

    A lock timeout or a deadlock, while locking or later, raises InventoryBusyError; it is caught
    outside atomic(), once everything is rolled back. Other database errors propagate unchanged.
    """
    try:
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
    except OperationalError as error:
        sqlstate = getattr(error.__cause__, "sqlstate", None)
        if sqlstate == DEADLOCK_DETECTED:
            # Writers that follow the protocol take the advisory lock first and cannot deadlock.
            logger.warning("Inventory transaction rolled back by a deadlock: %s", error)
        if sqlstate in (LOCK_NOT_AVAILABLE, DEADLOCK_DETECTED):
            raise InventoryBusyError("The inventory is busy; retry the operation.") from error
        raise


def ensure_monotonic(tx: InventoryTransaction) -> None:
    """Called before every timestamped write (event, reservation or request).

    tx must still be inside its block and a transaction (see _ensure_usable). The first call of
    a transaction checks that tx.at does not precede the latest recorded instant, so a
    transaction that writes nothing never fails here; equal instants are allowed. The instant is
    never adjusted: the clock must be fixed instead.
    """
    _ensure_usable(tx)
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


def _ensure_usable(tx: InventoryTransaction) -> None:
    if not tx._open:
        raise RuntimeError("An InventoryTransaction is used only inside the block that created it.")
    # Outside atomic() each write would commit on its own. This proves a transaction, not that it
    # holds the inventory lock: that is the protocol of inventory_transaction().
    if not connection.in_atomic_block:
        raise RuntimeError("Inventory writes run inside a transaction.")


def transition_unit(
    tx: InventoryTransaction,
    unit_id: str,
    from_status: UnitStatus,
    to_status: UnitStatus,
    reason: TransitionReason,
    *,
    request: BloodRequest | None = None,
    note: str = "",
) -> BloodUnitEvent:
    """The only way a stored unit changes status (R2), with its event, in tx.

    from_status is the status the caller read. Before any write, the change must apply at tx.at:
    the domain checks it against the unit's effective status (ensure_effective_transition), so a
    caller cannot reserve or transfuse an expired unit, transfuse an ended hold, release a
    current one or record an expiry that did not happen. Materializing the mandatory expiries
    first (apply_expirations) and answering the business outcome are the use case's job.

    Reserving opens a 24-hour reservation for request; leaving reserved closes the active
    reservation with the matching status. The UPDATEs are conditional on the status read. The
    event links both and takes tx.at, like the reservation, so a failure anywhere rolls the whole
    transition back. Its checks (InvalidTransitionError, InventoryStateError, ValueError) run
    before the first write.
    """
    _ensure_usable(tx)
    unit = BloodUnit.objects.filter(pk=unit_id).values("status", "expires_on").first()
    if unit is None or unit["status"] != from_status:
        raise InventoryStateError(f"Unit {unit_id} is not stored as {from_status}.")
    held = None
    if from_status == UnitStatus.RESERVED:
        held = Reservation.objects.filter(unit_id=unit_id, status=ReservationStatus.ACTIVE).first()
        if held is None:
            raise InventoryStateError(f"Reserved unit {unit_id} has no active reservation.")
    effective = effective_unit_status(
        from_status,
        unit["expires_on"],
        held.expires_at if held else None,
        at=tx.at,
        today=tx.today,
    )
    ensure_effective_transition(from_status, to_status, reason, effective)
    if (to_status == UnitStatus.RESERVED) != (request is not None):
        raise ValueError("A transition takes a request when it reserves the unit, and only then.")

    ensure_monotonic(tx)
    if BloodUnit.objects.filter(pk=unit_id, status=from_status).update(status=to_status) != 1:
        raise InventoryStateError(f"Unit {unit_id} is not stored as {from_status}.")
    reservation = None
    if held is not None:
        reservation = _close_reservation(tx, held, RESERVATION_CLOSING_STATUS[to_status])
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
        note=note,
    )


def _close_reservation(
    tx: InventoryTransaction, reservation: Reservation, status: ReservationStatus
) -> Reservation:
    """Close an active reservation at tx.at; the instance returned matches the stored row."""
    closed = Reservation.objects.filter(pk=reservation.pk, status=ReservationStatus.ACTIVE).update(
        status=status, finished_at=tx.at
    )
    if closed != 1:
        raise InventoryStateError(f"Reservation {reservation.pk} is no longer active.")
    reservation.status = status
    reservation.finished_at = tx.at
    return reservation


def apply_expirations(tx: InventoryTransaction) -> list[BloodUnitEvent]:
    """Persist the expiries the effective status applies at tx.at (R5, then R2), unit by unit.

    An expired unit is discarded, reserved or not, and its reservation closes as unit_discarded;
    a reservation whose 24 hours are over (expires_at <= tx.at) returns its unit to available.
    Both are recorded at tx.at, the processing instant. Running it again writes nothing.
    """
    events = []
    for unit in live_units().order_by("unit_id"):
        status = UnitStatus(unit.status)
        effective = effective_status(unit, at=tx.at, today=tx.today)
        if effective != status:
            reason = EXPIRY_REASONS[effective]
            events.append(transition_unit(tx, unit.unit_id, status, effective, reason))
    return events


def run_expirations(now: Callable[[], datetime]) -> list[BloodUnitEvent]:
    """The maintenance use case: persist the expiries due at the effective instant.

    Correctness never depends on it: every write persists the due expiries first and every read
    applies them; this only makes the stored statuses converge.
    """
    with inventory_transaction(now) as tx:
        return apply_expirations(tx)


def live_units() -> QuerySet[BloodUnit]:
    """The units an expiry can still change (available or reserved), with their hold end."""
    return BloodUnit.objects.filter(
        status__in=[UnitStatus.AVAILABLE, UnitStatus.RESERVED]
    ).with_hold_end()


def effective_status(unit: BloodUnit, *, at: datetime, today: date) -> UnitStatus:
    """The domain's effective status of a unit read with_hold_end(), at at (today its date)."""
    return effective_unit_status(
        UnitStatus(unit.status), unit.expires_on, unit.hold_ends_at, at=at, today=today
    )
