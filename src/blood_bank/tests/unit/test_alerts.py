"""R7: expiry and low stock alerts. Thresholds are data, as in umbrales.json."""

from datetime import date

import pytest

from blood_bank.domain.alerts import is_expiring_soon, is_low_stock
from blood_bank.domain.blood import Component

TODAY = date(2026, 12, 16)
# R7: 3 days or less for red cells and plasma, 1 day or less for platelets.
ALERT_DAYS = {Component.RED_CELLS: 3, Component.PLASMA: 3, Component.PLATELETS: 1}


@pytest.mark.parametrize(
    ("component", "expires_on", "expected"),
    [
        pytest.param(Component.RED_CELLS, date(2026, 12, 17), True, id="red cells, 1 day"),
        pytest.param(Component.RED_CELLS, date(2026, 12, 19), True, id="red cells, 3 days"),
        pytest.param(Component.RED_CELLS, date(2026, 12, 20), False, id="red cells, 4 days"),
        pytest.param(Component.RED_CELLS, TODAY, False, id="red cells, expires today"),
        pytest.param(Component.RED_CELLS, date(2026, 12, 10), False, id="red cells, expired"),
        pytest.param(Component.PLASMA, date(2026, 12, 18), True, id="plasma, 2 days"),
        pytest.param(Component.PLASMA, date(2026, 12, 19), True, id="plasma, 3 days"),
        pytest.param(Component.PLASMA, date(2026, 12, 20), False, id="plasma, 4 days"),
        pytest.param(Component.PLASMA, TODAY, False, id="plasma, expires today"),
        pytest.param(Component.PLATELETS, date(2026, 12, 17), True, id="platelets, 1 day"),
        pytest.param(Component.PLATELETS, date(2026, 12, 18), False, id="platelets, 2 days"),
        pytest.param(Component.PLATELETS, TODAY, False, id="platelets, expires today"),
    ],
)
def test_r7_expiring_soon_within_the_component_window(component, expires_on, expected):
    assert is_expiring_soon(component, expires_on, TODAY, ALERT_DAYS) is expected


def test_r7_the_expiry_window_comes_from_the_given_thresholds():
    two_days_for_platelets = {**ALERT_DAYS, Component.PLATELETS: 2}

    assert is_expiring_soon(Component.PLATELETS, date(2026, 12, 18), TODAY, two_days_for_platelets)


@pytest.mark.parametrize(
    ("available_units", "threshold", "expected"),
    [
        pytest.param(9, 10, True, id="under"),
        pytest.param(10, 10, False, id="equal"),
        pytest.param(11, 10, False, id="over"),
        pytest.param(0, 2, True, id="none left"),
        # With the cases above, no fixed constant can stand in for the given threshold.
        pytest.param(2, 2, False, id="equal to another threshold"),
        pytest.param(11, 12, True, id="under another threshold"),
    ],
)
def test_r7_low_stock_strictly_under_the_threshold(available_units, threshold, expected):
    assert is_low_stock(available_units, threshold) is expected
