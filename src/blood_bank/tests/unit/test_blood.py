"""R1 and R5: shelf life and expiry.

Expected dates were computed by hand and checked with GNU date, never with the code under test.
"""

from datetime import date

import pytest

from blood_bank.domain.blood import Component, days_until_expiration, expiration_date, is_expired

RED_CELLS, PLATELETS, PLASMA = Component.RED_CELLS, Component.PLATELETS, Component.PLASMA


@pytest.mark.parametrize(
    ("component", "collected_on", "expected"),
    [
        pytest.param(RED_CELLS, date(2026, 11, 5), date(2026, 12, 17), id="red cells CA4"),
        pytest.param(RED_CELLS, date(2026, 11, 1), date(2026, 12, 13), id="red cells CA6"),
        pytest.param(RED_CELLS, date(2026, 12, 20), date(2027, 1, 31), id="red cells year"),
        pytest.param(RED_CELLS, date(2027, 2, 1), date(2027, 3, 15), id="red cells feb"),
        pytest.param(RED_CELLS, date(2028, 2, 1), date(2028, 3, 14), id="red cells leap"),
        pytest.param(PLATELETS, date(2026, 12, 12), date(2026, 12, 17), id="platelets CA4"),
        pytest.param(PLATELETS, date(2026, 12, 29), date(2027, 1, 3), id="platelets year"),
        pytest.param(PLATELETS, date(2027, 2, 26), date(2027, 3, 3), id="platelets feb"),
        pytest.param(PLATELETS, date(2028, 2, 26), date(2028, 3, 2), id="platelets leap"),
        pytest.param(PLASMA, date(2026, 10, 12), date(2027, 10, 12), id="plasma year"),
        pytest.param(PLASMA, date(2027, 3, 1), date(2028, 2, 29), id="plasma to feb 29"),
        pytest.param(PLASMA, date(2027, 6, 1), date(2028, 5, 31), id="plasma leap"),
    ],
)
def test_r1_expiration_date_adds_the_component_shelf_life(component, collected_on, expected):
    assert expiration_date(component, collected_on) == expected


@pytest.mark.parametrize(
    ("expires_on", "today", "expected"),
    [
        pytest.param(date(2026, 12, 17), date(2026, 12, 16), False, id="day before"),
        pytest.param(date(2026, 12, 17), date(2026, 12, 17), True, id="expiry date"),
        pytest.param(date(2026, 12, 17), date(2026, 12, 18), True, id="day after"),
        pytest.param(date(2027, 1, 1), date(2026, 12, 31), False, id="day before, year change"),
        pytest.param(date(2027, 1, 1), date(2027, 1, 1), True, id="expiry date, year change"),
        pytest.param(date(2027, 3, 1), date(2027, 2, 28), False, id="day before, month change"),
        pytest.param(date(2028, 2, 29), date(2028, 2, 28), False, id="day before feb 29"),
        pytest.param(date(2028, 2, 29), date(2028, 2, 29), True, id="expiry date feb 29"),
        pytest.param(date(2028, 2, 29), date(2028, 3, 1), True, id="day after feb 29"),
    ],
)
def test_r5_a_unit_is_expired_from_its_expiry_date_on(expires_on, today, expected):
    assert is_expired(expires_on, today) is expected


@pytest.mark.parametrize(
    ("expires_on", "today", "expected"),
    [
        pytest.param(date(2026, 12, 17), date(2026, 12, 16), 1, id="day before"),
        pytest.param(date(2026, 12, 17), date(2026, 12, 17), 0, id="expiry date"),
        pytest.param(date(2026, 12, 17), date(2026, 12, 18), -1, id="day after"),
        pytest.param(date(2027, 1, 2), date(2026, 12, 30), 3, id="year change"),
        pytest.param(date(2028, 3, 1), date(2028, 2, 28), 2, id="through feb 29"),
        pytest.param(date(2027, 3, 1), date(2027, 2, 28), 1, id="no feb 29"),
    ],
)
def test_days_until_expiration_counts_calendar_days(expires_on, today, expected):
    assert days_until_expiration(expires_on, today) == expected
