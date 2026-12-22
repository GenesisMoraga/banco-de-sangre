"""#10: PostgreSQL constraints of a request's recorded outcome (plan section 3).

Each case lists every constraint its row violates, derived from the approved rules: PostgreSQL
reports only one, and some rules overlap (an outcome already bounds the reserved quantity).
"""

import pytest

from blood_bank.tests.builders import create_request
from blood_bank.tests.integrity import assert_violates

pytestmark = pytest.mark.django_db

FIELDS = (
    "outcome",
    "rejection_reason",
    "allow_partial",
    "requested_quantity",
    "available_compatible_units",
    "reserved_quantity",
)


def outcome(*values):
    return dict(zip(FIELDS, values, strict=True))


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(outcome("fulfilled", None, False, 2, 2, 2), id="fulfilled, all available"),
        pytest.param(outcome("fulfilled", None, False, 2, 5, 2), id="fulfilled, units to spare"),
        pytest.param(outcome("fulfilled", None, True, 2, 5, 2), id="fulfilled, partial allowed"),
        pytest.param(
            outcome("partially_fulfilled", None, True, 30, 12, 12), id="30 requested, 12 reserved"
        ),
        pytest.param(
            outcome("rejected", "no_compatible_units", False, 1, 0, 0), id="none compatible"
        ),
        pytest.param(
            outcome("rejected", "no_compatible_units", True, 30, 0, 0),
            id="none compatible, partial allowed",
        ),
        pytest.param(
            outcome("rejected", "insufficient_compatible_units", False, 30, 12, 0),
            id="all or nothing, 12 of 30",
        ),
    ],
)
def test_r6_every_approved_outcome_is_accepted(row):
    create_request(**row)


@pytest.mark.parametrize(
    ("row", "constraints"),
    [
        pytest.param(
            outcome("fulfilled", None, False, 0, 0, 0),
            {"requested_at_least_one"},
            id="nothing requested",
        ),
        pytest.param(
            outcome("fulfilled", None, False, 2, 5, 3),
            {"reserved_within_requested", "fulfilled_coherent"},
            id="more reserved than requested",
        ),
        pytest.param(
            outcome("rejected", "no_compatible_units", False, 1, 0, -1),
            {"reserved_within_requested", "rejected_coherent"},
            id="negative reserved",
        ),
        pytest.param(
            outcome("fulfilled", None, False, 2, 1, 2),
            {"reserved_within_available"},
            id="more reserved than available",
        ),
    ],
)
def test_quantities_are_bounded(row, constraints):
    assert_violates(lambda: create_request(**row), *(f"bloodrequest_{c}" for c in constraints))


@pytest.mark.parametrize(
    ("row", "constraints"),
    [
        pytest.param(
            outcome("fulfilled", None, False, 2, 5, 1),
            {"fulfilled_coherent"},
            id="fulfilled with fewer units",
        ),
        pytest.param(
            outcome("fulfilled", "no_compatible_units", False, 1, 1, 1),
            {"fulfilled_coherent", "no_compatible_units_coherent"},
            id="fulfilled with a rejection reason",
        ),
        pytest.param(
            outcome("partially_fulfilled", None, False, 30, 12, 12),
            {"partially_fulfilled_coherent"},
            id="partial without allow_partial",
        ),
        pytest.param(
            outcome("partially_fulfilled", None, True, 2, 2, 2),
            {"partially_fulfilled_coherent"},
            id="partial with every unit",
        ),
        pytest.param(
            outcome("partially_fulfilled", None, True, 30, 0, 0),
            {"partially_fulfilled_coherent"},
            id="partial with no unit",
        ),
        pytest.param(
            outcome("partially_fulfilled", None, True, 30, 12, 10),
            {"partially_fulfilled_coherent"},
            id="partial leaving available units",
        ),
        pytest.param(
            outcome("partially_fulfilled", "insufficient_compatible_units", True, 30, 12, 12),
            {"partially_fulfilled_coherent", "insufficient_compatible_units_coherent"},
            id="partial with a rejection reason",
        ),
        pytest.param(
            outcome("rejected", "insufficient_compatible_units", False, 30, 12, 12),
            {"rejected_coherent"},
            id="rejected with reserved units",
        ),
        pytest.param(
            outcome("rejected", None, False, 1, 0, 0),
            {"rejected_coherent"},
            id="rejected without a reason (NULL)",
        ),
    ],
)
def test_the_outcome_matches_the_quantities_and_the_reason(row, constraints):
    assert_violates(lambda: create_request(**row), *(f"bloodrequest_{c}" for c in constraints))


@pytest.mark.parametrize(
    ("row", "constraints"),
    [
        pytest.param(
            outcome("rejected", "no_compatible_units", False, 5, 3, 0),
            {"no_compatible_units_coherent"},
            id="no compatible units, but 3 available",
        ),
        pytest.param(
            outcome("rejected", "insufficient_compatible_units", False, 30, 0, 0),
            {"insufficient_compatible_units_coherent"},
            id="insufficient, but none available",
        ),
        pytest.param(
            outcome("rejected", "insufficient_compatible_units", False, 2, 2, 0),
            {"insufficient_compatible_units_coherent"},
            id="insufficient, but enough available",
        ),
        pytest.param(
            outcome("rejected", "insufficient_compatible_units", True, 30, 12, 0),
            {"insufficient_compatible_units_coherent"},
            id="insufficient, but partial allowed",
        ),
    ],
)
def test_the_rejection_reason_matches_the_available_units(row, constraints):
    assert_violates(lambda: create_request(**row), *(f"bloodrequest_{c}" for c in constraints))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("recipient_blood_group", "AB"),
        ("component", "whole"),
        ("outcome", "accepted"),
        ("rejection_reason", "out_of_stock"),
    ],
)
def test_a_request_rejects_a_value_outside_its_enum(field, value):
    row = outcome("rejected", "no_compatible_units", False, 1, 0, 0) | {field: value}
    assert_violates(lambda: create_request(**row), f"bloodrequest_{field}_valid")
