"""Alerts (R7) and the donor call list (R8) through the API, with the thresholds file of
DATASET_DIR. Reads at the API's instant: effective statuses, nothing written."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from blood_bank import clock
from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.services.donations import DonationInput, register_donation
from blood_bank.tests.builders import create_available_unit, create_donor, create_reserved_unit
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integration.test_reads import CommitRightAfterReading
from blood_bank.tests.integrity import stored_rows

pytestmark = pytest.mark.django_db

# The fake clock's instant: 10:00 on 16-12 in Santiago (UTC-3).
NOW = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
GROUPS = ("O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+")


@pytest.fixture
def stock_thresholds(settings, tmp_path):
    """Writes umbrales.json, in the original format, into a DATASET_DIR of its own: a threshold
    of 0 (never low) for every group not given."""

    def write(**by_group: int) -> None:
        content = {
            "componente": "globulos_rojos",
            "umbral_stock_disponible_por_grupo": {g: by_group.get(g, 0) for g in GROUPS},
            "alerta_vencimiento_dias": {"globulos_rojos": 3, "plasma": 3, "plaquetas": 1},
        }
        (tmp_path / "umbrales.json").write_text(json.dumps(content), encoding="utf-8")
        settings.DATASET_DIR = tmp_path

    return write


def instant(text: str) -> datetime:
    return datetime.fromisoformat(text)


def test_r7_alerts_report_the_units_about_to_expire_and_the_groups_in_low_stock(
    api_client, api_clock, stock_thresholds
):
    stock_thresholds(**{"O-": 3, "O+": 1})
    create_available_unit(unit_id="R-1", blood_group="O-", expires_on=date(2026, 12, 18))
    create_available_unit(unit_id="R-2", blood_group="O-", expires_on=date(2026, 12, 26))
    create_available_unit(
        unit_id="P-1", blood_group="A+", component="platelets", expires_on=date(2026, 12, 17)
    )
    # Expired today (R5): neither about to expire nor in stock.
    create_available_unit(unit_id="X-1", blood_group="O+", expires_on=date(2026, 12, 16))
    create_reserved_unit(unit_id="R-9", blood_group="O+", expires_on=date(2026, 12, 19))
    before = stored_rows()

    response = api_client.get("/api/alerts/")

    assert response.status_code == 200
    body = response.json()
    assert instant(body["as_of"]) == NOW
    assert body["expiring_units"] == [
        {
            "unit_id": "P-1",
            "blood_group": "A+",
            "component": "platelets",
            "expires_on": "2026-12-17",
            "status": "available",
            "days_left": 1,
        },
        {
            "unit_id": "R-1",
            "blood_group": "O-",
            "component": "red_cells",
            "expires_on": "2026-12-18",
            "status": "available",
            "days_left": 2,
        },
        {
            "unit_id": "R-9",
            "blood_group": "O+",
            "component": "red_cells",
            "expires_on": "2026-12-19",
            "status": "reserved",
            "days_left": 3,
        },
    ]
    assert body["low_stock"] == [
        {"blood_group": "O-", "available_units": 2, "threshold": 3},
        {"blood_group": "O+", "available_units": 0, "threshold": 1},
    ]
    assert stored_rows() == before


def test_r7_a_group_at_its_threshold_is_not_in_alert(api_client, api_clock, stock_thresholds):
    stock_thresholds(**{"O-": 1})
    create_available_unit(blood_group="O-")
    assert api_client.get("/api/alerts/").json()["low_stock"] == []


def donors_of_o_positive():
    """On 16-12, 90 days back is 17-09 (R8)."""
    create_donor(donor_id="D-2", blood_group="O+", last_donation_on=date(2026, 9, 17))
    create_donor(donor_id="D-1", blood_group="O+", last_donation_on=date(2026, 8, 1))
    create_donor(donor_id="D-3", blood_group="O+", last_donation_on=date(2026, 9, 18))
    create_donor(donor_id="D-4", blood_group="O+", last_donation_on=date(2026, 1, 1), deferred=True)
    create_donor(donor_id="D-5", blood_group="O-", last_donation_on=date(2026, 1, 1))


def test_r8_the_call_list_gives_the_eligible_donors_in_order_and_the_group_stock(
    api_client, api_clock, stock_thresholds
):
    """#37: + is encoded as %2B in a query string."""
    stock_thresholds(**{"O+": 2})
    donors_of_o_positive()
    create_available_unit(blood_group="O+")
    before = stored_rows()

    response = api_client.get("/api/donors/call-list/?blood_group=O%2B")

    assert response.status_code == 200
    body = response.json()
    assert instant(body.pop("as_of")) == NOW
    assert body == {
        "blood_group": "O+",
        "group_in_low_stock_alert": True,
        "available_units": 1,
        "threshold": 2,
        "donors": [
            {"donor_id": "D-1", "last_donation_on": "2026-08-01"},
            {"donor_id": "D-2", "last_donation_on": "2026-09-17"},
        ],
    }
    assert stored_rows() == before


def test_r8_the_call_list_of_a_group_not_in_alert_is_still_given(
    api_client, api_clock, stock_thresholds
):
    stock_thresholds()
    donors_of_o_positive()

    body = api_client.get("/api/donors/call-list/?blood_group=O-").json()

    assert (body["group_in_low_stock_alert"], body["donors"]) == (
        False,
        [{"donor_id": "D-5", "last_donation_on": "2026-01-01"}],
    )


def test_37_a_plus_sign_not_encoded_is_a_400_that_says_how_to_encode_it(
    api_client, api_clock, stock_thresholds
):
    """An unencoded + reaches the server as a space: "O+" arrives as "O "."""
    stock_thresholds()

    response = api_client.get("/api/donors/call-list/?blood_group=O+")

    assert response.status_code == 400
    failure = response.json()["error"]
    assert failure["code"] == "VALIDATION_ERROR"
    assert "%2B" in failure["details"]["blood_group"][0]


@pytest.mark.parametrize("query", ["", "?blood_group=", "?blood_group=X", "?blood_group=o-"])
def test_the_call_list_needs_a_known_blood_group(api_client, api_clock, stock_thresholds, query):
    stock_thresholds()
    response = api_client.get(f"/api/donors/call-list/{query}")
    assert response.status_code == 400
    assert list(response.json()["error"]["details"]) == ["blood_group"]


def donation_one_second_after(read_at: datetime, **fields):
    """A write for CommitRightAfterReading: an O- red cell donation one second after read_at."""
    donation = DonationInput(
        unit_id="N-1",
        blood_group=BloodGroup.O_NEG,
        component=Component.RED_CELLS,
        collected_on=date(2026, 12, 15),
        **fields,
    )
    return lambda: register_donation(donation, FakeClock(read_at + timedelta(seconds=1)))


@pytest.mark.django_db(transaction=True)
def test_d11_alerts_show_nothing_written_after_their_as_of(
    api_client, stock_thresholds, monkeypatch
):
    """A donation commits one second after the read took its instant: O- stays in alert at
    as_of, with the stock it had then."""
    stock_thresholds(**{"O-": 2})
    create_available_unit(blood_group="O-")
    read_clock = CommitRightAfterReading(NOW, donation_one_second_after(NOW))
    monkeypatch.setattr(clock, "now", read_clock)

    body = api_client.get("/api/alerts/").json()

    assert instant(body["as_of"]) == NOW
    assert body["low_stock"] == [{"blood_group": "O-", "available_units": 1, "threshold": 2}]
    assert read_clock.calls == 1


@pytest.mark.django_db(transaction=True)
def test_d11_the_call_list_shows_nothing_written_after_its_as_of(
    api_client, stock_thresholds, monkeypatch
):
    """D-5 donates one second after the read took its instant: at as_of they are still eligible
    and the group still has its earlier stock."""
    stock_thresholds(**{"O-": 2})
    donors_of_o_positive()
    create_available_unit(blood_group="O-")
    read_clock = CommitRightAfterReading(NOW, donation_one_second_after(NOW, donor_id="D-5"))
    monkeypatch.setattr(clock, "now", read_clock)

    body = api_client.get("/api/donors/call-list/?blood_group=O-").json()

    assert instant(body.pop("as_of")) == NOW
    assert body == {
        "blood_group": "O-",
        "group_in_low_stock_alert": True,
        "available_units": 1,
        "threshold": 2,
        "donors": [{"donor_id": "D-5", "last_donation_on": "2026-01-01"}],
    }
    assert read_clock.calls == 1
