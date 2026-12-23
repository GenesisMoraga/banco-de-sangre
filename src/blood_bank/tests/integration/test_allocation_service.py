"""allocate: a new request evaluated all or nothing, with the expiries it finds (#5, #6, #13, #14).

Expected units and counts come from R3/R4 applied by hand to each arranged stock.
"""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import DatabaseError

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.errors import BusinessRuleViolation
from blood_bank.models import BloodRequest, BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services import allocation as allocation_service
from blood_bank.services.allocation import (
    BloodRequestInput,
    allocate,
    candidate_units,
    request_fingerprint,
)
from blood_bank.services.inventory import (
    ClockRegressionError,
    apply_expirations,
    inventory_transaction,
    transition_unit,
)
from blood_bank.tests.builders import (
    AT,
    create_available_unit,
    create_event,
    create_request,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db

# The fake_clock fixture starts at 10:00 in Santiago (UTC-3) on 16-12.
PROCESSED_AT = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)


def new_request(facility, **fields) -> BloodRequestInput:
    defaults = {
        "request_id": "REQ-S1",
        "facility_id": facility.deis_code,
        "patient_id": "PAC-501",
        "patient_id_type": "7",
        "recipient_blood_group": BloodGroup.O_POS,
        "component": Component.RED_CELLS,
        "requested_quantity": 1,
    }
    return BloodRequestInput(**(defaults | fields))


def red_cells(unit_id: str, blood_group: str, expires_on: date) -> None:
    create_available_unit(unit_id=unit_id, blood_group=blood_group, expires_on=expires_on)


def reserved_unit_ids(request_id: str) -> list[str]:
    return list(
        Reservation.objects.filter(request_id=request_id)
        .order_by("id")
        .values_list("unit_id", flat=True)
    )


def statuses(*unit_ids: str) -> dict[str, str]:
    return dict(BloodUnit.objects.filter(pk__in=unit_ids).values_list("unit_id", "status"))


def test_5_a_fulfilled_request_reserves_its_units_in_priority_order(facility, fake_clock):
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 18))
    red_cells("S-3", "O-", date(2026, 12, 17))
    red_cells("S-4", "A+", date(2026, 12, 17))
    create_available_unit(
        unit_id="S-5",
        blood_group="O+",
        component="platelets",
        collected_on=date(2026, 12, 15),
        expires_on=date(2026, 12, 20),
    )
    requested_at = PROCESSED_AT - timedelta(minutes=2)
    request = new_request(facility, requested_quantity=2, requested_at=requested_at)

    result = allocate(request, fake_clock)
    stored = result.request

    # O+ receives O+ (identical, earliest expiry first) and O- (last resort); A+ is incompatible
    # and platelets are not red cells: 3 compatible units, the two O+ reserved.
    assert BloodRequest.objects.get(pk="REQ-S1") == stored
    assert (stored.outcome, stored.rejection_reason) == ("fulfilled", None)
    assert (stored.requested_quantity, stored.reserved_quantity) == (2, 2)
    assert stored.available_compatible_units == 3
    assert (stored.requested_at, stored.processed_at) == (requested_at, PROCESSED_AT)
    assert stored.fingerprint == request_fingerprint(request)
    assert reserved_unit_ids("REQ-S1") == ["S-2", "S-1"]
    assert (result.replayed, result.at) == (False, PROCESSED_AT)
    assert [(r.unit_id, status) for r, status in result.reservations] == [
        ("S-2", "active"),
        ("S-1", "active"),
    ]
    assert set(Reservation.objects.values_list("origin", "status", "created_at", "expires_at")) == {
        ("request", "active", PROCESSED_AT, PROCESSED_AT + timedelta(hours=24))
    }
    assert statuses("S-1", "S-2", "S-3", "S-4", "S-5") == {
        "S-1": "reserved",
        "S-2": "reserved",
        "S-3": "available",
        "S-4": "available",
        "S-5": "available",
    }
    assert set(
        BloodUnitEvent.objects.filter(reason="reserved").values_list("request_id", "occurred_at")
    ) == {("REQ-S1", PROCESSED_AT)}
    assert_invariants()


def test_requested_at_defaults_to_the_processing_instant(facility, fake_clock):
    red_cells("S-1", "O+", date(2026, 12, 20))

    stored = allocate(new_request(facility), fake_clock).request

    assert stored.requested_at == stored.processed_at == PROCESSED_AT


def test_a_request_is_evaluated_when_processed_not_when_requested(facility, fake_clock):
    red_cells("S-1", "O+", date(2026, 12, 17))
    # Asked at 23:59:59 on 16-12 and processed at 00:00:01 on 17-12, in Santiago: by then the unit
    # is expired (R5), so it is discarded and the request finds nothing.
    requested_at = datetime(2026, 12, 17, 2, 59, 59, tzinfo=UTC)
    fake_clock.current = datetime(2026, 12, 17, 3, 0, 1, tzinfo=UTC)

    stored = allocate(new_request(facility, requested_at=requested_at), fake_clock).request

    assert (stored.outcome, stored.rejection_reason) == ("rejected", "no_compatible_units")
    assert (stored.requested_at, stored.processed_at) == (requested_at, fake_clock.current)
    assert statuses("S-1") == {"S-1": "discarded"}
    assert_invariants()


def test_14_insufficient_stock_reserves_nothing_and_keeps_the_mandatory_discards(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 16))
    red_cells("S-3", "O-", date(2026, 12, 18))

    stored = allocate(new_request(facility, requested_quantity=3), fake_clock).request

    # S-2 expires today: discarded. S-1 and S-3 are the 2 compatible units left, fewer than 3.
    assert stored.outcome == "rejected"
    assert stored.rejection_reason == "insufficient_compatible_units"
    assert (stored.available_compatible_units, stored.reserved_quantity) == (2, 0)
    assert not Reservation.objects.exists()
    assert statuses("S-1", "S-2", "S-3") == {
        "S-1": "available",
        "S-2": "discarded",
        "S-3": "available",
    }
    discard = BloodUnitEvent.objects.get(unit_id="S-2", reason="expired")
    assert discard.occurred_at == stored.processed_at
    assert_invariants()


def test_13_a_failure_reserving_the_third_unit_rolls_everything_back_and_a_retry_works(
    facility, fake_clock, monkeypatch
):
    for unit_id in ("S-1", "S-2", "S-3"):
        red_cells(unit_id, "O+", date(2026, 12, 20))
    red_cells("S-4", "O+", date(2026, 12, 16))
    request = new_request(facility, requested_quantity=3)
    before = stored_rows()
    reserve = allocation_service.transition_unit
    calls = []

    def fail_on_the_third_unit(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 3:
            raise DatabaseError("simulated failure reserving the third unit")
        return reserve(*args, **kwargs)

    monkeypatch.setattr(allocation_service, "transition_unit", fail_on_the_third_unit)
    with pytest.raises(DatabaseError):
        allocate(request, fake_clock)
    assert len(calls) == 3
    # A technical error rolls back everything, the discard of S-4 included.
    assert stored_rows() == before

    monkeypatch.undo()
    stored = allocate(request, fake_clock).request
    assert stored.outcome == "fulfilled"
    assert sorted(reserved_unit_ids("REQ-S1")) == ["S-1", "S-2", "S-3"]
    assert statuses("S-4") == {"S-4": "discarded"}
    assert_invariants()


def test_a_request_processed_before_the_latest_recorded_instant_writes_nothing(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 20))
    create_available_unit(created_at=PROCESSED_AT + timedelta(seconds=1))
    before = stored_rows()

    with pytest.raises(ClockRegressionError):
        allocate(new_request(facility), fake_clock)
    assert stored_rows() == before


def test_candidates_are_available_red_cells_each_listed_once():
    """select_units() precondition (plan stage 6): a unit's history never duplicates it."""
    red_cells("C-1", "A+", date(2026, 12, 30))
    red_cells("C-2", "O-", date(2026, 12, 20))
    # C-1 is reserved and released twice: two closed reservations and five events.
    for day in (0, 2):
        held_at = PROCESSED_AT + timedelta(days=day)
        request = create_request(requested_at=held_at, processed_at=held_at)
        with inventory_transaction(lambda at=held_at: at) as tx:
            transition_unit(tx, "C-1", "available", "reserved", "reserved", request=request)
        with inventory_transaction(lambda at=held_at: at + timedelta(hours=24)) as tx:
            apply_expirations(tx)
    # Reserved after the releases above, so they do not end its hold.
    create_reserved_unit(unit_id="X-1", reserved_at=PROCESSED_AT + timedelta(days=3))
    for unit_id, status in (("X-2", "discarded"), ("X-3", "transfused")):
        create_unit(unit_id=unit_id, status=status)
        create_event(unit_id=unit_id, to_status=status, reason="imported")
    create_available_unit(
        unit_id="X-4",
        component="plasma",
        collected_on=date(2026, 12, 1),
        expires_on=date(2027, 12, 1),
    )

    candidates = candidate_units()

    assert Reservation.objects.filter(unit_id="C-1").count() == 2
    assert sorted((c.unit_id, c.blood_group, c.expires_on) for c in candidates) == [
        ("C-1", BloodGroup.A_POS, date(2026, 12, 30)),
        ("C-2", BloodGroup.O_NEG, date(2026, 12, 20)),
    ]
    assert_invariants()


@pytest.mark.parametrize(
    ("change", "error", "code"),
    [
        ({"component": Component.PLATELETS}, BusinessRuleViolation, "UNSUPPORTED_COMPONENT"),
        ({"component": Component.PLASMA}, BusinessRuleViolation, "UNSUPPORTED_COMPONENT"),
        ({"facility_id": "000000"}, BusinessRuleViolation, "UNKNOWN_FACILITY"),
        # Partial allocation is plan stage 12: rejected explicitly until then.
        ({"allow_partial": True}, NotImplementedError, None),
    ],
)
def test_a_request_that_cannot_be_evaluated_writes_nothing(
    facility, fake_clock, change, error, code
):
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 16))
    before = stored_rows()

    with pytest.raises(error) as caught:
        allocate(replace(new_request(facility), **change), fake_clock)
    assert getattr(caught.value, "code", None) == code
    assert stored_rows() == before


@pytest.mark.parametrize(
    "change",
    [
        {"requested_quantity": 0},
        {"requested_at": datetime(2026, 12, 16, 10, 0)},  # noqa: DTZ001
    ],
)
def test_the_request_input_rejects_invalid_values(facility, change):
    with pytest.raises(ValueError):
        new_request(facility, **change)


def test_the_fingerprint_is_a_sha256_of_the_clinical_payload_only(facility):
    request = new_request(facility, requested_at=PROCESSED_AT)
    fingerprint = request_fingerprint(request)

    assert re.fullmatch("[0-9a-f]{64}", fingerprint)
    # request_id identifies the request and requested_at is not clinical: neither changes it.
    assert request_fingerprint(replace(request, requested_at=AT)) == fingerprint
    assert request_fingerprint(replace(request, requested_at=None)) == fingerprint
    assert request_fingerprint(replace(request, request_id="REQ-S2")) == fingerprint


@pytest.mark.parametrize(
    "change",
    [
        {"facility_id": "999003"},
        {"patient_id": "PAC-502"},
        {"patient_id_type": "8"},
        {"recipient_blood_group": BloodGroup.O_NEG},
        {"component": Component.PLASMA},
        {"requested_quantity": 2},
        {"allow_partial": True},
    ],
)
def test_the_fingerprint_changes_with_any_clinical_field(facility, change):
    request = new_request(facility)
    assert request_fingerprint(replace(request, **change)) != request_fingerprint(request)
