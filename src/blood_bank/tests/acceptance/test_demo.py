"""bootstrap --demo on the original dataset (plan sections 4 and 11): the import at 08:00 and the
replay of solicitudes.jsonl (#45), the API afterwards at FIXED_NOW (#38), bootstrap repeated after
API operations (#46) and an interrupted initialization run again.

The expected figures come from two independent simulations of the replay (plan section 0), never
from the code under test.
"""

from collections import Counter
from datetime import UTC, date, datetime
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import OperationalError

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.integrations.dataset import THRESHOLDS_FILE, read_thresholds
from blood_bank.management.commands import bootstrap
from blood_bank.models import (
    BloodRequest,
    BloodUnit,
    BloodUnitEvent,
    Donor,
    HealthcareFacility,
    Reservation,
)
from blood_bank.services.reporting import alerts
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integrity import assert_invariants
from config.paths import ORIGINAL_DATASET_DIR

# FIXED_NOW of the demo: 16:00 in Santiago (UTC-3 in December), after the last request (15:00).
DEMO_NOW = datetime(2026, 12, 16, 19, 0, tzinfo=UTC)
MODELS = (Donor, HealthcareFacility, BloodUnit, BloodRequest, Reservation, BloodUnitEvent)
FINAL_STOCK = {"O-": 0, "O+": 18, "A-": 3, "A+": 5, "B-": 0, "B+": 1, "AB-": 0, "AB+": 0}


def bootstrap_demo() -> str:
    out = StringIO()
    call_command("bootstrap", demo=True, stdout=out)
    return out.getvalue()


def snapshot() -> dict[str, list[tuple]]:
    """Every row of every table, by primary key."""
    return {model.__name__: list(model.objects.order_by("pk").values_list()) for model in MODELS}


def red_cells_available() -> dict[str, int]:
    units = BloodUnit.objects.filter(component=Component.RED_CELLS, status="available")
    counts = Counter(units.values_list("blood_group", flat=True))
    return {group.value: counts[group.value] for group in BloodGroup}


def assert_the_replayed_dataset() -> None:
    assert BloodUnit.objects.count() == 200
    assert Donor.objects.count() == 80
    assert Reservation.objects.filter(origin="legacy_import").count() == 14
    assert BloodRequest.objects.count() == 35
    assert BloodRequest.objects.filter(outcome="fulfilled").count() == 34
    rejected = BloodRequest.objects.exclude(outcome="fulfilled")
    assert list(rejected.values_list("request_id", "outcome", "rejection_reason")) == [
        ("REQ-0031", "rejected", "no_compatible_units")
    ]
    assert Reservation.objects.filter(origin="request").count() == 57
    assert red_cells_available() == FINAL_STOCK
    # The 16 units the file lists as available or reserved but expired on 16-12 are discarded
    # once, and none stays available or ends reserved (R5).
    assert BloodUnitEvent.objects.filter(reason="expired").count() == 16
    expired = BloodUnit.objects.filter(expires_on__lte=date(2026, 12, 16))
    assert not expired.filter(status__in=["available", "reserved"]).exists()
    assert_invariants()


@pytest.mark.django_db
def test_45_the_demo_imports_the_dataset_and_replays_its_requests():
    output = bootstrap_demo()

    assert_the_replayed_dataset()
    assert "40 lines, 35 evaluated (34 fulfilled, 1 rejected), 5 already registered" in output
    # Each request was processed at its own time; a retry kept the first one (R6).
    first = BloodRequest.objects.get(request_id="REQ-0001")
    assert first.processed_at == first.requested_at == datetime(2026, 12, 16, 11, 12, tzinfo=UTC)
    # At FIXED_NOW the eight groups are under their thresholds (R7).
    thresholds = read_thresholds(ORIGINAL_DATASET_DIR / THRESHOLDS_FILE)
    low_stock = alerts(FakeClock(DEMO_NOW), thresholds).low_stock
    assert {stock.blood_group.value: stock.available_units for stock in low_stock} == FINAL_STOCK


@pytest.mark.django_db
def test_46_bootstrap_again_after_api_operations_changes_nothing(api_client, settings):
    bootstrap_demo()
    settings.FIXED_NOW = DEMO_NOW
    request = api_client.post(
        "/api/blood-requests/",
        {
            "request_id": "REQ-API-1",
            "facility_id": "999003",
            "patient_id": "PAC-900",
            "patient_id_type": "7",
            "recipient_blood_group": "O+",
            "component": "red_cells",
            "requested_quantity": 1,
        },
        format="json",
    )
    assert (request.status_code, request.json()["outcome"]) == (201, "fulfilled")
    replayed = Reservation.objects.filter(origin="request", status="active").order_by("id").first()
    transfused = api_client.post(f"/api/reservations/{replayed.id}/transfuse/")
    assert transfused.status_code == 200
    unit = BloodUnit.objects.filter(status="available").order_by("unit_id").first()
    discarded = api_client.post(
        f"/api/units/{unit.unit_id}/discard/", {"reason": "Bolsa dañada"}, format="json"
    )
    assert discarded.status_code == 200
    before = snapshot()

    output = bootstrap_demo()

    assert snapshot() == before
    assert "40 lines, 0 evaluated, 40 already registered" in output
    assert_invariants()


@pytest.mark.django_db
def test_38_after_the_demo_a_transfusion_at_fixed_now_follows_the_replay(api_client, settings):
    bootstrap_demo()
    settings.FIXED_NOW = DEMO_NOW
    reservation = Reservation.objects.filter(origin="request", status="active").latest("created_at")

    response = api_client.post(f"/api/reservations/{reservation.id}/transfuse/")

    assert response.status_code == 200
    reservation.refresh_from_db()
    assert reservation.finished_at == DEMO_NOW > reservation.created_at
    assert_invariants()


@pytest.mark.django_db
def test_38_a_fixed_now_before_the_replay_is_a_clock_regression_that_writes_nothing(
    api_client, settings
):
    bootstrap_demo()
    settings.FIXED_NOW = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)  # 08:00 in Santiago
    before = snapshot()

    response = api_client.post(
        "/api/blood-requests/",
        {
            "request_id": "REQ-API-2",
            "facility_id": "999003",
            "patient_id": "PAC-901",
            "patient_id_type": "7",
            "recipient_blood_group": "A+",
            "component": "red_cells",
            "requested_quantity": 1,
        },
        format="json",
    )

    assert (response.status_code, response.json()["error"]["code"]) == (500, "CLOCK_REGRESSION")
    assert snapshot() == before


@pytest.mark.django_db
def test_an_interrupted_demo_completes_when_run_again(monkeypatch):
    """The import and each request commit on their own: a second run replays what was stored and
    evaluates the rest, with the same final state as one uninterrupted run."""
    allocate = bootstrap.allocate
    calls = 0

    def fails_on_the_twentieth_line(request, now):
        nonlocal calls
        calls += 1
        if calls == 20:
            raise OperationalError("the connection was lost")
        return allocate(request, now)

    monkeypatch.setattr(bootstrap, "allocate", fails_on_the_twentieth_line)
    with pytest.raises(OperationalError):
        bootstrap_demo()
    assert 0 < BloodRequest.objects.count() < 35
    monkeypatch.undo()

    bootstrap_demo()

    assert_the_replayed_dataset()
