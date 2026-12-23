"""Weekly order recommendation (plan section 9, #43, #44): window, observed days, rounding."""

from datetime import date

import pytest

from blood_bank.domain.replenishment import (
    history_start,
    observed_days,
    recommend_weekly_order,
    weekly_demand,
)

TODAY = date(2026, 12, 16)


def test_the_history_window_is_today_and_the_27_days_before():
    assert history_start(TODAY) == date(2026, 11, 19)


@pytest.mark.parametrize(
    ("first", "expected"),
    [(None, 0), (TODAY, 1), (date(2026, 12, 6), 11), (date(2026, 11, 19), 28)],
)
def test_observed_days_are_calendar_days_from_the_first_request(first, expected):
    assert observed_days(first, TODAY) == expected


def test_a_first_request_after_today_is_an_error():
    with pytest.raises(ValueError):
        observed_days(date(2026, 12, 17), TODAY)


@pytest.mark.parametrize(
    ("requested", "days", "expected"),
    [
        (0, 0, 0),  # no history
        (0, 5, 0),  # history without demand
        (1, 1, 7),
        (35, 1, 245),
        (7, 7, 7),  # exact
        (1, 7, 1),
        (10, 28, 3),  # 2.5 rounds up
        (1, 28, 1),  # 0.25 rounds up
        (4, 11, 3),  # 2.54...
        (28, 28, 7),
    ],
)
def test_the_weekly_demand_rounds_up_the_daily_rate_times_seven(requested, days, expected):
    assert weekly_demand(requested, days) == expected


@pytest.mark.parametrize(
    ("demand", "threshold", "usable", "expected"),
    [
        (0, 10, 0, 10),  # no history, no stock: up to the threshold
        (0, 10, 4, 6),  # no history: only what reaches the threshold
        (7, 10, 5, 12),
        (7, 10, 17, 0),  # exactly enough
        (3, 10, 40, 0),  # never negative
        (245, 25, 17, 253),
    ],
)
def test_the_order_covers_the_week_and_keeps_the_threshold(demand, threshold, usable, expected):
    assert recommend_weekly_order(demand, threshold, usable) == expected
