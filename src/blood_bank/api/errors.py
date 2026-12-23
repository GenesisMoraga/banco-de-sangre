"""The API's error contract: one HTTP status per error code and the uniform error body,
{"error": {"code": ..., "message": ..., "details": {...}}} (plan section 8)."""

import logging
from typing import Final

from django.http import JsonResponse
from rest_framework import exceptions
from rest_framework.response import Response

from blood_bank.errors import BusinessRuleViolation, ErrorCode
from blood_bank.services.inventory import ClockRegressionError, InventoryBusyError

logger = logging.getLogger(__name__)

STATUS_BY_CODE: Final[dict[ErrorCode, int]] = {
    ErrorCode.UNSUPPORTED_COMPONENT: 422,
    ErrorCode.UNKNOWN_FACILITY: 422,
    ErrorCode.CLOCK_REGRESSION: 500,
    ErrorCode.REQUEST_ID_CONFLICT: 409,
    ErrorCode.INVENTORY_BUSY: 503,
    ErrorCode.RESERVATION_NOT_FOUND: 404,
    ErrorCode.UNIT_NOT_FOUND: 404,
    ErrorCode.RESERVATION_NOT_ACTIVE: 409,
    ErrorCode.RESERVATION_EXPIRED: 409,
    ErrorCode.UNIT_EXPIRED: 409,
    ErrorCode.INVALID_STATE_TRANSITION: 409,
    ErrorCode.DUPLICATE_UNIT_ID: 409,
    ErrorCode.UNKNOWN_DONOR: 422,
    ErrorCode.DONOR_BLOOD_GROUP_MISMATCH: 422,
    # The collection date depends on the effective instant, so the service checks it.
    ErrorCode.COLLECTION_DATE_IN_FUTURE: 400,
    ErrorCode.REQUEST_NOT_FOUND: 404,
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.MALFORMED_REQUEST: 400,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.NOT_ACCEPTABLE: 406,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.INTERNAL_ERROR: 500,
}

# The protocol errors DRF raises before a view runs, by their code in this contract.
_DRF_CODES: Final = {
    exceptions.ParseError: ErrorCode.MALFORMED_REQUEST,
    exceptions.NotFound: ErrorCode.NOT_FOUND,
    exceptions.MethodNotAllowed: ErrorCode.METHOD_NOT_ALLOWED,
    exceptions.NotAcceptable: ErrorCode.NOT_ACCEPTABLE,
    exceptions.UnsupportedMediaType: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
}

# A lock wait is at most the inventory's lock_timeout (5 s): a retry after it finds the lock free
# unless writes keep arriving. The retry repeats the same request_id (R6).
RETRY_AFTER_SECONDS: Final = 5


def error_body(code: ErrorCode, message: str, details: dict | None = None) -> dict:
    return {"error": {"code": code.value, "message": message, "details": details or {}}}


def error_response(
    code: ErrorCode, message: str, details: dict | None = None, headers: dict | None = None
) -> Response:
    return Response(error_body(code, message, details), STATUS_BY_CODE[code], headers=headers)


def rejection_response(rejection: BusinessRuleViolation) -> Response:
    """A business rule violation, raised or returned by a service, as its HTTP error."""
    return error_response(rejection.code, rejection.message, rejection.details)


def exception_handler(exc: Exception, context: dict) -> Response:
    """DRF's EXCEPTION_HANDLER: every exception of a view becomes the uniform error body.

    Nothing is rolled back here: the services own their transactions, and a view never opens
    one, so what a service committed (the mandatory expiries) stays.
    """
    if isinstance(exc, BusinessRuleViolation):
        return rejection_response(exc)
    if isinstance(exc, InventoryBusyError):
        return error_response(exc.code, str(exc), headers={"Retry-After": str(RETRY_AFTER_SECONDS)})
    if isinstance(exc, ClockRegressionError):
        # The clock must be fixed, not the request: logged for the operators (plan section 4).
        logger.error("Inventory write refused: %s", exc)
        details = {"at": exc.at.isoformat(), "latest": exc.latest.isoformat()}
        return error_response(exc.code, str(exc), details)
    if isinstance(exc, exceptions.ValidationError):
        return error_response(
            ErrorCode.VALIDATION_ERROR, "The request has invalid fields.", _field_errors(exc)
        )
    for exception_class, code in _DRF_CODES.items():
        if isinstance(exc, exception_class):
            return error_response(code, str(exc.detail))
    # A technical error: its transaction was already rolled back. Never shown to the client.
    logger.error("Unexpected error in %s", context.get("view"), exc_info=exc)
    return error_response(ErrorCode.INTERNAL_ERROR, "An unexpected error occurred.")


def _field_errors(exc: exceptions.ValidationError) -> dict:
    detail = exc.detail
    if isinstance(detail, dict):
        return {field: [str(message) for message in messages] for field, messages in detail.items()}
    return {"non_field_errors": [str(message) for message in detail]}


def not_found(request, exception) -> JsonResponse:
    """Django's handler404: a route that does not exist, in the same error body."""
    body = error_body(ErrorCode.NOT_FOUND, f"No route for {request.path}.")
    return JsonResponse(body, status=STATUS_BY_CODE[ErrorCode.NOT_FOUND])
