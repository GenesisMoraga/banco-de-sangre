"""The OpenAPI document and its Swagger UI (plan section 8)."""

import pytest
from django.core.management import call_command

pytestmark = pytest.mark.django_db

OPERATIONS = {
    ("/api/donations/", "post"),
    ("/api/blood-requests/", "post"),
    ("/api/blood-requests/{request_id}/", "get"),
    ("/api/reservations/{reservation_id}/transfuse/", "post"),
    ("/api/units/{unit_id}/", "get"),
    ("/api/units/{unit_id}/discard/", "post"),
    ("/api/alerts/", "get"),
    ("/api/donors/call-list/", "get"),
    ("/api/replenishment/weekly/", "get"),
}


def test_the_schema_is_valid_openapi_without_generator_warnings(tmp_path):
    """drf-spectacular's own check: --fail-on-warn turns any guess it had to make into an error."""
    call_command(
        "spectacular", "--validate", "--fail-on-warn", "--file", str(tmp_path / "schema.yaml")
    )


def test_the_schema_documents_every_operation_in_spanish_with_its_errors(schema):
    assert set(operations(schema)) == OPERATIONS
    for operation in operations(schema).values():
        assert operation["summary"] and operation["description"]
        # Every operation documents the uniform error body, with examples.
        errors = [r for status, r in operation["responses"].items() if status >= "400"]
        assert errors
        for response in errors:
            content = response["content"]["application/json"]
            assert content["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
            assert content["examples"]


# The operations that read a JSON body, and the writes that take the inventory lock.
WITH_A_BODY = {
    ("/api/donations/", "post"),
    ("/api/blood-requests/", "post"),
    ("/api/units/{unit_id}/discard/", "post"),
}
WRITES = WITH_A_BODY | {("/api/reservations/{reservation_id}/transfuse/", "post")}


@pytest.fixture
def schema(api_client) -> dict:
    return api_client.get("/api/schema/?format=json").json()


def operations(schema: dict) -> dict[tuple[str, str], dict]:
    return {
        (path, method): operation
        for path, methods in schema["paths"].items()
        for method, operation in methods.items()
    }


def test_d13_every_operation_has_a_success_example(schema):
    for key, operation in operations(schema).items():
        success = [r for status, r in operation["responses"].items() if status < "300"]
        assert success, key
        assert all(r["content"]["application/json"].get("examples") for r in success), key


def test_d13_every_operation_with_a_body_has_a_body_example_and_documents_malformed_json(schema):
    for key in WITH_A_BODY:
        operation = operations(schema)[key]
        assert operation["requestBody"]["content"]["application/json"]["examples"], key
        bad_request = operation["responses"]["400"]["content"]["application/json"]
        codes = {e["value"]["error"]["code"] for e in bad_request["examples"].values()}
        assert "MALFORMED_REQUEST" in codes, key


def test_d13_a_busy_inventory_answer_documents_its_retry_after_header(schema):
    busy = {key for key, operation in operations(schema).items() if "503" in operation["responses"]}
    assert busy == WRITES
    for key in busy:
        headers = operations(schema)[key]["responses"]["503"].get("headers", {})
        assert headers.get("Retry-After", {}).get("schema") == {"type": "integer"}, key


def test_d13_every_example_has_the_fields_of_its_schema(schema):
    """Responses have every field of their serializer; request bodies only known ones, with
    every required one."""

    def resolve(node: dict) -> dict:
        while "$ref" in node:
            node = schema["components"]["schemas"][node["$ref"].split("/")[-1]]
        return node

    def check(value, node: dict, where: str, response: bool) -> None:
        node = resolve(node)
        if isinstance(value, list) and "items" in node:
            for item in value:
                check(item, node["items"], where, response)
        elif isinstance(value, dict) and "properties" in node:
            fields, known = set(value), set(node["properties"])
            assert fields == known if response else fields <= known, (where, fields ^ known)
            assert set(node.get("required", ())) <= fields, where
            for name, item in value.items():
                check(item, node["properties"][name], f"{where}.{name}", response)

    for key, operation in operations(schema).items():
        body = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
        for name, example in body.get("examples", {}).items():
            check(example["value"], body["schema"], f"{key} {name}", response=False)
        for status, answer in operation["responses"].items():
            content = answer["content"]["application/json"]
            for name, example in content.get("examples", {}).items():
                check(example["value"], content["schema"], f"{key} {status} {name}", True)


def test_each_validation_error_example_names_fields_of_its_own_operation(schema):
    """Codex's P3 (stage 10): a shared example named a field other operations do not have."""
    components = schema["components"]["schemas"]
    for (path, method), operation in operations(schema).items():
        response = operation["responses"].get("400")
        if response is None:
            continue
        examples = response["content"]["application/json"]["examples"]
        details = examples["VALIDATIONERROR"]["value"]["error"]["details"]
        fields = {parameter["name"] for parameter in operation.get("parameters", [])}
        if "requestBody" in operation:
            body = operation["requestBody"]["content"]["application/json"]["schema"]
            fields |= set(components[body["$ref"].rsplit("/", 1)[1]]["properties"])
        assert details, (path, method)
        assert set(details) <= fields, (path, method, set(details), fields)


def test_swagger_ui_is_served(api_client):
    response = api_client.get("/api/docs/")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
