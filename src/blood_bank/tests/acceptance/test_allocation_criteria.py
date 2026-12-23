"""CA1, CA2, CA3, CA5 and CA6 through the allocation service, with the original acceptance examples.

Each example's stock is stored as available red cell units registered before the request, which
is evaluated at 10:00 in Santiago on the reference date. The examples give expiry dates but not
collection dates, which the model requires: each unit is collected 42 days before it expires,
the red cell shelf life of the statement (R1). Expected values come from the examples file.
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.allocation import BloodRequestInput, allocate
from blood_bank.tests.acceptance.examples import StockUnit, load_acceptance_examples
from blood_bank.tests.builders import create_available_unit, create_facility
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db

EXAMPLES = load_acceptance_examples()
RED_CELL_SHELF_LIFE = timedelta(days=42)


def stock(units: tuple[StockUnit, ...]) -> None:
    for unit in units:
        create_available_unit(
            unit_id=unit.unit_id,
            blood_group=unit.blood_group,
            collected_on=unit.expires_on - RED_CELL_SHELF_LIFE,
            expires_on=unit.expires_on,
        )


def one_unit_request(request_id: str, recipient: str) -> BloodRequestInput:
    """CA assumption: each request asks for one red cell unit."""
    facility = create_facility()
    return BloodRequestInput(
        request_id=request_id,
        facility_id=facility.deis_code,
        patient_id="PAC-501",
        patient_id_type="7",
        recipient_blood_group=BloodGroup(recipient),
        component=Component.RED_CELLS,
        requested_quantity=1,
    )


def request_one_unit(request_id: str, recipient: str, fake_clock):
    return allocate(one_unit_request(request_id, recipient), fake_clock).request


def reserved_unit_ids(request_id: str) -> list[str]:
    return list(Reservation.objects.filter(request_id=request_id).values_list("unit_id", flat=True))


def test_the_requests_are_evaluated_on_the_reference_date(fake_clock):
    # 13:00 UTC is 10:00 in Santiago (UTC-3 in December).
    assert fake_clock() == datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
    assert EXAMPLES.reference_date == date(2026, 12, 16)


def test_ca1_the_identical_unit_that_expires_first_is_reserved(fake_clock):
    example = EXAMPLES.ca1
    stock(example.units)

    stored = request_one_unit("REQ-CA1", example.recipient_blood_group, fake_clock)

    assert stored.outcome == "fulfilled"
    assert reserved_unit_ids("REQ-CA1") == [example.expected_reserved_unit_id] == ["U-102"]
    assert_invariants()


def test_ca2_a_compatible_unit_is_reserved_and_o_negative_is_the_last_resort(fake_clock):
    example = EXAMPLES.ca2
    stock(example.units)

    # Three requests in a row take the whole stock in R4 order: U-301 (A-) goes before U-303 (O-)
    # although it expires later, because O- is used only when nothing else is compatible.
    reserved = [
        reserved_unit_ids(
            request_one_unit(f"REQ-CA2-{n}", example.recipient_blood_group, fake_clock).pk
        )
        for n in (1, 2, 3)
    ]

    assert reserved == [["U-302"], ["U-301"], ["U-303"]]
    assert reserved[0] == [example.expected_reserved_unit_id]
    assert reserved[-1] == [example.expected_last_resort_unit_id]
    assert_invariants()


def test_ca3_a_recipient_without_compatible_units_is_rejected_and_nothing_is_reserved(
    fake_clock,
):
    example = EXAMPLES.ca3
    stock(example.units)

    stored = request_one_unit("REQ-CA3", example.recipient_blood_group, fake_clock)

    assert example.expected_text == "rechazada: sin unidades compatibles"
    assert (stored.outcome, stored.rejection_reason) == ("rejected", "no_compatible_units")
    assert (stored.available_compatible_units, stored.reserved_quantity) == (0, 0)
    assert not Reservation.objects.exists()
    assert set(BloodUnit.objects.values_list("status", flat=True)) == {"available"}
    assert_invariants()


# Without the test transaction: the service really commits, and PostgreSQL keeps the discard.
@pytest.mark.django_db(transaction=True)
def test_ca6_an_expired_unit_is_not_reserved_and_stays_discarded_after_the_rejection(
    fake_clock,
):
    example = EXAMPLES.ca6
    expires_on = example.collected_on + RED_CELL_SHELF_LIFE
    create_available_unit(
        unit_id=example.unit_id,
        blood_group=example.blood_group,
        collected_on=example.collected_on,
        expires_on=expires_on,
    )

    stored = request_one_unit("REQ-CA6", example.recipient_blood_group, fake_clock)

    assert example.expected_text == (
        f"rechazada y la unidad queda descartada (venció el {expires_on.isoformat()})"
    )
    assert (stored.outcome, stored.rejection_reason) == ("rejected", "no_compatible_units")
    assert not Reservation.objects.exists()
    assert BloodUnit.objects.get(pk=example.unit_id).status == "discarded"
    discard = BloodUnitEvent.objects.get(unit_id=example.unit_id, reason="expired")
    assert (discard.from_status, discard.to_status, discard.occurred_at) == (
        "available",
        "discarded",
        stored.processed_at,
    )
    assert_invariants()


def test_ca5_a_request_sent_twice_reserves_one_unit(fake_clock):
    """Two compatible units and a one-unit request, so a second evaluation would find stock: the
    retry must take none (the plan's observation on CA5). Any group works, per the adapter."""
    example = EXAMPLES.ca5
    stock(
        (
            StockUnit("U-CA5-1", "O+", date(2026, 12, 20)),
            StockUnit("U-CA5-2", "O+", date(2026, 12, 21)),
        )
    )
    request = one_unit_request(example.request_id, "O+")

    first = allocate(request, fake_clock)
    after_first = stored_rows()
    results = [first]
    for _ in range(example.submissions - 1):
        # The dataset's retries arrive two minutes later.
        fake_clock.advance(timedelta(minutes=2))
        results.append(allocate(request, fake_clock))

    assert example.request_id == "REQ-9001"
    assert [result.replayed for result in results] == [False] + [True] * (example.submissions - 1)
    assert Reservation.objects.count() == example.expected_reservations == 1
    reservation = Reservation.objects.get()
    assert all([r.pk for r, _ in result.reservations] == [reservation.pk] for result in results)
    assert {result.request.pk for result in results} == {example.request_id}
    assert BloodUnit.objects.filter(status="available").count() == 1
    # One request, one reservation, the same events, the original timestamps.
    assert stored_rows() == after_first
    assert reservation.created_at == first.request.processed_at
    assert_invariants()
