"""read_requests: the lines of solicitudes.jsonl, validated and translated (plan section 4)."""

import json
from collections import Counter
from datetime import UTC, datetime

import pytest

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.integrations.dataset import (
    REQUESTS_FILE,
    DatasetError,
    RequestRecord,
    read_requests,
)
from config.paths import ORIGINAL_DATASET_DIR

LINE = {
    "request_id": "REQ-1",
    "establecimiento_deis": 999003,
    "paciente_id": "PAC-1",
    "tipo_identificador": 7,
    "receptor_grupo": "O-",
    "componente": "globulos_rojos",
    "cantidad": 2,
    "fecha_hora": "2026-12-16 08:12",
}


def write_lines(tmp_path, *lines: str, prefix: bytes = b"") -> object:
    path = tmp_path / REQUESTS_FILE
    path.write_bytes(prefix + "".join(f"{line}\n" for line in lines).encode())
    return path


def test_the_original_file_has_40_lines_35_requests_and_5_retries():
    records = read_requests(ORIGINAL_DATASET_DIR / REQUESTS_FILE)
    assert len(records) == 40
    counts = Counter(record.request_id for record in records)
    assert len(counts) == 35
    assert sum(count - 1 for count in counts.values()) == 5
    # Each retry repeats its request but for the time, 2 minutes later (R6).
    for request_id in (key for key, count in counts.items() if count > 1):
        first, retry = (record for record in records if record.request_id == request_id)
        assert (retry.requested_at - first.requested_at).total_seconds() == 120
        assert {**vars(retry), "requested_at": None} == {**vars(first), "requested_at": None}


def test_a_line_becomes_a_record_with_text_codes_and_a_santiago_time():
    records = read_requests(ORIGINAL_DATASET_DIR / REQUESTS_FILE)
    assert records[0] == RequestRecord(
        request_id="REQ-0001",
        facility_id="999003",
        patient_id="PAC-501",
        patient_id_type="7",
        recipient_blood_group=BloodGroup.AB_POS,
        component=Component.RED_CELLS,
        quantity=1,
        # 08:12 in Santiago, UTC-3 in December.
        requested_at=datetime(2026, 12, 16, 11, 12, tzinfo=UTC),
    )


def test_a_bom_is_accepted(tmp_path):
    path = write_lines(tmp_path, json.dumps(LINE), prefix=b"\xef\xbb\xbf")
    assert read_requests(path)[0].request_id == "REQ-1"


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ("{not json", None),
        ("[1, 2]", None),
        ("", None),
        (json.dumps({k: v for k, v in LINE.items() if k != "cantidad"}), "cantidad"),
        (json.dumps(LINE | {"extra": 1}), "extra"),
        (json.dumps(LINE | {"cantidad": 0}), "cantidad"),
        (json.dumps(LINE | {"cantidad": "2"}), "cantidad"),
        (json.dumps(LINE | {"cantidad": True}), "cantidad"),
        (json.dumps(LINE | {"request_id": 5}), "request_id"),
        (json.dumps(LINE | {"request_id": " "}), "request_id"),
        (json.dumps(LINE | {"establecimiento_deis": 1.5}), "establecimiento_deis"),
        (json.dumps(LINE | {"receptor_grupo": "0-"}), "receptor_grupo"),
        (json.dumps(LINE | {"componente": "sangre"}), "componente"),
        (json.dumps(LINE | {"fecha_hora": "2026-12-16T08:12"}), "fecha_hora"),
        (json.dumps(LINE | {"fecha_hora": "2026-12-16 25:00"}), "fecha_hora"),
        (json.dumps(LINE | {"fecha_hora": "2026-12-16"}), "fecha_hora"),
        # D16: an id its URL cannot address, as the API refuses it.
        (json.dumps(LINE | {"request_id": "A/01"}), "request_id"),
        (json.dumps(LINE | {"request_id": "."}), "request_id"),
        (json.dumps(LINE | {"request_id": ".."}), "request_id"),
        # D17: beyond a PostgreSQL integer, as the API refuses it.
        (json.dumps(LINE | {"cantidad": 2_147_483_648}), "cantidad"),
    ],
)
def test_an_invalid_line_stops_the_reading_with_its_line_and_field(tmp_path, line, field):
    path = write_lines(tmp_path, json.dumps(LINE), line)
    with pytest.raises(DatasetError) as error:
        read_requests(path)
    assert (error.value.file, error.value.line, error.value.field) == (REQUESTS_FILE, 2, field)


@pytest.mark.parametrize(
    "fields",
    [
        {"request_id": "U.1"},
        {"request_id": "..."},
        {"request_id": "A?B#C%D"},
        {"cantidad": 2_147_483_647},
    ],
)
def test_d16_d17_the_limits_the_api_accepts_are_read(tmp_path, fields):
    [record] = read_requests(write_lines(tmp_path, json.dumps(LINE | fields)))
    assert (record.request_id, record.quantity) == (
        fields.get("request_id", "REQ-1"),
        fields.get("cantidad", 2),
    )
