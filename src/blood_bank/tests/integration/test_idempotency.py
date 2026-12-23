"""R6: a request_id is evaluated once (#19, #20, #22, #39 and the protocol violation of plan 7).

A retry with the same clinical payload returns the stored outcome and writes nothing: no request,
reservation, event, discard or timestamp. A different payload under the same id is a conflict.
"""

import json
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import IntegrityError

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.errors import BusinessRuleViolation
from blood_bank.models import BloodUnit, Reservation
from blood_bank.services import allocation as allocation_service
from blood_bank.services.allocation import BloodRequestInput, allocate, request_fingerprint
from blood_bank.tests.builders import create_facility
from blood_bank.tests.integration.test_allocation_service import (
    PROCESSED_AT,
    new_request,
    red_cells,
)
from blood_bank.tests.integrity import assert_invariants, stored_rows
from config.paths import ORIGINAL_DATASET_DIR

pytestmark = pytest.mark.django_db

# 00:00:01 on 17-12 in Santiago (UTC-3): a unit that expires on 17-12 is expired by then.
NEXT_DAY = datetime(2026, 12, 17, 3, 0, 1, tzinfo=UTC)


def reservation_ids(result) -> list[int]:
    return [reservation.pk for reservation, _ in result.reservations]


def test_19_a_retry_of_a_fulfilled_request_returns_the_original_and_writes_nothing(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 21))
    # Expires on 17-12: expired at the retry, which must not process it.
    red_cells("S-9", "A+", date(2026, 12, 17))
    request = new_request(facility)
    first = allocate(request, fake_clock)
    before = stored_rows()

    fake_clock.current = NEXT_DAY
    retry = allocate(request, fake_clock)

    assert (first.replayed, retry.replayed) == (False, True)
    assert retry.request.pk == first.request.pk
    assert retry.request.processed_at == first.request.processed_at == PROCESSED_AT
    assert reservation_ids(retry) == reservation_ids(first)
    assert [status for _, status in retry.reservations] == ["active"]
    assert retry.at == NEXT_DAY
    assert stored_rows() == before
    assert BloodUnit.objects.get(pk="S-9").status == "available"
    assert_invariants()


def test_20_a_retry_of_a_rejected_request_keeps_the_rejection_even_with_new_stock(
    facility, fake_clock
):
    first = allocate(new_request(facility), fake_clock)
    red_cells("S-1", "O+", date(2026, 12, 20))
    before = stored_rows()

    fake_clock.advance(timedelta(minutes=2))
    retry = allocate(new_request(facility), fake_clock)

    assert retry.replayed
    assert (retry.request.outcome, retry.request.rejection_reason) == (
        "rejected",
        "no_compatible_units",
    )
    assert (retry.request.available_compatible_units, retry.reservations) == (0, ())
    assert stored_rows() == before
    assert BloodUnit.objects.get(pk="S-1").status == "available"
    assert first.request.pk == retry.request.pk


@pytest.mark.parametrize(
    "change",
    [
        {"requested_quantity": 2},
        {"recipient_blood_group": BloodGroup.O_NEG},
        {"patient_id": "PAC-502"},
        {"facility_id": "OTHER"},
    ],
)
def test_19_the_same_id_with_another_payload_is_a_conflict_that_writes_nothing(
    facility, fake_clock, change
):
    create_facility(deis_code="OTHER")
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 21))
    allocate(new_request(facility), fake_clock)
    # Expired after the first evaluation: a conflict must not process it.
    red_cells("S-8", "O+", date(2026, 12, 16))
    before = stored_rows()

    with pytest.raises(BusinessRuleViolation) as caught:
        allocate(new_request(facility, **change), fake_clock)

    assert caught.value.code == "REQUEST_ID_CONFLICT"
    assert caught.value.details == {"request_id": "REQ-S1"}
    assert stored_rows() == before


def test_22_a_retry_that_differs_only_in_requested_at_is_a_replay(facility, fake_clock):
    red_cells("S-1", "O+", date(2026, 12, 20))
    asked_at = PROCESSED_AT - timedelta(minutes=5)
    first = allocate(new_request(facility, requested_at=asked_at), fake_clock)
    before = stored_rows()

    fake_clock.advance(timedelta(minutes=2))
    retried_at = asked_at + timedelta(minutes=2)
    retry = allocate(new_request(facility, requested_at=retried_at), fake_clock)

    assert retry.replayed
    assert retry.request.requested_at == first.request.requested_at == asked_at
    assert stored_rows() == before


def test_22_the_fingerprint_ignores_key_order_and_an_omitted_allow_partial(facility):
    fields = {
        "request_id": "REQ-S1",
        "facility_id": facility.deis_code,
        "patient_id": "PAC-501",
        "patient_id_type": "7",
        "recipient_blood_group": BloodGroup.O_POS,
        "component": Component.RED_CELLS,
        "requested_quantity": 1,
    }
    in_order = BloodRequestInput(**fields)
    reversed_order = BloodRequestInput(**dict(reversed(fields.items())))
    explicit = BloodRequestInput(**fields, allow_partial=False)

    assert (
        request_fingerprint(in_order)
        == request_fingerprint(reversed_order)
        == request_fingerprint(explicit)
    )
    # A plain string equal to the enum value is the same payload.
    assert request_fingerprint(replace(in_order, recipient_blood_group="O+")) == (
        request_fingerprint(in_order)
    )


def test_22_the_retries_in_the_dataset_differ_only_in_their_timestamp():
    """The 5 repeated request_id of solicitudes.jsonl: same payload, fecha_hora 2 minutes later.

    Read raw here: the reader that maps them to BloodRequestInput arrives with the replay (plan
    stage 11). requested_at, which fecha_hora becomes, is outside the fingerprint.
    """
    lines = (ORIGINAL_DATASET_DIR / "solicitudes.jsonl").read_text(encoding="utf-8").splitlines()
    by_id = defaultdict(list)
    for line in lines:
        record = json.loads(line)
        by_id[record["request_id"]].append(record)
    repeated = {request_id: records for request_id, records in by_id.items() if len(records) > 1}

    assert (len(lines), len(by_id), len(repeated)) == (40, 35, 5)
    for first, retry in repeated.values():
        assert first.pop("fecha_hora") != retry.pop("fecha_hora")
        assert first == retry


@pytest.mark.parametrize(
    ("expires_on", "effective"),
    [
        (date(2026, 12, 30), "expired"),
        # The unit expires before the hold ends: R5 first.
        (date(2026, 12, 17), "unit_discarded"),
    ],
)
def test_39_a_retry_after_the_hold_ended_without_maintenance_reports_the_effective_status(
    facility, fake_clock, expires_on, effective
):
    red_cells("S-1", "O+", expires_on)
    red_cells("S-2", "O+", date(2026, 12, 31))
    first = allocate(new_request(facility), fake_clock)
    before = stored_rows()

    fake_clock.advance(timedelta(hours=24))
    retry = allocate(new_request(facility), fake_clock)

    assert (retry.replayed, retry.request.outcome) == (True, "fulfilled")
    assert reservation_ids(retry) == reservation_ids(first)
    assert [status for _, status in retry.reservations] == [effective]
    # Nothing materialized and nothing reassigned: S-2 stays available.
    assert stored_rows() == before
    assert Reservation.objects.get().status == "active"
    assert BloodUnit.objects.get(pk="S-2").status == "available"


def test_39_a_retry_after_its_unit_went_to_another_request_keeps_both_reservations(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 30))
    first = allocate(new_request(facility), fake_clock)
    fake_clock.advance(timedelta(hours=24))
    # A's hold is over: B's evaluation releases S-1 and reserves it.
    other = allocate(new_request(facility, request_id="REQ-S2"), fake_clock)
    before = stored_rows()

    fake_clock.advance(timedelta(minutes=1))
    retry = allocate(new_request(facility), fake_clock)

    assert (retry.replayed, retry.request.outcome) == (True, "fulfilled")
    assert reservation_ids(retry) == reservation_ids(first)
    assert [status for _, status in retry.reservations] == ["expired"]
    assert [(r.unit_id, status) for r, status in other.reservations] == [("S-1", "active")]
    assert Reservation.objects.get(pk=reservation_ids(other)[0]).status == "active"
    assert BloodUnit.objects.get(pk="S-1").status == "reserved"
    assert stored_rows() == before
    assert_invariants()


def test_a_retry_at_an_instant_before_the_latest_write_is_not_a_clock_regression(
    facility, fake_clock
):
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 20))
    allocate(new_request(facility, request_id="REQ-S1"), fake_clock)
    fake_clock.advance(timedelta(hours=1))
    allocate(new_request(facility, request_id="REQ-S2"), fake_clock)
    before = stored_rows()

    fake_clock.current = PROCESSED_AT - timedelta(hours=1)
    retry = allocate(new_request(facility, request_id="REQ-S1"), fake_clock)

    assert retry.replayed
    assert stored_rows() == before


def test_a_request_id_collision_under_the_lock_is_a_technical_error_that_writes_nothing(
    facility, fake_clock, monkeypatch
):
    """Plan section 7: the protocol makes the lookup see every stored request, so a collision on
    the primary key means a writer broke the protocol. Simulated by hiding the stored request:
    IntegrityError, everything rolled back (the discard included), and a normal retry works."""
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 21))
    red_cells("S-9", "O+", date(2026, 12, 16))
    request = new_request(facility)
    first = allocate(request, fake_clock)
    red_cells("S-8", "O+", date(2026, 12, 16))
    before = stored_rows()

    monkeypatch.setattr(allocation_service, "_find_request", lambda request_id: None)
    with pytest.raises(IntegrityError):
        allocate(request, fake_clock)
    assert stored_rows() == before

    monkeypatch.undo()
    retry = allocate(request, fake_clock)
    assert retry.replayed and reservation_ids(retry) == reservation_ids(first)
    assert allocate(replace(request, request_id="REQ-S2"), fake_clock).request.outcome == (
        "fulfilled"
    )
    assert BloodUnit.objects.get(pk="S-8").status == "discarded"
    assert_invariants()
