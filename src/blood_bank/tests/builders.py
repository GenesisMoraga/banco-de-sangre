"""Valid rows for integration tests, inserted directly to arrange state.

Each builder inserts a row that satisfies every constraint; keyword arguments override its fields.
Values are literals, independent of the domain enums and functions under test.
"""

from datetime import UTC, date, datetime, timedelta
from itertools import count

from blood_bank.models import (
    BloodRequest,
    BloodUnit,
    BloodUnitEvent,
    Donor,
    HealthcareFacility,
    Reservation,
)

# 08:00 in Santiago on the dataset reference date.
AT = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
AT_PLUS_24_HOURS = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)

_sequence = count(1)


def create_donor(**fields) -> Donor:
    defaults = {
        "donor_id": f"D-T{next(_sequence)}",
        "blood_group": "O-",
        "last_donation_on": date(2026, 9, 1),
        "deferred": False,
    }
    return Donor.objects.create(**(defaults | fields))


def create_facility(**fields) -> HealthcareFacility:
    defaults = {
        "deis_code": f"{next(_sequence)}",
        "name": "Hospital Aurora (ficticio)",
        "region_code": "13",
        "commune_code": "13101",
        "health_service_code": "11",
    }
    return HealthcareFacility.objects.create(**(defaults | fields))


def create_unit(**fields) -> BloodUnit:
    defaults = {
        "unit_id": f"U-T{next(_sequence)}",
        "blood_group": "O-",
        "component": "red_cells",
        "collected_on": date(2026, 12, 1),
        "expires_on": date(2027, 1, 12),
        "status": "available",
        "created_at": AT,
    }
    return BloodUnit.objects.create(**(defaults | fields))


def create_request(**fields) -> BloodRequest:
    """A fulfilled request for one red cell unit unless overridden."""
    defaults = {
        "request_id": f"REQ-T{next(_sequence)}",
        "fingerprint": "0" * 64,
        "patient_id": "PAC-501",
        "patient_id_type": "7",
        "recipient_blood_group": "O-",
        "component": "red_cells",
        "requested_quantity": 1,
        "allow_partial": False,
        "requested_at": AT,
        "processed_at": AT,
        "outcome": "fulfilled",
        "rejection_reason": None,
        "available_compatible_units": 1,
        "reserved_quantity": 1,
    }
    if "facility" not in fields and "facility_id" not in fields:
        defaults["facility"] = create_facility()
    return BloodRequest.objects.create(**(defaults | fields))


def create_reservation(**fields) -> Reservation:
    """An active reservation of a reserved unit, made for a request unless overridden."""
    defaults = {
        "origin": "request",
        "status": "active",
        "created_at": AT,
        "expires_at": AT_PLUS_24_HOURS,
        "finished_at": None,
    }
    if "unit" not in fields and "unit_id" not in fields:
        defaults["unit"] = create_unit(status="reserved")
    request_given = "request" in fields or "request_id" in fields
    if fields.get("origin", "request") == "request" and not request_given:
        defaults["request"] = create_request()
    return Reservation.objects.create(**(defaults | fields))


def create_event(**fields) -> BloodUnitEvent:
    """The event that registers a donated unit as available unless overridden."""
    defaults = {
        "from_status": None,
        "to_status": "available",
        "reason": "donation_registered",
        "occurred_at": AT,
    }
    if "unit" not in fields and "unit_id" not in fields:
        defaults["unit"] = create_unit()
    return BloodUnitEvent.objects.create(**(defaults | fields))


def create_available_unit(**fields) -> BloodUnit:
    """An available unit with the event that registered it, at its created_at."""
    unit = create_unit(**fields)
    create_event(unit=unit, occurred_at=unit.created_at)
    return unit


def create_reserved_unit(
    *, origin: str = "request", reserved_at: datetime = AT, **fields
) -> Reservation:
    """A unit reserved at reserved_at for 24 hours, with a coherent history: registered then
    reserved for a request, or imported as reserved (legacy_import)."""
    unit = create_unit(status="reserved", created_at=reserved_at, **fields)
    request = None
    if origin == "request":
        request = create_request(requested_at=reserved_at, processed_at=reserved_at)
    reservation = create_reservation(
        unit=unit,
        origin=origin,
        request=request,
        created_at=reserved_at,
        expires_at=reserved_at + timedelta(hours=24),
    )
    if origin == "request":
        create_event(unit=unit, occurred_at=reserved_at)
        create_event(
            unit=unit,
            from_status="available",
            to_status="reserved",
            reason="reserved",
            reservation=reservation,
            request=request,
            occurred_at=reserved_at,
        )
    else:
        create_event(
            unit=unit,
            to_status="reserved",
            reason="imported",
            reservation=reservation,
            occurred_at=reserved_at,
        )
    return reservation
