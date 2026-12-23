"""Readers of the original dataset files: they validate every record and translate it to internal
types. Nothing is written here, and an invalid record stops the reading with a DatasetError.
"""

import csv
import io
import json
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final

from django.utils import timezone

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import UnitStatus
from blood_bank.integrations.mappings import BLOOD_GROUPS, COMPONENTS, UNIT_STATUSES, YES_NO
from blood_bank.models import CODE_LENGTH, ID_LENGTH, MAX_INTEGER, NAME_LENGTH, is_url_segment

UNITS_FILE: Final = "unidades.csv"
DONORS_FILE: Final = "donantes.csv"
FACILITIES_FILE: Final = "establecimientos.csv"
THRESHOLDS_FILE: Final = "umbrales.json"
REQUESTS_FILE: Final = "solicitudes.jsonl"

_UNIT_COLUMNS: Final = ("unidad_id", "grupo", "componente", "fecha_extraccion", "estado")
_DONOR_COLUMNS: Final = ("donante_id", "grupo", "fecha_ultima_donacion", "diferido")
_FACILITY_COLUMNS: Final = (
    "codigo_deis",
    "nombre",
    "region_codigo",
    "comuna_codigo",
    "servicio_salud_codigo",
)
_CODE_LIST_COLUMNS: Final = ("Código", "Valor")
_THRESHOLDS_COMPONENT: Final = "componente"
_STOCK_THRESHOLDS: Final = "umbral_stock_disponible_por_grupo"
_EXPIRY_ALERT_DAYS: Final = "alerta_vencimiento_dias"
# The files' date format (LEEME.txt): date.fromisoformat alone also accepts other ISO forms.
_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LOCAL_TIME: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}")
_REQUEST_KEYS: Final = (
    "request_id",
    "establecimiento_deis",
    "paciente_id",
    "tipo_identificador",
    "receptor_grupo",
    "componente",
    "cantidad",
    "fecha_hora",
)
_REQUEST_CODES: Final = ("establecimiento_deis", "tipo_identificador")
_REQUEST_QUANTITY: Final = "cantidad"


class DatasetError(Exception):
    """An original file cannot be read or holds an invalid record."""

    def __init__(
        self, file: str, problem: str, *, line: int | None = None, field: str | None = None
    ) -> None:
        location = [file]
        if line is not None:
            location.append(f"line {line}")
        if field is not None:
            location.append(f"field {field}")
        super().__init__(f"{', '.join(location)}: {problem}")
        self.file = file
        self.line = line
        self.field = field


@dataclass(frozen=True)
class DonorRecord:
    donor_id: str
    blood_group: BloodGroup
    last_donation_on: date
    deferred: bool


@dataclass(frozen=True)
class FacilityRecord:
    deis_code: str
    name: str
    region_code: str
    commune_code: str
    health_service_code: str


@dataclass(frozen=True)
class UnitRecord:
    """A unit as the inventory lists it; its expiry is the domain's to compute (R1)."""

    unit_id: str
    blood_group: BloodGroup
    component: Component
    collected_on: date
    status: UnitStatus


@dataclass(frozen=True)
class Dataset:
    donors: tuple[DonorRecord, ...]
    facilities: tuple[FacilityRecord, ...]
    units: tuple[UnitRecord, ...]


@dataclass(frozen=True)
class RequestRecord:
    """A line of solicitudes.jsonl. A request_id may repeat: the repeated line is a client retry
    (R6), which the reader keeps for the services to answer."""

    request_id: str
    facility_id: str
    patient_id: str
    patient_id_type: str
    recipient_blood_group: BloodGroup
    component: Component
    quantity: int
    # When the client asked: the file's local time, in settings.TIME_ZONE (America/Santiago).
    requested_at: datetime


@dataclass(frozen=True)
class Thresholds:
    """The configurable thresholds of R7, as umbrales.json gives them."""

    # Red cell units available per group under which the group is in low stock.
    stock_by_group: Mapping[BloodGroup, int]
    # Days before its expiry date from which a unit of each component is about to expire.
    expiry_alert_days: Mapping[Component, int]


@dataclass(frozen=True)
class _Row:
    """One record of a file, with the line it ends on; its values are still the file's text."""

    file: str
    line: int
    values: dict[str, str]

    def error(self, field: str, problem: str) -> DatasetError:
        return DatasetError(self.file, problem, line=self.line, field=field)

    def text(self, field: str, max_length: int | None = None) -> str:
        # Taken as written, never as a number: identifiers and codes keep their leading zeros.
        value = self.values[field]
        if not value.strip():
            raise self.error(field, f"empty value {value!r}")
        if "\x00" in value:
            raise self.error(field, f"value {value!r} contains a NUL character")
        if max_length is not None and len(value) > max_length:
            raise self.error(field, f"value {value!r} is longer than {max_length} characters")
        return value

    def date(self, field: str) -> date:
        value = self.values[field]
        if _DATE.fullmatch(value):
            with suppress(ValueError):
                return date.fromisoformat(value)
        raise self.error(field, f"invalid date {value!r}, expected YYYY-MM-DD")

    def local_time(self, field: str) -> datetime:
        """A YYYY-MM-DD HH:MM time in settings.TIME_ZONE, as an aware instant."""
        value = self.values[field]
        if _LOCAL_TIME.fullmatch(value):
            with suppress(ValueError):
                return timezone.make_aware(datetime.fromisoformat(value))
        raise self.error(field, f"invalid time {value!r}, expected YYYY-MM-DD HH:MM")

    def choice[T](self, field: str, mapping: Mapping[str, T]) -> T:
        value = self.values[field]
        if value not in mapping:
            expected = ", ".join(mapping)
            raise self.error(field, f"unknown value {value!r}, expected one of {expected}")
        return mapping[value]


def read_dataset(directory: Path) -> Dataset:
    """Read and validate the donor, facility and unit files of directory."""
    return Dataset(
        donors=_read(directory / DONORS_FILE, _DONOR_COLUMNS, "donante_id", _donor),
        facilities=_read(directory / FACILITIES_FILE, _FACILITY_COLUMNS, "codigo_deis", _facility),
        units=_read(directory / UNITS_FILE, _UNIT_COLUMNS, "unidad_id", _unit),
    )


def read_thresholds(path: Path) -> Thresholds:
    """Read and validate the R7 thresholds: the red cell stock threshold of every group and the
    expiry alert days of every component, each a whole number from 0 up. The rules that use
    them live in the domain."""
    file = path.name
    try:
        data = json.loads(_decode(path))
    except json.JSONDecodeError as error:
        raise DatasetError(file, f"invalid JSON ({error.msg})", line=error.lineno) from error
    if not isinstance(data, dict):
        raise DatasetError(file, "expected a JSON object")
    _check_keys(file, None, data, (_THRESHOLDS_COMPONENT, _STOCK_THRESHOLDS, _EXPIRY_ALERT_DAYS))
    component = data[_THRESHOLDS_COMPONENT]
    # R7 counts the stock of red cells only.
    if not isinstance(component, str) or COMPONENTS.get(component) != Component.RED_CELLS:
        raise DatasetError(
            file,
            f"unknown value {component!r}, the stock thresholds are for red cells",
            field=_THRESHOLDS_COMPONENT,
        )
    return Thresholds(
        stock_by_group=_counts(file, _STOCK_THRESHOLDS, data[_STOCK_THRESHOLDS], BLOOD_GROUPS),
        expiry_alert_days=_counts(file, _EXPIRY_ALERT_DAYS, data[_EXPIRY_ALERT_DAYS], COMPONENTS),
    )


def read_requests(path: Path) -> tuple[RequestRecord, ...]:
    """Read and validate every line of a requests file (JSON Lines), in the file's order."""
    file = path.name
    records = []
    for line, text in enumerate(_decode(path).splitlines(), start=1):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise DatasetError(file, f"invalid JSON ({error.msg})", line=line) from error
        if not isinstance(data, dict):
            raise DatasetError(file, "expected a JSON object", line=line)
        problems = [key for key in _REQUEST_KEYS if key not in data]
        problems += [key for key in data if key not in _REQUEST_KEYS]
        if problems:
            raise DatasetError(file, "missing or unexpected key", line=line, field=problems[0])
        records.append(_request(file, line, data))
    return tuple(records)


def _request(file: str, line: int, data: dict) -> RequestRecord:
    values = {}
    for key, value in data.items():
        # The codes are JSON numbers in the file and text everywhere else.
        if key in _REQUEST_CODES and type(value) is int:
            value = str(value)
        if key != _REQUEST_QUANTITY and not isinstance(value, str):
            raise DatasetError(file, f"expected text, found {value!r}", line=line, field=key)
        values[key] = value
    quantity = data[_REQUEST_QUANTITY]
    # bool is an int in Python, never a quantity here.
    if type(quantity) is not int or not 1 <= quantity <= MAX_INTEGER:
        raise DatasetError(
            file,
            f"invalid value {quantity!r}, expected a whole number from 1 to {MAX_INTEGER}",
            line=line,
            field=_REQUEST_QUANTITY,
        )
    row = _Row(file, line, values)
    request_id = row.text("request_id", ID_LENGTH)
    # The API addresses a request by its id (GET /blood-requests/{request_id}/).
    if not is_url_segment(request_id):
        raise row.error("request_id", f"value {request_id!r} cannot be part of a URL (/, . or ..)")
    return RequestRecord(
        request_id=request_id,
        facility_id=row.text("establecimiento_deis", CODE_LENGTH),
        patient_id=row.text("paciente_id", ID_LENGTH),
        patient_id_type=row.text("tipo_identificador", CODE_LENGTH),
        recipient_blood_group=row.choice("receptor_grupo", BLOOD_GROUPS),
        component=row.choice("componente", COMPONENTS),
        quantity=quantity,
        requested_at=row.local_time("fecha_hora"),
    )


def _counts[T](file: str, field: str, value: object, mapping: Mapping[str, T]) -> dict[T, int]:
    """A JSON object with exactly the keys of mapping, each a whole number from 0 up."""
    if not isinstance(value, dict):
        raise DatasetError(file, f"expected a JSON object, found {value!r}", field=field)
    _check_keys(file, field, value, mapping)
    counts = {}
    for key, count in value.items():
        # bool is an int in Python, never a count here.
        if type(count) is not int or count < 0:
            raise DatasetError(
                file,
                f"invalid value {count!r}, expected a whole number from 0 up",
                field=f"{field}.{key}",
            )
        counts[mapping[key]] = count
    return counts


def _check_keys(file: str, parent: str | None, found: dict, expected: Collection[str]) -> None:
    """found has exactly the expected keys; an error names the first one missing or unexpected."""
    problems = [(key, "missing") for key in expected if key not in found]
    problems += [(key, "unexpected key") for key in found if key not in expected]
    if problems:
        key, problem = problems[0]
        raise DatasetError(file, problem, field=key if parent is None else f"{parent}.{key}")


def read_code_list(path: Path) -> dict[str, str]:
    """An official N231 list (UTF-8 with BOM, ';', columns Código;Valor): its values by code."""
    entries = _read(path, _CODE_LIST_COLUMNS, "Código", _code_entry, delimiter=";")
    return dict(entries)


def _donor(row: _Row) -> DonorRecord:
    return DonorRecord(
        donor_id=row.text("donante_id", ID_LENGTH),
        blood_group=row.choice("grupo", BLOOD_GROUPS),
        last_donation_on=row.date("fecha_ultima_donacion"),
        deferred=row.choice("diferido", YES_NO),
    )


def _facility(row: _Row) -> FacilityRecord:
    return FacilityRecord(
        deis_code=row.text("codigo_deis", CODE_LENGTH),
        name=row.text("nombre", NAME_LENGTH),
        region_code=row.text("region_codigo", CODE_LENGTH),
        commune_code=row.text("comuna_codigo", CODE_LENGTH),
        health_service_code=row.text("servicio_salud_codigo", CODE_LENGTH),
    )


def _unit(row: _Row) -> UnitRecord:
    return UnitRecord(
        unit_id=row.text("unidad_id", ID_LENGTH),
        blood_group=row.choice("grupo", BLOOD_GROUPS),
        component=row.choice("componente", COMPONENTS),
        collected_on=row.date("fecha_extraccion"),
        status=row.choice("estado", UNIT_STATUSES),
    )


def _code_entry(row: _Row) -> tuple[str, str]:
    return row.text("Código", CODE_LENGTH), row.text("Valor")


def _read[R](
    path: Path,
    columns: tuple[str, ...],
    key: str,
    build: Callable[[_Row], R],
    *,
    delimiter: str = ",",
) -> tuple[R, ...]:
    """Every record of a file, validated and built; the key column must not repeat."""
    records = []
    lines_by_key: dict[str, int] = {}
    for row in _rows(path, columns, delimiter):
        records.append(build(row))
        value = row.values[key]
        if value in lines_by_key:
            raise row.error(key, f"repeated value {value!r}, already on line {lines_by_key[value]}")
        lines_by_key[value] = row.line
    return tuple(records)


def _rows(path: Path, columns: tuple[str, ...], delimiter: str) -> Iterator[_Row]:
    """The records of a CSV file whose header names exactly columns, in any order."""
    # strict: malformed quoting is an error, never a silently different value ("U3"X as U3X).
    reader = csv.DictReader(
        io.StringIO(_decode(path), newline=""), delimiter=delimiter, strict=True
    )
    try:
        header = reader.fieldnames or []
        if sorted(header) != sorted(columns):
            found = ", ".join(header) or "none"
            raise DatasetError(
                path.name, f"expected the columns {', '.join(columns)}, found {found}", line=1
            )
        for values in reader:
            # DictReader keeps extra fields under None and fills missing ones with None.
            if None in values or None in values.values():
                raise DatasetError(
                    path.name, f"expected {len(columns)} fields", line=reader.line_num
                )
            yield _Row(path.name, reader.line_num, values)
    except csv.Error as error:
        # The parser's own count: DictReader updates its line_num only after a valid row.
        line = reader.reader.line_num
        raise DatasetError(path.name, f"malformed CSV ({error})", line=line) from error


def _decode(path: Path) -> str:
    """The whole text of a file: UTF-8, with or without a BOM."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise DatasetError(path.name, f"the file cannot be read ({error.strerror})") from error
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        # error.start counts from the start of error.object, which leaves the BOM out.
        line = error.object.count(b"\n", 0, error.start) + 1
        raise DatasetError(path.name, "the text is not valid UTF-8", line=line) from error
