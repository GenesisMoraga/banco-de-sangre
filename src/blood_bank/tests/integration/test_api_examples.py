"""D10: the OpenAPI examples run as documented on the database make up leaves: bootstrap --demo
(the original dataset imported at 08:00 on 16-12 and its requests replayed), then the API at
FIXED_NOW, 16:00 (plan section 4). Every payload, identifier and expected response is read from
the generated schema, never copied here; the expectations are what the documentation promises.
The reservation to transfuse is the one the request answered, as an evaluator would take it."""

from datetime import UTC, datetime
from io import StringIO

import pytest
from django.core.management import call_command

from blood_bank.tests.integrity import assert_invariants

# The demo's FIXED_NOW: 16:00 in Santiago (UTC-3 in December).
DEMO_NOW = datetime(2026, 12, 16, 19, 0, tzinfo=UTC)

DONATIONS = "/api/donations/"
REQUESTS = "/api/blood-requests/"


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
def test_d10_the_examples_run_as_documented_after_make_up(api_client, settings):
    """A fresh demo database: the identifiers in the examples are those it assigns."""
    call_command("bootstrap", demo=True, stdout=StringIO())
    settings.FIXED_NOW = DEMO_NOW
    examples = Examples(api_client.get("/api/schema/?format=json").json())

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
    weekly = api_client.get("/api/replenishment/weekly/")
    assert (weekly.status_code, weekly.json()) == (
        200,
        examples.response("/api/replenishment/weekly/", "get", 200, "Semanal"),
    )
    call_list = examples.response("/api/donors/call-list/", "get", 200, "Convocatoria")
    response = api_client.get("/api/donors/call-list/", {"blood_group": call_list["blood_group"]})
    assert (response.status_code, response.json()) == (200, call_list)

    transfuse_path = "/api/reservations/{reservation_id}/transfuse/"
    transfused = post(f"/api/reservations/{reservation['id']}/transfuse/")
    assert (transfused.status_code, transfused.json()) == (
        200,
        examples.response(transfuse_path, "post", 200, "Transfundida"),
    )

    discard_path = "/api/units/{unit_id}/discard/"
    discarded_event = examples.response(discard_path, "post", 200, "Descartada")
    discarded = post(
        f"/api/units/{discarded_event['unit_id']}/discard/",
        examples.request(discard_path, "post", "Baja"),
    )
    assert (discarded.status_code, discarded.json()) == (200, discarded_event)
    assert_invariants()
