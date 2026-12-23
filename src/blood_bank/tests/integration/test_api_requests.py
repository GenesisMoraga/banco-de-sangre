"""Blood requests through the API: evaluation, replay, conflict and effective reads (R3-R6)."""

from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import pytest

from blood_bank import clock
from blood_bank.models import BloodRequest, BloodUnit, BloodUnitEvent
from blood_bank.services.reservations import transfuse
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integration.test_allocation_service import red_cells
from blood_bank.tests.integration.test_reads import CommitRightAfterReading
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db

# The fake clock's instant: 10:00 on 16-12 in Santiago (UTC-3).
PROCESSED_AT = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
URL = "/api/blood-requests/"


def payload(facility, **fields) -> dict:
    defaults = {
        "request_id": "REQ-API-1",
        "facility_id": facility.deis_code,
        "patient_id": "PAC-501",
        "patient_id_type": "7",
        "recipient_blood_group": "O+",
        "component": "red_cells",
        "requested_quantity": 1,
    }
    return defaults | fields


def instant(text: str) -> datetime:
    return datetime.fromisoformat(text)


def stock_for_o_positive():
    """O+ receives O+ and O- (R3); A+ is incompatible."""
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-2", "O+", date(2026, 12, 18))
    red_cells("S-3", "O-", date(2026, 12, 19))
    red_cells("S-4", "A+", date(2026, 12, 17))


def test_r4_a_new_request_is_evaluated_and_answered_with_201(api_client, api_clock, facility):
    stock_for_o_positive()

    response = api_client.post(URL, payload(facility, requested_quantity=2), format="json")

    assert response.status_code == 201
    body = response.json()
    reservations = body.pop("reservations")
    instants = {key: instant(body.pop(key)) for key in ("as_of", "processed_at", "requested_at")}
    assert body == {
        "request_id": "REQ-API-1",
        "facility_id": facility.deis_code,
        "recipient_blood_group": "O+",
        "component": "red_cells",
        "requested_quantity": 2,
        "allow_partial": False,
        "outcome": "fulfilled",
        "rejection_reason": None,
        "reserved_quantity": 2,
        "available_compatible_units": 3,
        "shortfall": 0,
        "unfulfilled_quantity": 0,
        "replayed": False,
    }
    # Without requested_at, the request counts as asked when it was processed.
    assert set(instants.values()) == {PROCESSED_AT}
    # Identical group first, earliest expiry first (R4): S-2 then S-1.
    summary = [(r["unit_id"], r["blood_group"], r["expires_on"], r["status"]) for r in reservations]
    assert summary == [("S-2", "O+", "2026-12-18", "active"), ("S-1", "O+", "2026-12-20", "active")]
    assert {instant(r["expires_at"]) for r in reservations} == {PROCESSED_AT + timedelta(hours=24)}
    assert all(isinstance(r["id"], int) for r in reservations)
    assert_invariants()


def test_r6_the_same_request_again_is_a_200_replay_that_writes_nothing(
    api_client, api_clock, facility
):
    stock_for_o_positive()
    first = api_client.post(URL, payload(facility), format="json").json()
    before = stored_rows()
    api_clock.advance(timedelta(minutes=2))

    response = api_client.post(URL, payload(facility), format="json")

    assert response.status_code == 200
    again = response.json()
    assert again.pop("replayed") is True
    assert instant(again.pop("as_of")) == PROCESSED_AT + timedelta(minutes=2)
    assert first.pop("replayed") is False
    first.pop("as_of")
    assert again == first
    assert stored_rows() == before


def test_r6_the_same_request_id_with_another_payload_is_a_conflict(api_client, api_clock, facility):
    stock_for_o_positive()
    api_client.post(URL, payload(facility), format="json")
    before = stored_rows()

    response = api_client.post(URL, payload(facility, requested_quantity=2), format="json")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "REQUEST_ID_CONFLICT"
    assert response.json()["error"]["details"] == {"request_id": "REQ-API-1"}
    assert stored_rows() == before


def test_a_rejected_request_is_still_registered_with_201_and_its_shortfall(
    api_client, api_clock, facility
):
    """Plan section 8: 201 for a registered request, whatever its outcome."""
    red_cells("S-3", "O-", date(2026, 12, 19))
    red_cells("S-1", "O+", date(2026, 12, 20))

    response = api_client.post(
        URL, payload(facility, recipient_blood_group="O-", requested_quantity=3), format="json"
    )

    assert response.status_code == 201
    body = response.json()
    assert (
        body["outcome"],
        body["rejection_reason"],
        body["reserved_quantity"],
        body["available_compatible_units"],
        body["shortfall"],
        body["unfulfilled_quantity"],
        body["reservations"],
    ) == ("rejected", "insufficient_compatible_units", 0, 1, 2, 3, [])
    assert BloodRequest.objects.filter(pk="REQ-API-1").exists()


def test_requested_at_is_kept_and_a_time_without_offset_is_local(api_client, api_clock, facility):
    stock_for_o_positive()

    with_offset = api_client.post(
        URL, payload(facility, requested_at="2026-12-16T09:58:00-03:00"), format="json"
    ).json()
    local = api_client.post(
        URL,
        payload(facility, request_id="REQ-API-2", requested_at="2026-12-16T09:58:00"),
        format="json",
    ).json()

    expected = datetime(2026, 12, 16, 12, 58, tzinfo=UTC)
    assert instant(with_offset["requested_at"]) == instant(local["requested_at"]) == expected
    assert instant(with_offset["processed_at"]) == PROCESSED_AT


@pytest.mark.parametrize(
    ("fields", "invalid"),
    [
        ({"requested_quantity": 0}, "requested_quantity"),
        ({"requested_quantity": "two"}, "requested_quantity"),
        ({"recipient_blood_group": "O"}, "recipient_blood_group"),
        ({"component": "whole_blood"}, "component"),
        ({"request_id": ""}, "request_id"),
        ({"request_id": "R" * 33}, "request_id"),
        ({"requested_at": "yesterday"}, "requested_at"),
        # Partial allocation arrives in plan stage 12.
        ({"allow_partial": True}, "allow_partial"),
    ],
)
def test_an_invalid_request_is_a_validation_error_that_writes_nothing(
    api_client, api_clock, facility, fields, invalid
):
    before = stored_rows()

    response = api_client.post(URL, payload(facility, **fields), format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert list(response.json()["error"]["details"]) == [invalid]
    assert stored_rows() == before


@pytest.mark.parametrize("request_id", ["A/01", "R-1/", "/", ".", ".."])
def test_d9_a_request_id_no_url_can_address_is_refused(api_client, api_clock, facility, request_id):
    """Its GET could never reach it: see the same check on unit_id."""
    before = stored_rows()

    response = api_client.post(URL, payload(facility, request_id=request_id), format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert list(response.json()["error"]["details"]) == ["request_id"]
    assert stored_rows() == before


@pytest.mark.parametrize("request_id", ["REQ-0001", "REQ.1", "...", "A?B#C%D", "Ñ 1"])
def test_d9_every_other_request_id_is_addressed_by_its_url(
    api_client, api_clock, facility, request_id
):
    api_client.post(URL, payload(facility, request_id=request_id), format="json")

    response = api_client.get(f"{URL}{quote(request_id, safe='')}/")

    assert (response.status_code, response.json()["request_id"]) == (200, request_id)


@pytest.mark.parametrize(
    "requested_at",
    [
        "2026-12-16T12:00:00+02:99",
        "2026-12-16T12:00:00+02:60",
        "2026-12-16T12:00:00-03:60",
        "2026-12-16T12:00:00+0260",
        "2026-12-16T12:00:00+24:00",
        "2026-12-16T12:00:00-24:00",
        # ISO 8601 offsets have no seconds.
        "2026-12-16T12:00:00+02:00:30",
    ],
)
def test_d12_requested_at_with_an_invalid_utc_offset_is_refused(
    api_client, api_clock, facility, requested_at
):
    """Python's ISO parser accepts any two digits as minutes: +02:99 would be read as +03:39."""
    before = stored_rows()

    response = api_client.post(URL, payload(facility, requested_at=requested_at), format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert list(response.json()["error"]["details"]) == ["requested_at"]
    assert stored_rows() == before


NOON_UTC = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "requested_at",
    [
        "2026-12-16T12:00:00Z",
        "2026-12-16T12:00:00+00:00",
        "2026-12-16T09:00:00-03:00",
        "2026-12-16T17:30:00+05:30",
        "2026-12-16T17:30:00+0530",
        "2026-12-16T14:00:00+02",
        "2026-12-17T11:59:00+23:59",
        "2026-12-15T12:01:00-23:59",
        "2026-12-16T12:00:00.250+00:00",
        # Without an offset: local time in America/Santiago (UTC-3 in December).
        "2026-12-16T09:00:00",
    ],
)
def test_d12_requested_at_keeps_every_valid_utc_offset(
    api_client, api_clock, facility, requested_at
):
    response = api_client.post(URL, payload(facility, requested_at=requested_at), format="json")

    assert response.status_code == 201
    expected = NOON_UTC + timedelta(milliseconds=250 if ".250" in requested_at else 0)
    assert instant(response.json()["requested_at"]) == expected


def test_a_request_needs_every_clinical_field(api_client, api_clock):
    response = api_client.post(URL, {}, format="json")
    assert response.status_code == 400
    assert set(response.json()["error"]["details"]) == {
        "request_id",
        "facility_id",
        "patient_id",
        "patient_id_type",
        "recipient_blood_group",
        "component",
        "requested_quantity",
    }


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"component": "platelets"}, "UNSUPPORTED_COMPONENT"),
        ({"facility_id": "999999"}, "UNKNOWN_FACILITY"),
    ],
)
def test_a_request_the_rules_cannot_evaluate_is_a_422(
    api_client, api_clock, facility, fields, code
):
    before = stored_rows()
    response = api_client.post(URL, payload(facility, **fields), format="json")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert stored_rows() == before


def test_40_a_stored_request_is_read_with_its_effective_reservations(
    api_client, api_clock, facility
):
    """Its hold over and no maintenance run: the reservation reads expired, nothing is written."""
    stock_for_o_positive()
    posted = api_client.post(URL, payload(facility), format="json").json()
    api_clock.advance(timedelta(hours=24))
    before = stored_rows()

    response = api_client.get(f"{URL}REQ-API-1/")

    assert response.status_code == 200
    body = response.json()
    assert "replayed" not in body
    assert instant(body["as_of"]) == PROCESSED_AT + timedelta(hours=24)
    assert (body["outcome"], body["reserved_quantity"]) == ("fulfilled", 1)
    assert [(r["unit_id"], r["status"]) for r in body["reservations"]] == [("S-2", "expired")]
    assert body["reservations"][0]["id"] == posted["reservations"][0]["id"]
    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
def test_d11_a_request_read_shows_nothing_written_after_its_as_of(
    api_client, api_clock, facility, monkeypatch
):
    """A transfusion commits one second after the read took its instant: the reservation still
    reads active at as_of."""
    stock_for_o_positive()
    reservation_id = api_client.post(URL, payload(facility), format="json").json()["reservations"][
        0
    ]["id"]
    read_at = PROCESSED_AT + timedelta(hours=1)
    one_second_later = FakeClock(read_at + timedelta(seconds=1))
    read_clock = CommitRightAfterReading(
        read_at, lambda: transfuse(reservation_id, one_second_later)
    )
    monkeypatch.setattr(clock, "now", read_clock)

    body = api_client.get(f"{URL}REQ-API-1/").json()

    assert instant(body["as_of"]) == read_at
    assert [r["status"] for r in body["reservations"]] == ["active"]
    assert read_clock.calls == 1
    monkeypatch.setattr(clock, "now", one_second_later)
    assert api_client.get(f"{URL}REQ-API-1/").json()["reservations"][0]["status"] == "transfused"


def test_an_unknown_request_is_not_found(api_client, api_clock):
    response = api_client.get(f"{URL}REQ-NONE/")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "REQUEST_NOT_FOUND"
    assert response.json()["error"]["details"] == {"request_id": "REQ-NONE"}


@pytest.mark.django_db(transaction=True)
def test_r5_ca6_a_rejected_request_commits_the_discard_of_the_expired_unit(
    api_client, api_clock, facility
):
    """R3 of the stage 6-9 review: the view runs no transaction, so the discard is committed."""
    red_cells("S-9", "O+", date(2026, 12, 16))

    response = api_client.post(URL, payload(facility), format="json")

    assert response.status_code == 201
    body = response.json()
    assert (body["outcome"], body["rejection_reason"]) == ("rejected", "no_compatible_units")
    assert BloodUnit.objects.get(pk="S-9").status == "discarded"
    assert BloodUnitEvent.objects.filter(unit_id="S-9", reason="expired").count() == 1
    assert_invariants()
