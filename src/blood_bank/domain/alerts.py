"""R7: units about to expire and red cell groups with low stock."""

from collections.abc import Mapping
from datetime import date

from blood_bank.domain.blood import Component, days_until_expiration, is_expired


def is_expiring_soon(
    component: Component, expires_on: date, today: date, alert_days: Mapping[Component, int]
) -> bool:
    """R7: a unit not expired yet that expires within its component's alert window, in days."""
    return (
        not is_expired(expires_on, today)
        and days_until_expiration(expires_on, today) <= alert_days[component]
    )


def is_low_stock(available_units: int, threshold: int) -> bool:
    """R7: a red cell group whose available stock is under its threshold."""
    return available_units < threshold
