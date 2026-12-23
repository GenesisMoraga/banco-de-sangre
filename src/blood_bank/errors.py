"""Error codes (UPPER_SNAKE): the contract the API exposes (plan section 8)."""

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
    REQUEST_NOT_FOUND = "REQUEST_NOT_FOUND"
    # Raised by the API layer itself: the request, not a business rule, is wrong.
    VALIDATION_ERROR = "VALIDATION_ERROR"
    MALFORMED_REQUEST = "MALFORMED_REQUEST"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    NOT_ACCEPTABLE = "NOT_ACCEPTABLE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class BusinessRuleViolation(Exception):
    """A precondition of an operation does not hold: it raises and nothing is written."""

    def __init__(self, code: ErrorCode, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
