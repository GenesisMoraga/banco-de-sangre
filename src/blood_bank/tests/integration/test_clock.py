"""blood_bank.clock: the only source of the current time."""

from datetime import UTC, date, datetime

import pytest
from django.core.exceptions import ImproperlyConfigured

from blood_bank import clock
from config.settings import fixed_now


def test_now_is_the_current_instant_in_utc():
    before = datetime.now(UTC)
    current = clock.now()
    after = datetime.now(UTC)
    assert current.utcoffset().total_seconds() == 0
    assert before <= current <= after


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        # Santiago is UTC-3 in December: its 16-12 ends at 03:00 UTC on 17-12.
        (datetime(2026, 12, 17, 2, 59, 59, 999999, tzinfo=UTC), date(2026, 12, 16)),
        (datetime(2026, 12, 17, 3, 0, tzinfo=UTC), date(2026, 12, 17)),
        # UTC-4 in winter (July).
        (datetime(2026, 7, 1, 3, 59, tzinfo=UTC), date(2026, 6, 30)),
        (datetime(2026, 7, 1, 4, 0, tzinfo=UTC), date(2026, 7, 1)),
    ],
)
def test_the_business_date_of_an_instant_is_its_date_in_santiago(at, expected):
    assert clock.local_date(at) == expected


def test_local_date_rejects_a_naive_instant():
    with pytest.raises(ValueError):
        clock.local_date(datetime(2026, 12, 16, 23, 0))  # noqa: DTZ001


def test_fixed_now_freezes_the_clock(settings):
    """The demo's FIXED_NOW (plan section 4): every caller of clock.now gets that instant."""
    settings.FIXED_NOW = datetime(2026, 12, 16, 19, 0, tzinfo=UTC)
    assert clock.now() == datetime(2026, 12, 16, 19, 0, tzinfo=UTC)


@pytest.mark.parametrize("value", [None, ""])
def test_without_fixed_now_the_clock_is_real(value):
    assert fixed_now(value) is None


def test_fixed_now_is_read_from_its_iso_value():
    assert fixed_now("2026-12-16T16:00:00-03:00") == datetime(2026, 12, 16, 19, 0, tzinfo=UTC)


@pytest.mark.parametrize("value", ["2026-12-16T16:00:00", "16:00", "tomorrow"])
def test_a_fixed_now_without_offset_or_invalid_is_a_configuration_error(value):
    with pytest.raises(ImproperlyConfigured):
        fixed_now(value)
