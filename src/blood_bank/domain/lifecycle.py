"""R2: unit statuses, allowed transitions and effective statuses."""

from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Final

from blood_bank.domain.blood import is_expired


class UnitStatus(StrEnum):
    AVAILABLE = "available"
    RESERVED = "reserved"
    TRANSFUSED = "transfused"
    DISCARDED = "discarded"


class ReservationStatus(StrEnum):
    ACTIVE = "active"
    TRANSFUSED = "transfused"
    EXPIRED = "expired"
    UNIT_DISCARDED = "unit_discarded"


class TransitionReason(StrEnum):
    """Why a unit changed status, as recorded in its event log."""

    DONATION_REGISTERED = "donation_registered"
    IMPORTED = "imported"
    RESERVED = "reserved"
    RESERVATION_EXPIRED = "reservation_expired"
    TRANSFUSED = "transfused"
    EXPIRED = "expired"
    MANUAL_DISCARD = "manual_discard"


# R2: each change of a stored unit's status and the reasons that may cause it: available ->
# reserved -> transfused; available or reserved -> discarded (expired or withdrawn); an unused
# reservation returns the unit to available. Creating a unit (donation_registered, imported) is
# not a change: its event has no previous status.
TRANSITION_REASONS: Final = {
    (UnitStatus.AVAILABLE, UnitStatus.RESERVED): frozenset({TransitionReason.RESERVED}),
    (UnitStatus.RESERVED, UnitStatus.TRANSFUSED): frozenset({TransitionReason.TRANSFUSED}),
    (UnitStatus.RESERVED, UnitStatus.AVAILABLE): frozenset({TransitionReason.RESERVATION_EXPIRED}),
    (UnitStatus.AVAILABLE, UnitStatus.DISCARDED): frozenset(
        {TransitionReason.EXPIRED, TransitionReason.MANUAL_DISCARD}
    ),
    (UnitStatus.RESERVED, UnitStatus.DISCARDED): frozenset(
        {TransitionReason.EXPIRED, TransitionReason.MANUAL_DISCARD}
    ),
}
# Derived from TRANSITION_REASONS: any other change is rejected.
ALLOWED_TRANSITIONS: Final = {
    status: frozenset(target for current, target in TRANSITION_REASONS if current == status)
    for status in UnitStatus
}

# The reason recorded for each change an expiry causes: R5 discards the unit, R2 ends its hold.
EXPIRY_REASONS: Final = {
    UnitStatus.DISCARDED: TransitionReason.EXPIRED,
    UnitStatus.AVAILABLE: TransitionReason.RESERVATION_EXPIRED,
}


class InvalidTransitionError(Exception):
    """R2 does not allow the requested status change."""

    def __init__(self, current: UnitStatus, target: UnitStatus, detail: str = "") -> None:
        why = f": {detail}" if detail else ""
        super().__init__(f"A unit cannot change from {current} to {target}{why}.")
        self.current = current
        self.target = target


def ensure_transition(current: UnitStatus, target: UnitStatus) -> None:
    """Raise InvalidTransitionError unless R2 allows changing current into target."""
    if target not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransitionError(current, target)


# R2: the status an active reservation closes with when its unit leaves reserved.
RESERVATION_CLOSING_STATUS: Final = {
    UnitStatus.TRANSFUSED: ReservationStatus.TRANSFUSED,
    UnitStatus.AVAILABLE: ReservationStatus.EXPIRED,
    UnitStatus.DISCARDED: ReservationStatus.UNIT_DISCARDED,
}


def ensure_effective_transition(
    current: UnitStatus, target: UnitStatus, reason: TransitionReason, effective: UnitStatus
) -> None:
    """R2 and R5 for changing a stored unit at an instant; effective is its effective status
    then (effective_unit_status), with the expiries that are not persisted yet.

    The change must be allowed for this reason. An expiry reason records a change the effective
    status already applies, so target must be that status: R5 wins over R2 because the effective
    status applies it. Any other reason acts on a unit with no pending expiry, whose stored status
    is still its effective one: an expired unit is never reserved, transfused or withdrawn (its
    expiry is recorded instead), and a reservation whose hold ended is never transfused.
    """
    ensure_transition(current, target)
    if reason not in TRANSITION_REASONS[current, target]:
        raise InvalidTransitionError(current, target, f"{reason} does not cause it")
    expected = target if reason in EXPIRY_REASONS.values() else current
    if effective != expected:
        raise InvalidTransitionError(current, target, f"the unit is effectively {effective}")


# R2: a reservation not used within 24 hours of elapsed time returns the unit to available.
RESERVATION_HOLD: Final = timedelta(hours=24)


def reservation_expires_at(reserved_at: datetime) -> datetime:
    """The UTC instant a reservation made at reserved_at (timezone-aware) expires."""
    # In UTC: adding hours to a local time would follow the wall clock across a DST change.
    return _utc(reserved_at) + RESERVATION_HOLD


def effective_unit_status(
    status: UnitStatus,
    expires_on: date,
    reservation_expires_at: datetime | None,
    *,
    at: datetime,
    today: date,
) -> UnitStatus:
    """The status of a unit at an instant, applying expiries that are not persisted yet.

    today must be the local date of at; callers take both from the same reference instant.
    reservation_expires_at belongs to the unit's active reservation and is required when the
    unit is reserved.
    """
    if status == UnitStatus.AVAILABLE:
        return UnitStatus.DISCARDED if is_expired(expires_on, today) else status
    if status != UnitStatus.RESERVED:
        return status
    if reservation_expires_at is None:
        raise ValueError("A reserved unit needs the expiry of its active reservation.")
    # Evaluated first, so invalid input fails whatever the unit's expiry date is.
    hold_is_over = _hold_is_over(reservation_expires_at, at)
    # R5 before R2: an expired unit is discarded even if its reservation has also expired.
    if is_expired(expires_on, today):
        return UnitStatus.DISCARDED
    return UnitStatus.AVAILABLE if hold_is_over else status


def effective_reservation_status(
    status: ReservationStatus,
    unit_expires_on: date,
    expires_at: datetime,
    *,
    at: datetime,
    today: date,
) -> ReservationStatus:
    """The status of a reservation at an instant; today must be the local date of at."""
    if status != ReservationStatus.ACTIVE:
        return status
    hold_is_over = _hold_is_over(expires_at, at)
    if is_expired(unit_expires_on, today):
        return ReservationStatus.UNIT_DISCARDED
    return ReservationStatus.EXPIRED if hold_is_over else status


def _hold_is_over(expires_at: datetime, at: datetime) -> bool:
    # Datetimes sharing a tzinfo compare by wall clock and ignore fold: compare UTC instants.
    return _utc(at) >= _utc(expires_at)


def _utc(instant: datetime) -> datetime:
    # astimezone() would read a naive datetime in the system time zone.
    if instant.utcoffset() is None:
        raise ValueError(f"Instants must be timezone-aware, got {instant.isoformat()}.")
    return instant.astimezone(UTC)
