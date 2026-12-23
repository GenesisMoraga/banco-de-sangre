"""Registering a donated unit (R1, R5, R8's last donation)."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from django.db.models import Value
from django.db.models.functions import Greatest

from blood_bank.domain.blood import BloodGroup, Component, expiration_date
from blood_bank.domain.lifecycle import TransitionReason, UnitStatus
from blood_bank.errors import BusinessRuleViolation, ErrorCode
from blood_bank.models import ID_LENGTH, BloodUnit, BloodUnitEvent, Donor
from blood_bank.services.inventory import (
    InventoryTransaction,
    apply_expirations,
    ensure_monotonic,
    inventory_transaction,
)


@dataclass(frozen=True)
class DonationInput:
    """A donated unit, as the API delivers it: unit_id is the bag's label."""

    unit_id: str
    blood_group: BloodGroup
    component: Component
    collected_on: date
    donor_id: str | None = None

    def __post_init__(self) -> None:
        if not self.unit_id.strip() or len(self.unit_id) > ID_LENGTH:
            raise ValueError(f"A unit_id has 1 to {ID_LENGTH} characters.")
        if self.blood_group not in BloodGroup:
            raise ValueError(f"Unknown blood group {self.blood_group!r}.")
        if self.component not in Component:
            raise ValueError(f"Unknown component {self.component!r}.")


def register_donation(donation: DonationInput, now: Callable[[], datetime]) -> BloodUnit:
    """Register a donated unit at the effective instant; returns it with its stored status.

    The unit expires as R1 says, from its collection date, and is registered available with its
    donation_registered event. A unit already expired (a historical donation, R5) is discarded in
    the same transaction, by the expiry processing that every write runs, with its expired event
    at the same instant: it is never available outside the transaction. The donor's last
    donation moves forward only (#35). A collection date after the local date of the effective
    instant, a repeated unit_id or a donor that is unknown or of another group raises before
    anything is written.
    """
    with inventory_transaction(now) as tx:
        _validate(tx, donation)
        ensure_monotonic(tx)
        unit = BloodUnit.objects.create(
            unit_id=donation.unit_id,
            blood_group=donation.blood_group,
            component=donation.component,
            collected_on=donation.collected_on,
            expires_on=expiration_date(Component(donation.component), donation.collected_on),
            status=UnitStatus.AVAILABLE,
            donor_id=donation.donor_id,
            created_at=tx.at,
        )
        BloodUnitEvent.objects.create(
            unit=unit,
            from_status=None,
            to_status=UnitStatus.AVAILABLE,
            reason=TransitionReason.DONATION_REGISTERED,
            occurred_at=tx.at,
        )
        if donation.donor_id is not None:
            Donor.objects.filter(pk=donation.donor_id).update(
                last_donation_on=Greatest("last_donation_on", Value(donation.collected_on))
            )
        apply_expirations(tx)
        unit.refresh_from_db(fields=["status"])
        return unit


def _validate(tx: InventoryTransaction, donation: DonationInput) -> None:
    if donation.collected_on > tx.today:
        raise BusinessRuleViolation(
            ErrorCode.COLLECTION_DATE_IN_FUTURE,
            f"The collection date {donation.collected_on} is after today, {tx.today}.",
            {"collected_on": donation.collected_on.isoformat(), "today": tx.today.isoformat()},
        )
    # Under the inventory lock, so no other writer can register the same unit_id meanwhile.
    if BloodUnit.objects.filter(pk=donation.unit_id).exists():
        raise BusinessRuleViolation(
            ErrorCode.DUPLICATE_UNIT_ID,
            f"Unit {donation.unit_id} is already registered.",
            {"unit_id": donation.unit_id},
        )
    if donation.donor_id is None:
        return
    # The foreign key is deferred: an unknown donor would only fail at commit.
    donors = Donor.objects.filter(pk=donation.donor_id)
    donor_group = donors.values_list("blood_group", flat=True).first()
    if donor_group is None:
        raise BusinessRuleViolation(
            ErrorCode.UNKNOWN_DONOR,
            f"Donor {donation.donor_id} does not exist.",
            {"donor_id": donation.donor_id},
        )
    if donor_group != donation.blood_group:
        raise BusinessRuleViolation(
            ErrorCode.DONOR_BLOOD_GROUP_MISMATCH,
            f"Donor {donation.donor_id} is {donor_group}, not {donation.blood_group}.",
            {"donor_id": donation.donor_id, "donor_blood_group": donor_group},
        )
