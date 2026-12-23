"""The defense question (plan section 10): a hospital asks for 30 O- red cell units and 12
compatible ones are available. Run with make defense-demo, which prints the real HTTP answers.

It runs on the isolated test database with 12 synthetic O- units: the demo inventory has none left
after the replay, and this scenario never touches it.
"""

import json
from datetime import date

import pytest

from blood_bank.models import BloodRequest, BloodUnit, Reservation
from blood_bank.tests.builders import create_available_unit
from blood_bank.tests.integrity import assert_invariants

O_NEG_UNITS = 12


@pytest.fixture
def twelve_o_neg_units(facility):
    for number in range(1, O_NEG_UNITS + 1):
        create_available_unit(
            unit_id=f"DEF-{number:02}",
            blood_group="O-",
            collected_on=date(2026, 12, 1),
            expires_on=date(2027, 1, 12),
        )
    return facility


def post_request(api_client, facility, request_id: str, **fields):
    body = {
        "request_id": request_id,
        "facility_id": facility.deis_code,
        "patient_id": "PAC-DEF",
        "patient_id_type": "7",
        "recipient_blood_group": "O-",
        "component": "red_cells",
        "requested_quantity": 30,
        **fields,
    }
    response = api_client.post("/api/blood-requests/", body, format="json")
    print(f"\nPOST /api/blood-requests/ {json.dumps(body)}")
    print(f"HTTP {response.status_code}\n{json.dumps(response.json(), indent=2)}")
    return response


@pytest.mark.django_db
def test_defense_30_o_neg_with_12_available_all_or_nothing(
    api_client, api_clock, twelve_o_neg_units
):
    """Default policy: all or nothing. No unit is held for a request it cannot fulfill."""
    response = post_request(api_client, twelve_o_neg_units, "REQ-DEF-ALL")

    assert response.status_code == 201
    body = response.json()
    assert {key: body[key] for key in DEFENSE_FIELDS} == {
        "outcome": "rejected",
        "rejection_reason": "insufficient_compatible_units",
        "requested_quantity": 30,
        "reserved_quantity": 0,
        "available_compatible_units": 12,
        "shortfall": 18,
        "unfulfilled_quantity": 30,
        "reservations": [],
    }
    assert not Reservation.objects.filter(origin="request").exists()
    assert BloodUnit.objects.filter(blood_group="O-", status="available").count() == 12

    # A retry with the same id and payload answers the stored outcome and evaluates nothing (R6).
    retry = post_request(api_client, twelve_o_neg_units, "REQ-DEF-ALL")
    assert retry.status_code == 200
    assert retry.json() == body | {"replayed": True, "as_of": retry.json()["as_of"]}
    assert BloodRequest.objects.count() == 1
    assert not Reservation.objects.filter(origin="request").exists()
    assert_invariants()


DEFENSE_FIELDS = (
    "outcome",
    "rejection_reason",
    "requested_quantity",
    "reserved_quantity",
    "available_compatible_units",
    "shortfall",
    "unfulfilled_quantity",
    "reservations",
)
