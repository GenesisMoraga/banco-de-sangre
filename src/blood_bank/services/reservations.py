"""Using and withdrawing units: transfuse a reservation, discard a unit by hand (R2, R5).

Both evaluate at the effective instant of one inventory transaction and persist the pending
expiries first. A rejection that follows from what the evaluation found is returned as the
result's rejection, never raised, so the expiries it recorded commit with it even inside an outer
atomic() (plan section 8). A missing row raises before anything is written; a technical error
rolls everything back.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from blood_bank.domain.lifecycle import (
    ReservationStatus,
    TransitionReason,
    UnitStatus,
)
from blood_bank.errors import BusinessRuleViolation, ErrorCode
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.inventory import (
    apply_expirations,
    inventory_transaction,
    transition_unit,
)


@dataclass(frozen=True)
class TransfusionResult:
    """The transfused reservation, or the reservation as found and why it was not transfused."""

    reservation: Reservation
    rejection: BusinessRuleViolation | None = None


@dataclass(frozen=True)
class DiscardResult:
    """The manual_discard event, or why the unit was not discarded."""

    event: BloodUnitEvent | None
    rejection: BusinessRuleViolation | None = None


def transfuse(reservation_id: int, now: Callable[[], datetime]) -> TransfusionResult:
    """R2: transfuse the unit of an active reservation.

    Only a reservation still active once the expiries are persisted is transfused, and its unit
    is then the reserved one: an old reservation never reaches a unit reserved again for another
    request. Otherwise the result's rejection says why, by the reservation's status:
    RESERVATION_EXPIRED (its hold is over), UNIT_EXPIRED (its unit was discarded as expired, R5)
    or RESERVATION_NOT_ACTIVE.
    """
    with inventory_transaction(now) as tx:
        if not Reservation.objects.filter(pk=reservation_id).exists():
            raise BusinessRuleViolation(
                ErrorCode.RESERVATION_NOT_FOUND,
                f"Reservation {reservation_id} does not exist.",
                {"reservation_id": reservation_id},
            )
        apply_expirations(tx)
        reservation = Reservation.objects.get(pk=reservation_id)
        if reservation.status == ReservationStatus.ACTIVE:
            event = transition_unit(
                tx,
                reservation.unit_id,
                UnitStatus.RESERVED,
                UnitStatus.TRANSFUSED,
                TransitionReason.TRANSFUSED,
            )
            return TransfusionResult(event.reservation)
        return TransfusionResult(reservation, _transfusion_rejection(reservation))


def _transfusion_rejection(reservation: Reservation) -> BusinessRuleViolation:
    if reservation.status == ReservationStatus.EXPIRED:
        code, why = ErrorCode.RESERVATION_EXPIRED, "its 24-hour hold is over"
    elif reservation.events.filter(reason=TransitionReason.EXPIRED).exists():
        code, why = ErrorCode.UNIT_EXPIRED, "its unit has expired"
    else:
        code, why = ErrorCode.RESERVATION_NOT_ACTIVE, f"it is {reservation.status}"
    return BusinessRuleViolation(
        code,
        f"Reservation {reservation.pk} cannot be transfused: {why}.",
        {"reservation_id": reservation.pk, "status": reservation.status},
    )


def discard_unit(unit_id: str, reason: str, now: Callable[[], datetime]) -> DiscardResult:
    """R2: withdraw an available or reserved unit by hand, with its reason as the event's note.

    A reserved unit's reservation closes as unit_discarded. The expiries come first (R5): a unit
    that has expired is recorded as discarded by its expiry, and like any unit already transfused
    or discarded it is not discarded again: the result's rejection is INVALID_STATE_TRANSITION.
    """
    if not reason.strip():
        raise ValueError("A manual discard needs a reason.")
    with inventory_transaction(now) as tx:
        if not BloodUnit.objects.filter(pk=unit_id).exists():
            raise BusinessRuleViolation(
                ErrorCode.UNIT_NOT_FOUND, f"Unit {unit_id} does not exist.", {"unit_id": unit_id}
            )
        apply_expirations(tx)
        status = UnitStatus(BloodUnit.objects.values_list("status", flat=True).get(pk=unit_id))
        if status in (UnitStatus.AVAILABLE, UnitStatus.RESERVED):
            event = transition_unit(
                tx,
                unit_id,
                status,
                UnitStatus.DISCARDED,
                TransitionReason.MANUAL_DISCARD,
                note=reason,
            )
            return DiscardResult(event)
        rejection = BusinessRuleViolation(
            ErrorCode.INVALID_STATE_TRANSITION,
            f"Unit {unit_id} is {status} and cannot be discarded.",
            {"unit_id": unit_id, "status": status},
        )
        return DiscardResult(None, rejection)
