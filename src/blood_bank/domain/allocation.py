"""R4: which red cell units a request reserves, in order of preference."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import IntEnum, StrEnum

from blood_bank.domain.blood import BloodGroup, compatible_donor_groups, is_expired


class PriorityTier(IntEnum):
    """R4: lower tiers are used first."""

    IDENTICAL = 1
    COMPATIBLE = 2
    O_NEGATIVE = 3


def priority_tier(donor: BloodGroup, recipient: BloodGroup) -> PriorityTier | None:
    """R4 tier of a donor group for a recipient, or None if it is not compatible (R3)."""
    if donor not in compatible_donor_groups(recipient):
        return None
    if donor == recipient:
        return PriorityTier.IDENTICAL
    if donor == BloodGroup.O_NEG:
        return PriorityTier.O_NEGATIVE
    return PriorityTier.COMPATIBLE


@dataclass(frozen=True)
class CandidateUnit:
    """An available red cell unit that a request could reserve.

    unit_id identifies one physical unit: two candidates never share it.
    """

    unit_id: str
    blood_group: BloodGroup
    expires_on: date


class AllocationOutcome(StrEnum):
    FULFILLED = "fulfilled"
    # Recorded only when a request allows it; select_units() still allocates all or nothing.
    PARTIALLY_FULFILLED = "partially_fulfilled"
    REJECTED = "rejected"


class RejectionReason(StrEnum):
    NO_COMPATIBLE_UNITS = "no_compatible_units"
    INSUFFICIENT_COMPATIBLE_UNITS = "insufficient_compatible_units"


@dataclass(frozen=True)
class Allocation:
    """The units to reserve, in priority order, or why the request is rejected."""

    outcome: AllocationOutcome
    units: tuple[CandidateUnit, ...]
    available_compatible_units: int
    rejection_reason: RejectionReason | None = None


def select_units(
    recipient: BloodGroup, candidates: Iterable[CandidateUnit], quantity: int, today: date
) -> Allocation:
    """R4 selection, all or nothing, among available red cell units on a local date.

    Incompatible (R3) and expired (R5) candidates are never selected. Units are taken by priority
    tier, then earliest expiry, then unit_id. Fewer usable units than requested reserve none.

    Preconditions, guaranteed by the caller and not checked here: every candidate is an available
    red cell unit, and each one is a different physical unit with its own unit_id (duplicates
    would be counted twice, never merged). quantity is a positive integer; less than 1 raises
    ValueError.
    """
    if quantity < 1:
        raise ValueError("A request needs at least one unit.")
    usable = sorted(
        (
            unit
            for unit in candidates
            if priority_tier(unit.blood_group, recipient) is not None
            and not is_expired(unit.expires_on, today)
        ),
        key=lambda unit: (
            priority_tier(unit.blood_group, recipient),
            unit.expires_on,
            unit.unit_id,
        ),
    )
    available = len(usable)
    if available == 0:
        reason = RejectionReason.NO_COMPATIBLE_UNITS
    elif available < quantity:
        reason = RejectionReason.INSUFFICIENT_COMPATIBLE_UNITS
    else:
        return Allocation(
            outcome=AllocationOutcome.FULFILLED,
            units=tuple(usable[:quantity]),
            available_compatible_units=available,
        )
    return Allocation(
        outcome=AllocationOutcome.REJECTED,
        units=(),
        available_compatible_units=available,
        rejection_reason=reason,
    )
