"""#37: the uniform error contract of the API, whatever fails (plan section 8)."""

import json
from datetime import timedelta

import pytest

from blood_bank import clock
from blood_bank.api.errors import STATUS_BY_CODE
from blood_bank.errors import ErrorCode
from blood_bank.services import inventory
from blood_bank.tests.builders import create_available_unit
from blood_bank.tests.concurrency import LockHolder
from blood_bank.tests.integrity import stored_rows

pytestmark = pytest.mark.django_db

DONATION = {
    "unit_id": "U-API-1",
    "blood_group": "O-",
    "component": "red_cells",
    "collected_on": "2026-12-10",
}


def error(response) -> dict:
    """The error of a response, which must be JSON with only code, message and details."""
    assert response["Content-Type"] == "application/json"
    body = response.json()
    assert list(body) == ["error"]
    assert set(body["error"]) == {"code", "message", "details"}
    return body["error"]


def test_every_error_code_has_its_http_status():
    """The table of plan section 8, written out here: one place in the code (api/errors.py)."""
    assert STATUS_BY_CODE == {
        ErrorCode.UNSUPPORTED_COMPONENT: 422,
        ErrorCode.UNKNOWN_FACILITY: 422,
        ErrorCode.CLOCK_REGRESSION: 500,
        ErrorCode.REQUEST_ID_CONFLICT: 409,
        ErrorCode.INVENTORY_BUSY: 503,
        ErrorCode.RESERVATION_NOT_FOUND: 404,
        ErrorCode.UNIT_NOT_FOUND: 404,
        ErrorCode.RESERVATION_NOT_ACTIVE: 409,
        ErrorCode.RESERVATION_EXPIRED: 409,
        ErrorCode.UNIT_EXPIRED: 409,
        ErrorCode.INVALID_STATE_TRANSITION: 409,
        ErrorCode.DUPLICATE_UNIT_ID: 409,
        ErrorCode.UNKNOWN_DONOR: 422,
        ErrorCode.DONOR_BLOOD_GROUP_MISMATCH: 422,
        ErrorCode.COLLECTION_DATE_IN_FUTURE: 400,
        ErrorCode.REQUEST_NOT_FOUND: 404,
        ErrorCode.VALIDATION_ERROR: 400,
        ErrorCode.MALFORMED_REQUEST: 400,
        ErrorCode.NOT_FOUND: 404,
        ErrorCode.METHOD_NOT_ALLOWED: 405,
        ErrorCode.NOT_ACCEPTABLE: 406,
        ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
        ErrorCode.INTERNAL_ERROR: 500,
    }


@pytest.mark.parametrize(
    "path", ["/", "/api/", "/api/nothing/", "/api/reservations/not-a-number/transfuse/"]
)
def test_a_route_that_does_not_exist_is_a_json_not_found(api_client, path):
    response = api_client.get(path)
    assert response.status_code == 404
    assert error(response)["code"] == "NOT_FOUND"


def test_a_method_the_route_does_not_accept_is_rejected(api_client):
    response = api_client.get("/api/donations/")
    assert response.status_code == 405
    assert error(response)["code"] == "METHOD_NOT_ALLOWED"
    assert response["Allow"] == "POST, OPTIONS"


def test_a_client_that_accepts_only_html_gets_406_in_json(api_client):
    response = api_client.get("/api/units/U-NONE/", HTTP_ACCEPT="text/html")
    assert response.status_code == 406
    assert error(response)["code"] == "NOT_ACCEPTABLE"


def test_a_browser_gets_json(api_client, api_clock):
    accept = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    response = api_client.get("/api/units/U-NONE/", HTTP_ACCEPT=accept)
    assert response.status_code == 404
    assert error(response)["code"] == "UNIT_NOT_FOUND"


def test_a_body_that_is_not_json_is_malformed(api_client):
    response = api_client.post("/api/donations/", data="{not json", content_type="application/json")
    assert response.status_code == 400
    assert error(response)["code"] == "MALFORMED_REQUEST"


def test_a_body_in_another_media_type_is_rejected(api_client):
    response = api_client.post(
        "/api/donations/", data=json.dumps(DONATION), content_type="text/plain"
    )
    assert response.status_code == 415
    assert error(response)["code"] == "UNSUPPORTED_MEDIA_TYPE"


def test_invalid_fields_are_a_validation_error_with_each_field(api_client):
    response = api_client.post("/api/donations/", {}, format="json")
    assert response.status_code == 400
    failure = error(response)
    assert failure["code"] == "VALIDATION_ERROR"
    assert set(failure["details"]) == {"unit_id", "blood_group", "component", "collected_on"}


def test_a_business_rule_violation_keeps_its_message_and_details(api_client, api_clock):
    create_available_unit(unit_id="U-API-1")
    response = api_client.post("/api/donations/", DONATION, format="json")
    assert response.status_code == 409
    assert error(response) == {
        "code": "DUPLICATE_UNIT_ID",
        "message": "Unit U-API-1 is already registered.",
        "details": {"unit_id": "U-API-1"},
    }


def test_a_clock_behind_the_timeline_is_a_500_that_writes_nothing(api_client, api_clock):
    """Plan section 4: never adjusted silently."""
    latest = create_available_unit(created_at=api_clock.current).created_at
    api_clock.current = latest - timedelta(microseconds=1)
    before = stored_rows()

    response = api_client.post("/api/donations/", DONATION, format="json")

    assert response.status_code == 500
    assert error(response)["code"] == "CLOCK_REGRESSION"
    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
def test_a_busy_inventory_is_a_503_to_retry_with_nothing_written(
    api_client, api_clock, monkeypatch
):
    """#31 through the API: 503 INVENTORY_BUSY with Retry-After; the retry is accepted."""
    monkeypatch.setattr(inventory, "LOCK_TIMEOUT", "200ms")
    before = stored_rows()

    with LockHolder():
        response = api_client.post("/api/donations/", DONATION, format="json")

    assert response.status_code == 503
    assert error(response)["code"] == "INVENTORY_BUSY"
    assert int(response["Retry-After"]) > 0
    assert stored_rows() == before
    assert api_client.post("/api/donations/", DONATION, format="json").status_code == 201


def test_an_unexpected_error_is_a_500_without_internals(api_client, monkeypatch, caplog):
    def broken_clock():
        raise RuntimeError("secret internals")

    monkeypatch.setattr(clock, "now", broken_clock)

    response = api_client.get("/api/units/U-NONE/")

    assert response.status_code == 500
    failure = error(response)
    assert failure["code"] == "INTERNAL_ERROR"
    assert "secret internals" not in json.dumps(failure)
    # Logged with its traceback for the operators.
    assert "secret internals" in caplog.text
