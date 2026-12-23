"""Maintenance (#32): the due expiries persisted by run_expirations() and run_maintenance.

Correctness never depends on it: every write and read applies the expiries itself. It only makes
the stored statuses converge.
"""

from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection

from blood_bank import clock
from blood_bank.management.commands import run_maintenance
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services import inventory
from blood_bank.services.inventory import InventoryBusyError, run_expirations
from blood_bank.tests.builders import AT, create_available_unit, create_reserved_unit
from blood_bank.tests.concurrency import (
    TIMEOUT_SECONDS,
    Worker,
    other_client_sessions,
    wait_until,
)
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db

HOLD_END = AT + timedelta(hours=24)
# Later than every hold end and expiry date of inventory().
PROCESSED = HOLD_END + timedelta(hours=1)


def inventory_due() -> dict[str, str]:
    """One unit of each case; each value is the status the unit must end in."""
    return {
        create_available_unit(expires_on=date(2026, 12, 17)).unit_id: "discarded",
        create_available_unit().unit_id: "available",
        create_reserved_unit(reserved_at=AT).unit_id: "available",
        create_reserved_unit(origin="legacy_import", reserved_at=AT).unit_id: "available",
        # R5 before R2: the hold is also over.
        create_reserved_unit(reserved_at=AT, expires_on=date(2026, 12, 17)).unit_id: "discarded",
        # Made later: its hold is still current.
        create_reserved_unit(reserved_at=PROCESSED - timedelta(hours=2)).unit_id: "reserved",
    }


def statuses() -> dict[str, str]:
    return dict(BloodUnit.objects.values_list("unit_id", "status"))


def test_32_the_due_expiries_are_persisted_once_at_the_processing_instant():
    expected = inventory_due()

    events = run_expirations(FakeClock(PROCESSED))

    assert statuses() == expected
    assert len(events) == 4
    assert {event.occurred_at for event in events} == {PROCESSED}
    closed = Reservation.objects.exclude(status="active")
    assert sorted(closed.values_list("status", flat=True)) == [
        "expired",
        "expired",
        "unit_discarded",
    ]
    assert set(closed.values_list("finished_at", flat=True)) == {PROCESSED}
    assert_invariants()

    before = stored_rows()
    assert run_expirations(FakeClock(PROCESSED + timedelta(hours=1))) == []
    assert stored_rows() == before


def test_a_technical_failure_rolls_back_every_expiry(monkeypatch):
    inventory_due()
    before = stored_rows()
    save = BloodUnitEvent.save
    written = []

    def fail_on_the_second_event(event, **kwargs):
        written.append(event)
        if len(written) == 2:
            event.reason = "not_a_reason"
        save(event, **kwargs)

    monkeypatch.setattr(BloodUnitEvent, "save", fail_on_the_second_event)
    with pytest.raises(IntegrityError):
        run_expirations(FakeClock(PROCESSED))

    monkeypatch.undo()
    assert stored_rows() == before


def maintain(*args: str) -> str:
    out = StringIO()
    call_command("run_maintenance", *args, stdout=out)
    return out.getvalue()


def test_the_command_persists_the_due_expiries_and_reports_them(monkeypatch):
    expected = inventory_due()
    monkeypatch.setattr(clock, "now", FakeClock(PROCESSED))

    output = maintain()

    assert statuses() == expected
    assert "2 units discarded, 2 reservations released" in output
    assert_invariants()


class StopLoop(Exception):
    pass


def holds_no_advisory_lock() -> bool:
    """No advisory lock held by this session."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
        )
        return cursor.fetchone()[0] == 0


@pytest.mark.django_db(transaction=True)
def test_the_loop_waits_between_runs_outside_any_transaction_and_lock(monkeypatch):
    """Real commits: inside a test transaction the lock would last until the test ends."""
    expected = inventory_due()
    instants = iter([PROCESSED, PROCESSED + timedelta(minutes=1)])
    monkeypatch.setattr(clock, "now", lambda: next(instants))
    waits = []

    def sleep(seconds: float) -> None:
        assert not connection.in_atomic_block
        assert holds_no_advisory_lock()
        waits.append(seconds)
        if len(waits) == 2:
            raise StopLoop

    monkeypatch.setattr(run_maintenance.time, "sleep", sleep)
    with pytest.raises(StopLoop):
        maintain("--loop", "--interval", "30")

    assert waits == [30, 30]
    assert statuses() == expected


@pytest.mark.django_db(transaction=True)
def test_a_busy_inventory_fails_a_single_run_and_is_retried_by_the_loop(monkeypatch):
    """Real commits: the loop closes its connection between runs (D8)."""
    calls = []

    def busy_once(now):
        calls.append(now)
        if len(calls) == 1:
            raise InventoryBusyError("The inventory is busy; retry the operation.")
        return []

    monkeypatch.setattr(run_maintenance, "run_expirations", busy_once)
    with pytest.raises(CommandError, match="busy"):
        maintain()

    calls.clear()
    waits = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise StopLoop

    monkeypatch.setattr(run_maintenance.time, "sleep", sleep)
    with pytest.raises(StopLoop):
        maintain("--loop")
    assert len(calls) == 2
    assert waits == [60, 60]


@pytest.mark.parametrize("interval", ["0", "-5", "nan", "inf", "-inf"])
def test_the_loop_interval_is_positive_and_finite_before_anything_runs(interval):
    create_available_unit(expires_on=date(2026, 12, 16))
    before = stored_rows()

    with pytest.raises(CommandError):
        maintain("--loop", "--interval", interval)

    assert stored_rows() == before


def terminate_other_sessions() -> None:
    """What a server does to idle sessions (idle_session_timeout): end them, from another one."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = current_database() AND backend_type = 'client backend'"
            " AND pid <> pg_backend_pid()"
        )
    wait_until(lambda: other_client_sessions() == 0, "the other sessions to end")


@pytest.mark.django_db(transaction=True)
def test_d8_the_loop_keeps_no_idle_connection_for_the_server_to_close(monkeypatch):
    inventory_due()
    instants = iter([PROCESSED, PROCESSED + timedelta(minutes=1)])
    monkeypatch.setattr(clock, "now", lambda: next(instants))
    waits = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise StopLoop
        worker = Worker(terminate_other_sessions)
        worker.start()
        worker.join(TIMEOUT_SECONDS)
        worker.value()

    monkeypatch.setattr(run_maintenance.time, "sleep", sleep)
    with pytest.raises(StopLoop):
        output = StringIO()
        call_command("run_maintenance", "--loop", stdout=output)

    # The second run, after the server ended the idle sessions, ran and reported.
    assert output.getvalue().count("Maintenance:") == 2


def test_run_expirations_uses_the_inventory_transaction(monkeypatch):
    opened = []
    real = inventory.inventory_transaction

    def spy(now):
        opened.append(now)
        return real(now)

    monkeypatch.setattr(inventory, "inventory_transaction", spy)
    run_expirations(FakeClock(PROCESSED))
    assert len(opened) == 1
