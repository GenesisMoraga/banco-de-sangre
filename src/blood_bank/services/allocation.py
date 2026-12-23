"""Blood requests: evaluate a new request and reserve its red cell units (R3, R4, R5, R6)."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Final

from blood_bank.domain.allocation import Allocation, CandidateUnit, select_units
from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import (
    ReservationStatus,
    TransitionReason,
    UnitStatus,
    effective_reservation_status,
)
from blood_bank.errors import BusinessRuleViolation, ErrorCode
from blood_bank.models import BloodRequest, BloodUnit, HealthcareFacility, Reservation
from blood_bank.services.inventory import (
    InventoryTransaction,
    apply_expirations,
    ensure_monotonic,
    inventory_transaction,
    transition_unit,
)

# Fields of BloodRequestInput that are not part of the clinical payload (R6).
_NOT_CLINICAL: Final = ("request_id", "requested_at")


@dataclass(frozen=True)
class BloodRequestInput:
    """A new blood request, as the API or the replay delivers it (plan section 8)."""

    request_id: str
    facility_id: str
    patient_id: str
    patient_id_type: str
    recipient_blood_group: BloodGroup
    component: Component
    requested_quantity: int
    allow_partial: bool = False
    # When the client asked for it; None means processed_at. Never used to evaluate.
    requested_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.requested_quantity < 1:
            raise ValueError("A request needs at least one unit.")
        if self.requested_at is not None and self.requested_at.utcoffset() is None:
            raise ValueError("requested_at must be timezone-aware.")


@dataclass(frozen=True)
class AllocationResult:
    """What allocate() answers: the stored request, never re-evaluated, and its reservations."""

    request: BloodRequest
    # True when request_id was already stored: nothing was evaluated or written.
    replayed: bool
    # The effective instant of this call, taken after the lock: the reference of the statuses.
    at: datetime
    # The request's reservations in priority order, each with its effective status at `at`.
    reservations: tuple[tuple[Reservation, ReservationStatus], ...]


def request_fingerprint(request: BloodRequestInput) -> str:
    """SHA-256 (hex) of the clinical payload: every field but request_id and requested_at.

    Canonical JSON (sorted keys), so equal payloads always give the same fingerprint.
    """
    payload = {name: value for name, value in asdict(request).items() if name not in _NOT_CLINICAL}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def candidate_units() -> list[CandidateUnit]:
    """The stored available red cell units, as select_units() requires them: one candidate per
    physical unit (a single table, no join that could repeat a row)."""
    units = BloodUnit.objects.filter(
        status=UnitStatus.AVAILABLE, component=Component.RED_CELLS
    ).values_list("unit_id", "blood_group", "expires_on")
    return [
        CandidateUnit(unit_id=unit_id, blood_group=BloodGroup(group), expires_on=expires_on)
        for unit_id, group, expires_on in units
    ]


def allocate(request: BloodRequestInput, now: Callable[[], datetime]) -> AllocationResult:
    """Evaluate a request once (R6) and reserve its units, all or nothing, at the effective instant.

    The request must be valid (BusinessRuleViolation otherwise, nothing written). Inside one
    inventory transaction, after the lock, request_id is looked up first:
    - stored with the same fingerprint: a replay. The original outcome and reservations are
      returned with their effective statuses; nothing is evaluated or written, so the monotonic
      guard never runs.
    - stored with another fingerprint: REQUEST_ID_CONFLICT, nothing written.
    - new: the pending expiries are persisted (R5), the domain selects the units (R3, R4), and
      the request is recorded with its original outcome; a fulfilled one reserves every selected
      unit. A rejection is an outcome, committed with those discards.
    Any technical error rolls everything back, a primary key collision on request_id included:
    under the protocol the lookup sees every stored request, so a collision means a writer
    outside it.
    """
    _validate(request)
    fingerprint = request_fingerprint(request)
    with inventory_transaction(now) as tx:
        # Under the lock, so a concurrent first evaluation of the same id is always seen.
        stored = _find_request(request.request_id)
        if stored is not None:
            if stored.fingerprint != fingerprint:
                raise BusinessRuleViolation(
                    ErrorCode.REQUEST_ID_CONFLICT,
                    f"Request {request.request_id} was already registered with another payload.",
                    {"request_id": request.request_id},
                )
            return _result(tx, stored, replayed=True)
        apply_expirations(tx)
        allocation = select_units(
            request.recipient_blood_group, candidate_units(), request.requested_quantity, tx.today
        )
        stored = _record(tx, request, fingerprint, allocation)
        for unit in allocation.units:
            transition_unit(
                tx,
                unit.unit_id,
                UnitStatus.AVAILABLE,
                UnitStatus.RESERVED,
                TransitionReason.RESERVED,
                request=stored,
            )
        return _result(tx, stored, replayed=False)


def _find_request(request_id: str) -> BloodRequest | None:
    return BloodRequest.objects.filter(pk=request_id).first()


def _result(tx: InventoryTransaction, stored: BloodRequest, *, replayed: bool) -> AllocationResult:
    return AllocationResult(
        request=stored,
        replayed=replayed,
        at=tx.at,
        reservations=effective_reservations(stored, at=tx.at, today=tx.today),
    )


def effective_reservations(
    request: BloodRequest, *, at: datetime, today: date
) -> tuple[tuple[Reservation, ReservationStatus], ...]:
    """A request's reservations in priority (creation) order, each with its effective status at
    at; today is the local date of at. One query, with their units."""
    reservations = request.reservations.select_related("unit").order_by("id")
    return tuple(
        (
            reservation,
            effective_reservation_status(
                ReservationStatus(reservation.status),
                reservation.unit.expires_on,
                reservation.expires_at,
                at=at,
                today=today,
            ),
        )
        for reservation in reservations
    )


def _validate(request: BloodRequestInput) -> None:
    if request.component != Component.RED_CELLS:
        # Platelet and plasma compatibility is out of scope.
        raise BusinessRuleViolation(
            ErrorCode.UNSUPPORTED_COMPONENT,
            f"Only red cell requests are supported, not {request.component}.",
            {"component": request.component},
        )
    if request.allow_partial:
        raise NotImplementedError("Partial allocation arrives in plan stage 12.")
    # The foreign key is deferred: an unknown facility would only fail at commit.
    if not HealthcareFacility.objects.filter(pk=request.facility_id).exists():
        raise BusinessRuleViolation(
            ErrorCode.UNKNOWN_FACILITY,
            f"Facility {request.facility_id} does not exist.",
            {"facility_id": request.facility_id},
        )


def _record(
    tx: InventoryTransaction, request: BloodRequestInput, fingerprint: str, allocation: Allocation
) -> BloodRequest:
    """Store the original outcome of a request, processed at tx.at."""
    ensure_monotonic(tx)
    return BloodRequest.objects.create(
        request_id=request.request_id,
        fingerprint=fingerprint,
        facility_id=request.facility_id,
        patient_id=request.patient_id,
        patient_id_type=request.patient_id_type,
        recipient_blood_group=request.recipient_blood_group,
        component=request.component,
        requested_quantity=request.requested_quantity,
        allow_partial=request.allow_partial,
        requested_at=request.requested_at or tx.at,
        processed_at=tx.at,
        outcome=allocation.outcome,
        rejection_reason=allocation.rejection_reason,
        available_compatible_units=allocation.available_compatible_units,
        reserved_quantity=len(allocation.units),
    )
