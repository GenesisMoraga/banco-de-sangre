"""Units through the API: donations, transfusions, manual discards and a unit's history (R1, R2,
R5). Rejections are 409s that keep the expiries their evaluation recorded."""

from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import pytest

from blood_bank import clock
from blood_bank.models import BloodUnit, BloodUnitEvent, Donor, Reservation
from blood_bank.services import reporting
from blood_bank.services.reservations import discard_unit
from blood_bank.tests.builders import (
    AT,
    AT_PLUS_24_HOURS,
    create_available_unit,
    create_donor,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integration.test_reads import (
    CommitRightAfterReading,
    committed_meanwhile,
)
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db

# The fake clock's instant: 10:00 on 16-12 in Santiago (UTC-3).
NOW = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
# 00:00 on 17-12 in Santiago: a unit that expires on 17-12 is expired from then on.
DECEMBER_17 = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)


def instant(text: str) -> datetime:
    return datetime.fromisoformat(text)


def donation(**fields) -> dict:
    defaults = {
        "unit_id": "U-API-1",
        "blood_group": "O-",
        "component": "red_cells",
        "collected_on": "2026-12-10",
    }
    return defaults | fields


def code(response) -> str:
    return response.json()["error"]["code"]


def transfuse(api_client, reservation_id: int):
    return api_client.post(f"/api/reservations/{reservation_id}/transfuse/")


def discard(api_client, unit_id: str, body=None):
    return api_client.post(f"/api/units/{unit_id}/discard/", body or {}, format="json")


# --- donations ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("component", "collected_on", "expires_on"),
    [
        # R1: 42, 5 and 365 days from the collection date.
        ("red_cells", "2026-12-10", "2027-01-21"),
        ("platelets", "2026-12-15", "2026-12-20"),
        ("plasma", "2026-12-16", "2027-12-16"),
    ],
)
def test_r1_a_donation_is_registered_available_with_its_expiry(
    api_client, api_clock, component, collected_on, expires_on
):
    response = api_client.post(
        "/api/donations/",
        donation(component=component, collected_on=collected_on),
        format="json",
    )

    assert response.status_code == 201
    body = response.json()
    assert instant(body.pop("created_at")) == NOW
    assert body == {
        "unit_id": "U-API-1",
        "blood_group": "O-",
        "component": component,
        "collected_on": collected_on,
        "expires_on": expires_on,
        "status": "available",
        "donor_id": None,
    }
    assert_invariants()


def test_2_an_expired_historical_donation_is_201_and_discarded(api_client, api_clock):
    """Plan section 8, assumption 3: registered, then discarded as expired in the same instant."""
    response = api_client.post(
        "/api/donations/", donation(collected_on="2026-11-01"), format="json"
    )

    assert response.status_code == 201
    assert (response.json()["expires_on"], response.json()["status"]) == (
        "2026-12-13",
        "discarded",
    )
    history = api_client.get("/api/units/U-API-1/").json()["events"]
    assert [(e["from_status"], e["to_status"], e["reason"]) for e in history] == [
        (None, "available", "donation_registered"),
        ("available", "discarded", "expired"),
    ]
    assert_invariants()


def test_35_a_donor_s_donation_moves_their_last_donation_forward(api_client, api_clock):
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 9, 1))

    response = api_client.post("/api/donations/", donation(donor_id="D-1"), format="json")

    assert response.status_code == 201
    assert response.json()["donor_id"] == "D-1"
    assert Donor.objects.get(pk="D-1").last_donation_on == date(2026, 12, 10)


@pytest.mark.parametrize(
    ("fields", "status", "error_code"),
    [
        ({"collected_on": "2026-12-17"}, 400, "COLLECTION_DATE_IN_FUTURE"),
        ({"donor_id": "D-404"}, 422, "UNKNOWN_DONOR"),
        ({"donor_id": "D-1", "blood_group": "O+"}, 422, "DONOR_BLOOD_GROUP_MISMATCH"),
        ({"blood_group": "0-"}, 400, "VALIDATION_ERROR"),
        ({"component": "whole_blood"}, 400, "VALIDATION_ERROR"),
        ({"collected_on": "16-12-2026"}, 400, "VALIDATION_ERROR"),
        ({"unit_id": "   "}, 400, "VALIDATION_ERROR"),
        ({"unit_id": "U" * 33}, 400, "VALIDATION_ERROR"),
    ],
)
def test_a_donation_that_cannot_be_registered_writes_nothing(
    api_client, api_clock, fields, status, error_code
):
    create_donor(donor_id="D-1", blood_group="O-")
    before = stored_rows()

    response = api_client.post("/api/donations/", donation(**fields), format="json")

    assert (response.status_code, code(response)) == (status, error_code)
    assert stored_rows() == before


def test_a_unit_id_is_registered_once(api_client, api_clock):
    create_available_unit(unit_id="U-API-1")
    response = api_client.post("/api/donations/", donation(), format="json")
    assert (response.status_code, code(response)) == (409, "DUPLICATE_UNIT_ID")


@pytest.mark.parametrize("unit_id", ["A/01", "U-1/", "/", ".", ".."])
def test_d9_a_unit_id_no_url_can_address_is_refused(api_client, api_clock, unit_id):
    """A / never reaches the route, even encoded as %2F, and clients resolve . and .. as dot
    segments of the path (RFC 3986): such a unit could not be read or discarded."""
    before = stored_rows()

    response = api_client.post("/api/donations/", donation(unit_id=unit_id), format="json")

    assert (response.status_code, code(response)) == (400, "VALIDATION_ERROR")
    assert list(response.json()["error"]["details"]) == ["unit_id"]
    assert stored_rows() == before


@pytest.mark.parametrize("unit_id", ["U-1001", "U.1", "...", ".U", "A?B#C%D", "Ñ 1"])
def test_d9_every_other_unit_id_is_addressed_by_its_url(api_client, api_clock, unit_id):
    """Percent-encoded, any other character reaches the route unchanged."""
    api_client.post("/api/donations/", donation(unit_id=unit_id), format="json")
    segment = quote(unit_id, safe="")

    read = api_client.get(f"/api/units/{segment}/")
    discarded = discard(api_client, segment, {"reason": "Bag damaged"})

    assert (read.status_code, read.json()["unit_id"]) == (200, unit_id)
    assert (discarded.status_code, discarded.json()["unit_id"]) == (200, unit_id)


# --- transfusions ------------------------------------------------------------------------------


def test_r2_an_active_reservation_is_transfused(api_client, api_clock):
    reservation = create_reserved_unit()

    response = transfuse(api_client, reservation.pk)

    assert response.status_code == 200
    body = response.json()
    instants = {key: instant(body.pop(key)) for key in ("created_at", "expires_at", "finished_at")}
    assert body == {
        "id": reservation.pk,
        "unit_id": reservation.unit_id,
        "request_id": reservation.request_id,
        "origin": "request",
        "status": "transfused",
    }
    assert instants == {"created_at": AT, "expires_at": AT_PLUS_24_HOURS, "finished_at": NOW}
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "transfused"
    assert_invariants()


def test_r2_a_reservation_is_transfused_once(api_client, api_clock):
    reservation = create_reserved_unit()
    transfuse(api_client, reservation.pk)

    response = transfuse(api_client, reservation.pk)

    assert (response.status_code, code(response)) == (409, "RESERVATION_NOT_ACTIVE")
    assert response.json()["error"]["details"] == {
        "reservation_id": reservation.pk,
        "status": "transfused",
    }


def test_an_unknown_reservation_is_not_found(api_client, api_clock):
    response = transfuse(api_client, 999_999)
    assert (response.status_code, code(response)) == (404, "RESERVATION_NOT_FOUND")


@pytest.mark.django_db(transaction=True)
def test_r2_an_ended_hold_is_a_409_that_commits_its_release(api_client, api_clock):
    """R3 of the stage 6-9 review: the release recorded by the rejected call stays."""
    reservation = create_reserved_unit()
    api_clock.current = AT_PLUS_24_HOURS

    response = transfuse(api_client, reservation.pk)

    assert (response.status_code, code(response)) == (409, "RESERVATION_EXPIRED")
    stored = Reservation.objects.get(pk=reservation.pk)
    assert (stored.status, stored.finished_at) == ("expired", AT_PLUS_24_HOURS)
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "available"
    assert_invariants()


@pytest.mark.django_db(transaction=True)
def test_r5_an_expired_unit_is_a_409_that_commits_its_discard(api_client, api_clock):
    reservation = create_reserved_unit(expires_on=date(2026, 12, 17))
    api_clock.current = DECEMBER_17

    response = transfuse(api_client, reservation.pk)

    assert (response.status_code, code(response)) == (409, "UNIT_EXPIRED")
    assert Reservation.objects.get(pk=reservation.pk).status == "unit_discarded"
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == "discarded"
    assert BloodUnitEvent.objects.filter(unit_id=reservation.unit_id, reason="expired").exists()
    assert_invariants()


# --- manual discards ---------------------------------------------------------------------------


def test_r2_an_available_unit_is_discarded_by_hand_with_its_reason(api_client, api_clock):
    unit = create_available_unit()

    response = discard(api_client, unit.unit_id, {"reason": "Bag damaged"})

    assert response.status_code == 200
    body = response.json()
    assert instant(body.pop("occurred_at")) == NOW
    assert isinstance(body.pop("id"), int)
    assert body == {
        "unit_id": unit.unit_id,
        "from_status": "available",
        "to_status": "discarded",
        "reason": "manual_discard",
        "note": "Bag damaged",
        "reservation_id": None,
        "request_id": None,
    }
    assert_invariants()


def test_r2_a_reserved_unit_discarded_by_hand_closes_its_reservation(api_client, api_clock):
    reservation = create_reserved_unit()

    body = discard(api_client, reservation.unit_id, {"reason": "Bag damaged"}).json()

    assert (body["from_status"], body["reservation_id"], body["request_id"]) == (
        "reserved",
        reservation.pk,
        reservation.request_id,
    )
    assert Reservation.objects.get(pk=reservation.pk).status == "unit_discarded"


@pytest.mark.parametrize("body", [{}, {"reason": ""}, {"reason": "   "}])
def test_a_manual_discard_needs_a_reason(api_client, api_clock, body):
    unit = create_available_unit()
    before = stored_rows()

    response = discard(api_client, unit.unit_id, body)

    assert (response.status_code, code(response)) == (400, "VALIDATION_ERROR")
    assert list(response.json()["error"]["details"]) == ["reason"]
    assert stored_rows() == before


@pytest.mark.parametrize("status", ["transfused", "discarded"])
def test_r2_a_unit_in_a_terminal_status_is_not_discarded(api_client, api_clock, status):
    unit = create_unit(status=status)
    response = discard(api_client, unit.unit_id, {"reason": "Bag damaged"})
    assert (response.status_code, code(response)) == (409, "INVALID_STATE_TRANSITION")


def test_an_unknown_unit_is_not_discarded(api_client, api_clock):
    response = discard(api_client, "U-NONE", {"reason": "Bag damaged"})
    assert (response.status_code, code(response)) == (404, "UNIT_NOT_FOUND")


# --- a unit and its history --------------------------------------------------------------------


def test_40_a_unit_is_read_with_its_effective_status_and_its_history(api_client, api_clock):
    """Its hold over and no maintenance run: available, and nothing is written."""
    reservation = create_reserved_unit()
    api_clock.current = AT_PLUS_24_HOURS
    before = stored_rows()

    response = api_client.get(f"/api/units/{reservation.unit_id}/")

    assert response.status_code == 200
    body = response.json()
    assert (body["unit_id"], body["status"]) == (reservation.unit_id, "available")
    assert instant(body["as_of"]) == AT_PLUS_24_HOURS
    # Only the persisted facts, in their canonical order.
    assert [(e["to_status"], e["reason"], e["reservation_id"]) for e in body["events"]] == [
        ("available", "donation_registered", None),
        ("reserved", "reserved", reservation.pk),
    ]
    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
def test_d5_a_unit_is_read_from_one_snapshot_through_the_api(api_client, api_clock, monkeypatch):
    """The view opens no transaction (no ATOMIC_REQUESTS), so the read sets its own snapshot: a
    discard committed between its two queries is not half seen."""
    unit_id = create_available_unit().unit_id
    read_status = reporting.effective_status

    def discarded_between_the_two_queries(unit, **kwargs):
        committed_meanwhile(lambda: discard_unit(unit_id, "Bag damaged", FakeClock(NOW)))
        return read_status(unit, **kwargs)

    monkeypatch.setattr(reporting, "effective_status", discarded_between_the_two_queries)
    body = api_client.get(f"/api/units/{unit_id}/").json()

    assert body["status"] == "available"
    assert [event["reason"] for event in body["events"]] == ["donation_registered"]


@pytest.mark.django_db(transaction=True)
def test_d11_a_unit_read_shows_nothing_written_after_its_as_of(api_client, monkeypatch):
    """Codex's counterexample: the read takes 08:00:00 and a discard at 08:00:01 commits before
    its first query. The read fixes its snapshot before taking its instant, so it shows neither
    the discard nor the status the discard explains."""
    unit_id = create_available_unit().unit_id
    one_second_later = FakeClock(AT + timedelta(seconds=1))
    read_clock = CommitRightAfterReading(
        AT, lambda: discard_unit(unit_id, "Bag damaged", one_second_later)
    )
    monkeypatch.setattr(clock, "now", read_clock)

    body = api_client.get(f"/api/units/{unit_id}/").json()

    assert instant(body["as_of"]) == AT
    assert [instant(event["occurred_at"]) for event in body["events"]] == [AT]
    assert body["status"] == "available"
    assert read_clock.calls == 1
    # The next read sees the discard.
    monkeypatch.setattr(clock, "now", one_second_later)
    assert api_client.get(f"/api/units/{unit_id}/").json()["status"] == "discarded"


def test_an_unknown_unit_is_not_found(api_client, api_clock):
    response = api_client.get("/api/units/U-NONE/")
    assert (response.status_code, code(response)) == (404, "UNIT_NOT_FOUND")
    assert response.json()["error"]["details"] == {"unit_id": "U-NONE"}


def test_a_unit_s_events_are_read_in_their_canonical_order(api_client, api_clock):
    """The same instant for two events (#47): the id breaks the tie."""
    api_client.post("/api/donations/", donation(collected_on="2026-11-01"), format="json")
    events = api_client.get("/api/units/U-API-1/").json()["events"]
    assert [e["reason"] for e in events] == ["donation_registered", "expired"]
    assert events[0]["occurred_at"] == events[1]["occurred_at"]
    assert events[0]["id"] < events[1]["id"]


def test_the_api_reports_instants_with_the_local_offset(api_client, api_clock):
    """Instants are stored in UTC and shown in America/Santiago, with their offset."""
    api_clock.current = NOW + timedelta(minutes=30)
    body = api_client.post("/api/donations/", donation(), format="json").json()
    assert body["created_at"] == "2026-12-16T10:30:00-03:00"
