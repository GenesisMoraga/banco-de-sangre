"""blood_bank.clock: the only source of the current time."""

from datetime import UTC, datetime

from blood_bank import clock


def test_now_is_the_current_instant_in_utc():
    before = datetime.now(UTC)
    current = clock.now()
    after = datetime.now(UTC)
    assert current.utcoffset().total_seconds() == 0
    assert before <= current <= after
