"""Error codes (UPPER_SNAKE): the contract the API will expose (plan section 8)."""

from enum import StrEnum


class ErrorCode(StrEnum):
    UNSUPPORTED_COMPONENT = "UNSUPPORTED_COMPONENT"
    UNKNOWN_FACILITY = "UNKNOWN_FACILITY"
    CLOCK_REGRESSION = "CLOCK_REGRESSION"
    REQUEST_ID_CONFLICT = "REQUEST_ID_CONFLICT"
    INVENTORY_BUSY = "INVENTORY_BUSY"


class BusinessRuleViolation(Exception):
    """A precondition of an operation does not hold: it raises and nothing is written."""

    def __init__(self, code: ErrorCode, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
