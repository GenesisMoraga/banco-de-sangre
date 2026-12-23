"""Error codes (UPPER_SNAKE): the contract the API will expose (plan section 8)."""

from enum import StrEnum


class ErrorCode(StrEnum):
    UNSUPPORTED_COMPONENT = "UNSUPPORTED_COMPONENT"
    UNKNOWN_FACILITY = "UNKNOWN_FACILITY"
    CLOCK_REGRESSION = "CLOCK_REGRESSION"
    REQUEST_ID_CONFLICT = "REQUEST_ID_CONFLICT"
    INVENTORY_BUSY = "INVENTORY_BUSY"
    RESERVATION_NOT_FOUND = "RESERVATION_NOT_FOUND"
    UNIT_NOT_FOUND = "UNIT_NOT_FOUND"
    RESERVATION_NOT_ACTIVE = "RESERVATION_NOT_ACTIVE"
    RESERVATION_EXPIRED = "RESERVATION_EXPIRED"
    UNIT_EXPIRED = "UNIT_EXPIRED"
    INVALID_STATE_TRANSITION = "INVALID_STATE_TRANSITION"
    DUPLICATE_UNIT_ID = "DUPLICATE_UNIT_ID"
    UNKNOWN_DONOR = "UNKNOWN_DONOR"
    DONOR_BLOOD_GROUP_MISMATCH = "DONOR_BLOOD_GROUP_MISMATCH"
    COLLECTION_DATE_IN_FUTURE = "COLLECTION_DATE_IN_FUTURE"


class BusinessRuleViolation(Exception):
    """A precondition of an operation does not hold: it raises and nothing is written."""

    def __init__(self, code: ErrorCode, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
