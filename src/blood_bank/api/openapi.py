"""The OpenAPI documentation that is not in the serializers: the error responses of each
operation, with one example per error code, the success examples and the Retry-After header
(plan section 8)."""

from collections import defaultdict
from typing import Final

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse

from blood_bank.api.errors import RETRY_AFTER_SECONDS, STATUS_BY_CODE, error_body
from blood_bank.api.serializers import ErrorResponseSerializer
from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import ReservationStatus, UnitStatus
from blood_bank.errors import ErrorCode

# The value lists that name each domain enum once in the schema (ENUM_NAME_OVERRIDES in the
# settings): drf-spectacular matches (value, label) pairs, and every field labels with the value.
BLOOD_GROUPS: Final = [group.value for group in BloodGroup]
COMPONENTS: Final = [component.value for component in Component]
UNIT_STATUSES: Final = [status.value for status in UnitStatus]
RESERVATION_STATUSES: Final = [status.value for status in ReservationStatus]

# Summary in Spanish, then the message and details the API answers (messages are in English).
_ERROR_EXAMPLES: Final[dict[ErrorCode, tuple[str, str, dict]]] = {
    ErrorCode.UNSUPPORTED_COMPONENT: (
        "Componente fuera de alcance",
        "Only red cell requests are supported, not platelets.",
        {"component": "platelets"},
    ),
    ErrorCode.UNKNOWN_FACILITY: (
        "Establecimiento inexistente",
        "Facility 999999 does not exist.",
        {"facility_id": "999999"},
    ),
    ErrorCode.CLOCK_REGRESSION: (
        "El reloj está antes del último instante registrado",
        "The effective instant 2026-12-16T11:00:00+00:00 precedes the latest recorded instant "
        "2026-12-16T18:00:00+00:00.",
        {"at": "2026-12-16T11:00:00+00:00", "latest": "2026-12-16T18:00:00+00:00"},
    ),
    ErrorCode.REQUEST_ID_CONFLICT: (
        "request_id ya registrado con otro contenido",
        "Request REQ-DEMO-1 was already registered with another payload.",
        {"request_id": "REQ-DEMO-1"},
    ),
    ErrorCode.INVENTORY_BUSY: (
        "Inventario ocupado: reintentar con el mismo request_id (Retry-After)",
        "The inventory is busy; retry the operation.",
        {},
    ),
    ErrorCode.RESERVATION_NOT_FOUND: (
        "Reserva inexistente",
        "Reservation 999 does not exist.",
        {"reservation_id": 999},
    ),
    ErrorCode.UNIT_NOT_FOUND: (
        "Unidad inexistente",
        "Unit U-9999 does not exist.",
        {"unit_id": "U-9999"},
    ),
    ErrorCode.RESERVATION_NOT_ACTIVE: (
        "La reserva ya no está activa",
        "Reservation 72 cannot be transfused: it is transfused.",
        {"reservation_id": 72, "status": "transfused"},
    ),
    ErrorCode.RESERVATION_EXPIRED: (
        "Terminaron las 24 h de la reserva (la liberación queda registrada)",
        "Reservation 72 cannot be transfused: its 24-hour hold is over.",
        {"reservation_id": 72, "status": "expired"},
    ),
    ErrorCode.UNIT_EXPIRED: (
        "La unidad venció (el descarte queda registrado)",
        "Reservation 72 cannot be transfused: its unit has expired.",
        {"reservation_id": 72, "status": "unit_discarded"},
    ),
    ErrorCode.INVALID_STATE_TRANSITION: (
        "La unidad ya está transfundida o descartada",
        "Unit U-1043 is transfused and cannot be discarded.",
        {"unit_id": "U-1043", "status": "transfused"},
    ),
    ErrorCode.DUPLICATE_UNIT_ID: (
        "unit_id ya registrado",
        "Unit U-2001 is already registered.",
        {"unit_id": "U-2001"},
    ),
    ErrorCode.UNKNOWN_DONOR: (
        "Donante inexistente",
        "Donor D-999 does not exist.",
        {"donor_id": "D-999"},
    ),
    ErrorCode.DONOR_BLOOD_GROUP_MISMATCH: (
        "El grupo no coincide con el del donante",
        "Donor D-10 is O-, not O+.",
        {"donor_id": "D-10", "donor_blood_group": "O-"},
    ),
    ErrorCode.COLLECTION_DATE_IN_FUTURE: (
        "Fecha de extracción futura",
        "The collection date 2026-12-17 is after today, 2026-12-16.",
        {"collected_on": "2026-12-17", "today": "2026-12-16"},
    ),
    ErrorCode.REQUEST_NOT_FOUND: (
        "Solicitud inexistente",
        "Request REQ-9999 does not exist.",
        {"request_id": "REQ-9999"},
    ),
    ErrorCode.VALIDATION_ERROR: (
        "Campos inválidos, con el detalle por campo",
        "The request has invalid fields.",
        {"requested_quantity": ["Ensure this value is greater than or equal to 1."]},
    ),
    ErrorCode.MALFORMED_REQUEST: (
        "El cuerpo no es JSON válido",
        "JSON parse error - Expecting value: line 1 column 1 (char 0)",
        {},
    ),
    ErrorCode.INTERNAL_ERROR: (
        "Error inesperado (queda en el log)",
        "An unexpected error occurred.",
        {},
    ),
}

# The VALIDATION_ERROR details of the operations whose fields differ from the default example.
INVALID_DONATION: Final = {
    "collected_on": ["Date has wrong format. Use one of these formats instead: YYYY-MM-DD."]
}
INVALID_DISCARD: Final = {"reason": ["This field may not be blank."]}
INVALID_CALL_LIST: Final = {"blood_group": ["This field is required."]}

_STATUS_DESCRIPTIONS: Final = {
    400: "Solicitud inválida.",
    404: "No existe.",
    409: "La operación no se aplicó por el estado del inventario.",
    422: "Las reglas no permiten evaluar la operación.",
    500: "Error del servidor.",
    503: "Inventario ocupado: se puede reintentar.",
}


def errors(*codes: ErrorCode, invalid: dict | None = None) -> dict[int, OpenApiResponse]:
    """The documented error responses of an operation, grouped by HTTP status. invalid: the
    details of its VALIDATION_ERROR example, with the operation's own fields."""
    by_status: dict[int, list[ErrorCode]] = defaultdict(list)
    for code in (*codes, ErrorCode.INTERNAL_ERROR):
        by_status[STATUS_BY_CODE[code]].append(code)
    return {
        status: OpenApiResponse(
            ErrorResponseSerializer,
            description=_STATUS_DESCRIPTIONS[status],
            examples=[_error_example(code, status, invalid) for code in status_codes],
        )
        for status, status_codes in by_status.items()
    }


def _error_example(code: ErrorCode, status: int, invalid: dict | None) -> OpenApiExample:
    summary, message, details = _ERROR_EXAMPLES[code]
    if code == ErrorCode.VALIDATION_ERROR and invalid is not None:
        details = invalid
    return OpenApiExample(
        code.value,
        summary=summary,
        value=error_body(code, message, details),
        response_only=True,
        status_codes=[str(status)],
    )


# The header of a 503 INVENTORY_BUSY, for the operations that take the inventory lock.
RETRY_AFTER: Final = OpenApiParameter(
    "Retry-After",
    OpenApiTypes.INT,
    OpenApiParameter.HEADER,
    response=[STATUS_BY_CODE[ErrorCode.INVENTORY_BUSY]],
    description=(
        f"Segundos antes de reintentar ({RETRY_AFTER_SECONDS}: la espera máxima del lock). "
        "Una solicitud se reintenta con el mismo request_id."
    ),
)


def success(name: str, summary: str, value: dict, status: int) -> OpenApiExample:
    return OpenApiExample(
        name, summary=summary, value=value, response_only=True, status_codes=[str(status)]
    )


def request_example(name: str, summary: str, value: dict) -> OpenApiExample:
    return OpenApiExample(name, summary=summary, value=value, request_only=True)


# --- examples ----------------------------------------------------------------------------------
# Documentation only, never read by the business logic. They follow one story on the database
# that make up leaves, which test_api_examples runs: bootstrap --demo (the dataset imported at
# 08:00 on 16-12 and its requests replayed up to 15:00), then these operations at FIXED_NOW, 16:00
# (plan section 4), in this order. Their identifiers do not exist in the dataset (REQ-DEMO-*,
# U-2001); the units, counts and generated ids (reservation, events) are the ones that database
# gives, and change after other operations.

DONATION: Final = {
    "unit_id": "U-2001",
    "blood_group": "A+",
    "component": "red_cells",
    "collected_on": "2026-12-10",
    "donor_id": "D-2",
}
DONATION_EXAMPLES: Final = [
    request_example("Donacion", "Glóbulos rojos del donante D-2 (A+)", DONATION),
    success(
        "Registrada",
        "Unidad disponible: vence 42 días después de la extracción (R1)",
        DONATION
        | {
            "expires_on": "2027-01-21",
            "status": "available",
            "created_at": "2026-12-16T16:00:00-03:00",
        },
        201,
    ),
]

REQUEST: Final = {
    "request_id": "REQ-DEMO-1",
    "facility_id": "999003",
    "patient_id": "PAC-900",
    "patient_id_type": "7",
    "recipient_blood_group": "O+",
    "component": "red_cells",
    "requested_quantity": 1,
}
_FULFILLED = {
    "request_id": "REQ-DEMO-1",
    "facility_id": "999003",
    "recipient_blood_group": "O+",
    "component": "red_cells",
    "requested_quantity": 1,
    "allow_partial": False,
    "requested_at": "2026-12-16T16:00:00-03:00",
    "processed_at": "2026-12-16T16:00:00-03:00",
    "outcome": "fulfilled",
    "rejection_reason": None,
    "reserved_quantity": 1,
    "available_compatible_units": 18,
    "shortfall": 0,
    "unfulfilled_quantity": 0,
    "as_of": "2026-12-16T16:00:00-03:00",
    "reservations": [
        {
            "id": 72,
            "unit_id": "U-1137",
            "blood_group": "O+",
            "expires_on": "2027-01-05",
            "status": "active",
            "expires_at": "2026-12-17T16:00:00-03:00",
        }
    ],
}
_REJECTED = _FULFILLED | {
    "request_id": "REQ-DEMO-2",
    "recipient_blood_group": "A-",
    "requested_quantity": 30,
    "outcome": "rejected",
    "rejection_reason": "insufficient_compatible_units",
    "reserved_quantity": 0,
    "available_compatible_units": 3,
    "shortfall": 27,
    "unfulfilled_quantity": 30,
    "reservations": [],
}
BLOOD_REQUEST_EXAMPLES: Final = [
    request_example("Solicitud", "Una unidad para un receptor O+", REQUEST),
    request_example(
        "SinStock",
        "30 unidades para un receptor A-, que recibe A- y O-",
        REQUEST
        | {
            "request_id": "REQ-DEMO-2",
            "patient_id": "PAC-901",
            "recipient_blood_group": "A-",
            "requested_quantity": 30,
        },
    ),
    success(
        "Reservada",
        "Cumplida: O+ idéntico, el que vence antes (R4)",
        _FULFILLED | {"replayed": False},
        201,
    ),
    success(
        "Rechazada",
        "Rechazada, todo o nada: 3 compatibles para 30",
        _REJECTED | {"replayed": False},
        201,
    ),
    success(
        "Reintento",
        "Reintento: el resultado original, sin escribir",
        _FULFILLED | {"replayed": True},
        200,
    ),
]
REQUEST_DETAIL_EXAMPLES: Final = [
    success(
        "Solicitud",
        "La solicitud cumplida, con su reserva vigente",
        _FULFILLED,
        200,
    )
]

UNIT_EXAMPLES: Final = [
    success(
        "Unidad",
        "La unidad reservada y su bitácora",
        {
            "unit_id": "U-1137",
            "blood_group": "O+",
            "component": "red_cells",
            "collected_on": "2026-11-24",
            "expires_on": "2027-01-05",
            "status": "reserved",
            "donor_id": None,
            "created_at": "2026-12-16T08:00:00-03:00",
            "as_of": "2026-12-16T16:00:00-03:00",
            "events": [
                {
                    "id": 137,
                    "unit_id": "U-1137",
                    "from_status": None,
                    "to_status": "available",
                    "reason": "imported",
                    "note": "",
                    "occurred_at": "2026-12-16T08:00:00-03:00",
                    "reservation_id": None,
                    "request_id": None,
                },
                {
                    "id": 275,
                    "unit_id": "U-1137",
                    "from_status": "available",
                    "to_status": "reserved",
                    "reason": "reserved",
                    "note": "",
                    "occurred_at": "2026-12-16T16:00:00-03:00",
                    "reservation_id": 72,
                    "request_id": "REQ-DEMO-1",
                },
            ],
        },
        200,
    )
]


def _expiring(
    unit_id: str, group: str, component: str, expires_on: str, days: int, status: str = "available"
) -> dict:
    return {
        "unit_id": unit_id,
        "blood_group": group,
        "component": component,
        "expires_on": expires_on,
        "status": status,
        "days_left": days,
    }


def _stock(group: str, available: int, threshold: int) -> dict:
    return {"blood_group": group, "available_units": available, "threshold": threshold}


ALERT_EXAMPLES: Final = [
    success(
        "Alertas",
        "Por vencer y grupos bajo su umbral: tras el replay, los ocho",
        {
            "as_of": "2026-12-16T16:00:00-03:00",
            "expiring_units": [
                _expiring("U-1025", "A+", "red_cells", "2026-12-17", 1, "reserved"),
                _expiring("U-1034", "AB+", "platelets", "2026-12-17", 1),
                _expiring("U-1094", "B+", "red_cells", "2026-12-17", 1, "reserved"),
                _expiring("U-1158", "O+", "platelets", "2026-12-17", 1),
                _expiring("U-1058", "A+", "red_cells", "2026-12-18", 2, "reserved"),
                _expiring("U-1156", "A+", "red_cells", "2026-12-18", 2, "reserved"),
                _expiring("U-1012", "A+", "red_cells", "2026-12-19", 3, "reserved"),
            ],
            "low_stock": [
                _stock("O-", 0, 10),
                _stock("O+", 17, 25),
                _stock("A-", 3, 8),
                _stock("A+", 6, 20),
                _stock("B-", 0, 4),
                _stock("B+", 1, 10),
                _stock("AB-", 0, 2),
                _stock("AB+", 0, 4),
            ],
        },
        200,
    )
]

CALL_LIST_EXAMPLES: Final = [
    success(
        "Convocatoria",
        "Donantes O- elegibles, el de donación más antigua primero",
        {
            "as_of": "2026-12-16T16:00:00-03:00",
            "blood_group": "O-",
            "group_in_low_stock_alert": True,
            "available_units": 0,
            "threshold": 10,
            "donors": [
                {"donor_id": "D-63", "last_donation_on": "2026-06-26"},
                {"donor_id": "D-49", "last_donation_on": "2026-06-29"},
                {"donor_id": "D-57", "last_donation_on": "2026-07-01"},
                {"donor_id": "D-10", "last_donation_on": "2026-09-10"},
                {"donor_id": "D-58", "last_donation_on": "2026-09-13"},
            ],
        },
        200,
    )
]


def _weekly(
    group: str,
    requested: int,
    reserved: int,
    demand: int,
    available: int,
    usable: int,
    threshold: int,
    recommended: int,
) -> dict:
    return {
        "blood_group": group,
        "requested_units": requested,
        "reserved_units": reserved,
        "weekly_demand": demand,
        "available_units": available,
        "usable_units": usable,
        "threshold": threshold,
        "in_low_stock_alert": available < threshold,
        "recommended_units": recommended,
    }


WEEKLY_EXAMPLES: Final = [
    success(
        "Semanal",
        "Un solo día de historial: la demanda del día por 7 (REQ-DEMO-2 pesa en A-)",
        {
            "as_of": "2026-12-16T16:00:00-03:00",
            "history_start": "2026-11-19",
            "history_end": "2026-12-16",
            "horizon_end": "2026-12-23",
            "observed_days": 1,
            "requests": 37,
            "groups": [
                _weekly("O-", 5, 4, 35, 0, 0, 10, 45),
                _weekly("O+", 12, 12, 84, 17, 17, 25, 92),
                _weekly("A-", 32, 2, 224, 3, 3, 8, 229),
                _weekly("A+", 21, 21, 147, 6, 6, 20, 161),
                _weekly("B-", 8, 8, 56, 0, 0, 4, 60),
                _weekly("B+", 5, 5, 35, 1, 1, 10, 44),
                _weekly("AB-", 1, 1, 7, 0, 0, 2, 9),
                _weekly("AB+", 5, 5, 35, 0, 0, 4, 39),
            ],
        },
        200,
    )
]

TRANSFUSION_EXAMPLES: Final = [
    success(
        "Transfundida",
        "La reserva de REQ-DEMO-1, transfundida",
        {
            "id": 72,
            "unit_id": "U-1137",
            "request_id": "REQ-DEMO-1",
            "origin": "request",
            "status": "transfused",
            "created_at": "2026-12-16T16:00:00-03:00",
            "expires_at": "2026-12-17T16:00:00-03:00",
            "finished_at": "2026-12-16T16:00:00-03:00",
        },
        200,
    )
]

DISCARD_EXAMPLES: Final = [
    request_example("Baja", "Baja de U-1001 con su motivo", {"reason": "Bolsa dañada"}),
    success(
        "Descartada",
        "El evento de la baja, con el motivo como nota",
        {
            "id": 277,
            "unit_id": "U-1001",
            "from_status": "available",
            "to_status": "discarded",
            "reason": "manual_discard",
            "note": "Bolsa dañada",
            "occurred_at": "2026-12-16T16:00:00-03:00",
            "reservation_id": None,
            "request_id": None,
        },
        200,
    ),
]
