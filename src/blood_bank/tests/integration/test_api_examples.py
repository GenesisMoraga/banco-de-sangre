"""D10: the OpenAPI examples run as documented on the original dataset, at the demo's instants:
imported at 08:00 on 16-12, used from 16:00 (plan section 4). Every payload, identifier and
expected response is read from the generated schema, never copied here; the expectations are
what the documentation promises."""

from datetime import datetime, timedelta, timezone

import pytest

from blood_bank import clock
from blood_bank.integrations.dataset import read_dataset
from blood_bank.services.dataset_import import import_dataset
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integrity import assert_invariants
from config.paths import ORIGINAL_DATASET_DIR

# America/Santiago in December.
SANTIAGO = timezone(timedelta(hours=-3))

DONATIONS = "/api/donations/"
REQUESTS = "/api/blood-requests/"


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 16, hour, minute, tzinfo=SANTIAGO)


class Examples:
    """The examples of the OpenAPI document, by operation and name as the document keys them."""

    def __init__(self, schema: dict) -> None:
        self._paths = schema["paths"]

    def request(self, path: str, method: str, name: str) -> dict:
        body = self._paths[path][method]["requestBody"]["content"]["application/json"]
        return self._value(body, name, f"{method} {path} request")

    def response(self, path: str, method: str, status: int, name: str) -> dict:
        body = self._paths[path][method]["responses"][str(status)]["content"]["application/json"]
        return self._value(body, name, f"{method} {path} {status}")

    @staticmethod
    def _value(content: dict, name: str, where: str) -> dict:
        examples = content.get("examples", {})
        assert name in examples, f"{where} documents no example {name!r}"
        return examples[name]["value"]


@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_d10_the_examples_run_as_documented_on_the_original_dataset(api_client, monkeypatch):
    """A fresh demo database: the identifiers in the examples are those it assigns."""
    import_dataset(read_dataset(ORIGINAL_DATASET_DIR), FakeClock(at(8)))
    examples = Examples(api_client.get("/api/schema/?format=json").json())
    api_clock = FakeClock(at(16))
    monkeypatch.setattr(clock, "now", api_clock)

    def post(path: str, body: dict | None = None):
        return api_client.post(path, body, format="json")

    donation = post(DONATIONS, examples.request(DONATIONS, "post", "Donacion"))
    assert (donation.status_code, donation.json()) == (
        201,
        examples.response(DONATIONS, "post", 201, "Registrada"),
    )

    request = examples.request(REQUESTS, "post", "Solicitud")
    fulfilled = post(REQUESTS, request)
    assert (fulfilled.status_code, fulfilled.json()) == (
        201,
        examples.response(REQUESTS, "post", 201, "Reservada"),
    )
    api_clock.advance(timedelta(minutes=5))
    replayed = post(REQUESTS, request)
    assert (replayed.status_code, replayed.json()) == (
        200,
        examples.response(REQUESTS, "post", 200, "Reintento"),
    )
    rejected = post(REQUESTS, examples.request(REQUESTS, "post", "SinStock"))
    assert (rejected.status_code, rejected.json()) == (
        201,
        examples.response(REQUESTS, "post", 201, "Rechazada"),
    )

    api_clock.advance(timedelta(minutes=5))
    detail_path = "/api/blood-requests/{request_id}/"
    detail = api_client.get(f"{REQUESTS}{request['request_id']}/")
    assert (detail.status_code, detail.json()) == (
        200,
        examples.response(detail_path, "get", 200, "Solicitud"),
    )
    [reservation] = fulfilled.json()["reservations"]
    unit = api_client.get(f"/api/units/{reservation['unit_id']}/")
    assert (unit.status_code, unit.json()) == (
        200,
        examples.response("/api/units/{unit_id}/", "get", 200, "Unidad"),
    )
    alerts = api_client.get("/api/alerts/")
    assert (alerts.status_code, alerts.json()) == (
        200,
        examples.response("/api/alerts/", "get", 200, "Alertas"),
    )
    call_list = examples.response("/api/donors/call-list/", "get", 200, "Convocatoria")
    response = api_client.get("/api/donors/call-list/", {"blood_group": call_list["blood_group"]})
    assert (response.status_code, response.json()) == (200, call_list)

    api_clock.advance(timedelta(minutes=20))
    transfuse_path = "/api/reservations/{reservation_id}/transfuse/"
    transfused = post(f"/api/reservations/{reservation['id']}/transfuse/")
    assert (transfused.status_code, transfused.json()) == (
        200,
        examples.response(transfuse_path, "post", 200, "Transfundida"),
    )

    api_clock.advance(timedelta(minutes=15))
    discard_path = "/api/units/{unit_id}/discard/"
    discarded_event = examples.response(discard_path, "post", 200, "Descartada")
    discarded = post(
        f"/api/units/{discarded_event['unit_id']}/discard/",
        examples.request(discard_path, "post", "Baja"),
    )
    assert (discarded.status_code, discarded.json()) == (200, discarded_event)
    assert_invariants()
