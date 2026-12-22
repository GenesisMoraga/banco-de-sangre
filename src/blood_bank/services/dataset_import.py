"""The initial inventory from the dataset (plan sections 1 and 4): the import creates what the
database lacks and never changes a stored row, so running it again is harmless.
"""

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime

from django.db import models

from blood_bank.domain.blood import expiration_date
from blood_bank.domain.lifecycle import (
    ReservationStatus,
    TransitionReason,
    UnitStatus,
    reservation_expires_at,
)
from blood_bank.integrations.dataset import Dataset
from blood_bank.models import (
    BloodUnit,
    BloodUnitEvent,
    Donor,
    HealthcareFacility,
    Reservation,
    ReservationOrigin,
)
from blood_bank.services.inventory import ensure_monotonic, inventory_transaction


@dataclass(frozen=True)
class ImportSummary:
    """The rows one import created."""

    donors: int
    facilities: int
    units: int
    reservations: int
    events: int


class ImportConflictError(Exception):
    """A dataset record contradicts the stored row with the same key."""


def import_dataset(dataset: Dataset, now: Callable[[], datetime]) -> ImportSummary:
    """Create the donors, facilities and units the database lacks, in one inventory transaction.

    Each new unit gets its imported event and, if the file lists it as reserved, a legacy
    reservation; both take the import instant, the transaction's effective instant. Stored rows
    keep every later change: status, reservations, events and timestamps. Donors and facilities
    carry no instant: only new units pass the monotonic guard, so an import that creates no unit
    never fails it.
    """
    with inventory_transaction(now) as tx:
        at = tx.at
        hold_ends_at = reservation_expires_at(at)
        # A stored row must agree on what the system never changes after creating it.
        donors = _missing(Donor, dataset.donors, "donor_id", ("blood_group",))
        facilities = _missing(
            HealthcareFacility,
            dataset.facilities,
            "deis_code",
            ("name", "region_code", "commune_code", "health_service_code"),
        )
        units = _missing(
            BloodUnit, dataset.units, "unit_id", ("blood_group", "component", "collected_on")
        )

        if units:
            ensure_monotonic(tx)
        Donor.objects.bulk_create(Donor(**asdict(donor)) for donor in donors)
        HealthcareFacility.objects.bulk_create(
            HealthcareFacility(**asdict(facility)) for facility in facilities
        )
        # The file has no donor of each unit, so none is linked.
        BloodUnit.objects.bulk_create(
            BloodUnit(
                **asdict(unit),
                expires_on=expiration_date(unit.component, unit.collected_on),
                created_at=at,
            )
            for unit in units
        )
        reservations = Reservation.objects.bulk_create(
            Reservation(
                unit_id=unit.unit_id,
                origin=ReservationOrigin.LEGACY_IMPORT,
                status=ReservationStatus.ACTIVE,
                created_at=at,
                expires_at=hold_ends_at,
            )
            for unit in units
            if unit.status == UnitStatus.RESERVED
        )
        reservation_of = {reservation.unit_id: reservation for reservation in reservations}
        # The file's status as found, expired units included: R5 is applied later, by the
        # effective status and by the services that write.
        BloodUnitEvent.objects.bulk_create(
            BloodUnitEvent(
                unit_id=unit.unit_id,
                from_status=None,
                to_status=unit.status,
                reason=TransitionReason.IMPORTED,
                reservation=reservation_of.get(unit.unit_id),
                occurred_at=at,
            )
            for unit in units
        )
    return ImportSummary(len(donors), len(facilities), len(units), len(reservations), len(units))


def _missing[R](
    model: type[models.Model], records: Sequence[R], key: str, fixed: tuple[str, ...]
) -> list[R]:
    """The records not stored yet. A stored row that disagrees on a fixed field is a conflict."""
    keys = [getattr(record, key) for record in records]
    stored = {row[key]: row for row in model.objects.filter(pk__in=keys).values(key, *fixed)}
    for record in records:
        row = stored.get(getattr(record, key))
        for field in fixed:
            if row is not None and row[field] != getattr(record, field):
                raise ImportConflictError(
                    f"{model.__name__} {row[key]} is stored with {field} {row[field]}, "
                    f"the dataset says {getattr(record, field)}"
                )
    return [record for record in records if getattr(record, key) not in stored]
