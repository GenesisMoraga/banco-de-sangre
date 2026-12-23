"""Weekly red cell order recommendation (plan section 9): a deterministic, explainable estimate
from the recent demand, the stock still usable at the end of the week and the R7 threshold. No
prediction model: with little history it is a weak estimate, and the result says how much history
it rests on."""

from datetime import date, timedelta
from typing import Final

# The history window: today and the 27 days before it.
HISTORY_DAYS: Final = 28
# The week the recommendation covers, from today.
HORIZON_DAYS: Final = 7


def history_start(today: date) -> date:
    """The first local day of the history window [today - 27, today]."""
    return today - timedelta(days=HISTORY_DAYS - 1)


def observed_days(first_request_on: date | None, today: date) -> int:
    """Calendar days from the first request of the window to today, both included: days without
    requests count as zero demand. No request in the window: 0."""
    if first_request_on is None:
        return 0
    if first_request_on > today:
        raise ValueError("The first request of the window cannot be after today.")
    return (today - first_request_on).days + 1


def weekly_demand(requested_units: int, observed_days: int) -> int:
    """The units requested per observed day, times 7, rounded up; 0 without history."""
    if observed_days == 0:
        return 0
    # Integer ceiling of requested_units * 7 / observed_days: no float rounding.
    return -(-requested_units * HORIZON_DAYS // observed_days)


def recommend_weekly_order(weekly_demand: int, threshold: int, usable_units: int) -> int:
    """Units to order so that, after the week's demand, the stock still reaches its threshold:
    weekly demand + threshold - units usable at the end of the week, never negative."""
    return max(0, weekly_demand + threshold - usable_units)
