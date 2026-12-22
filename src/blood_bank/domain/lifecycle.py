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


# R2: available -> reserved -> transfused; available or reserved -> discarded (expired or
# withdrawn); an unused reservation returns the unit to available. Any other change is rejected.
ALLOWED_TRANSITIONS: Final = {
    UnitStatus.AVAILABLE: frozenset({UnitStatus.RESERVED, UnitStatus.DISCARDED}),
    UnitStatus.RESERVED: frozenset(
        {UnitStatus.TRANSFUSED, UnitStatus.AVAILABLE, UnitStatus.DISCARDED}
    ),
    UnitStatus.TRANSFUSED: frozenset(),
    UnitStatus.DISCARDED: frozenset(),
}


class TransitionReason(StrEnum):
    """Why a unit changed status, as recorded in its event log."""

    DONATION_REGISTERED = "donation_registered"
    IMPORTED = "imported"
    RESERVED = "reserved"
    RESERVATION_EXPIRED = "reservation_expired"
    TRANSFUSED = "transfused"
    EXPIRED = "expired"
    MANUAL_DISCARD = "manual_discard"


class InvalidTransitionError(Exception):
    """R2 does not allow the requested status change."""

    def __init__(self, current: UnitStatus, target: UnitStatus) -> None:
        super().__init__(f"A unit cannot change from {current} to {target}.")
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
