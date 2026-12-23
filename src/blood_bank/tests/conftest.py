"""Fixtures shared by the integration and acceptance tests."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from rest_framework.test import APIClient

from blood_bank import clock
from blood_bank.tests.builders import create_facility


@dataclass
class FakeClock:
    """A controllable time provider: services call it as now() (plan section 5)."""

    current: datetime

    def __call__(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


@pytest.fixture
def fake_clock() -> FakeClock:
    # 10:00 in Santiago (UTC-3 in December) on the dataset reference date.
    return FakeClock(datetime(2026, 12, 16, 13, 0, tzinfo=UTC))


@pytest.fixture
def facility():
    return create_facility()


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def api_clock(monkeypatch, fake_clock) -> FakeClock:
    """The clock the API reads (blood_bank.clock.now), controlled by the test."""
    monkeypatch.setattr(clock, "now", fake_clock)
    return fake_clock
