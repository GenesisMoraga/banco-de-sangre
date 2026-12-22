"""The inventory transaction protocol, the monotonic timeline and unit transitions (plan 4-7)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import IntegrityError, connection

from blood_bank.domain.lifecycle import InvalidTransitionError
from blood_bank.management.commands.bootstrap import INITIALIZATION_LOCK_KEY
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.inventory import (
    INVENTORY_LOCK_KEY,
    ClockRegressionError,
    InventoryStateError,
    inventory_transaction,
    transition_unit,
)
from blood_bank.tests.builders import (
    AT,
    create_available_unit,
    create_event,
    create_request,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.integrity import assert_invariants, stored_rows

# 10:00 in Santiago (UTC-3 in December) on the dataset reference date.
NOON = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)


class Boom(Exception):
    pass


def inventory_lock_held_here() -> bool:
    """Whether this session holds the inventory lock (pg_locks spans the whole cluster)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 0"
            " AND objid = %s AND granted AND pid = pg_backend_pid()"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
            [INVENTORY_LOCK_KEY],
        )
        return cursor.fetchone()[0] == 1


def lock_timeout() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SHOW lock_timeout")
        return cursor.fetchone()[0]


def at(instant: datetime):
    return lambda: instant


@pytest.mark.django_db
def test_the_effective_instant_is_read_once_after_the_lock_and_gives_the_local_date():
    calls = []

    def now() -> datetime:
        calls.append(inventory_lock_held_here())
        # 23:30 in Santiago: the UTC date is already the next day.
        return datetime(2026, 12, 17, 2, 30, tzinfo=UTC)

    with inventory_transaction(now) as tx:
        assert (tx.at, tx.today) == (datetime(2026, 12, 17, 2, 30, tzinfo=UTC), date(2026, 12, 16))
        assert lock_timeout() == "5s"
    assert calls == [True]
    assert INVENTORY_LOCK_KEY != INITIALIZATION_LOCK_KEY


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("fails", [False, True], ids=["commit", "rollback"])
def test_the_lock_and_its_timeout_end_with_the_transaction(fails):
    try:
        with inventory_transaction(at(NOON)):
            assert inventory_lock_held_here()
            if fails:
                raise Boom
    except Boom:
        pass
    assert not inventory_lock_held_here()
    assert lock_timeout() == "0"


@pytest.mark.django_db
def test_an_instant_without_a_timezone_is_rejected():
    with pytest.raises(ValueError), inventory_transaction(at(datetime(2026, 12, 16, 10, 0))):  # noqa: DTZ001
        pass


@pytest.mark.django_db
def test_a_transaction_object_cannot_write_after_its_block():
    unit = create_available_unit()
    with inventory_transaction(at(NOON)) as tx:
        pass
    before = stored_rows()

    with pytest.raises(RuntimeError):
        transition_unit(tx, unit.unit_id, "available", "discarded", "expired")
    assert stored_rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize("latest", ["event", "request"])
def test_a_write_before_the_latest_recorded_instant_fails_with_clock_regression(latest):
    unit = create_available_unit()
    if latest == "event":
        create_available_unit(created_at=NOON)
    else:
        create_request(requested_at=AT, processed_at=NOON)
    before = stored_rows()

    with pytest.raises(ClockRegressionError) as caught:
        with inventory_transaction(at(NOON - timedelta(microseconds=1))) as tx:
            transition_unit(tx, unit.unit_id, "available", "discarded", "expired")
    assert (caught.value.code, caught.value.latest) == ("CLOCK_REGRESSION", NOON)
    assert stored_rows() == before


@pytest.mark.django_db
def test_a_write_at_the_latest_recorded_instant_is_allowed():
    unit = create_available_unit()
    create_available_unit(created_at=NOON)

    with inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "available", "discarded", "expired")
    assert BloodUnit.objects.get(pk=unit.pk).status == "discarded"
    assert_invariants()


@pytest.mark.django_db
def test_r2_a_transition_changes_the_unit_and_records_its_event_at_the_transaction_instant():
    unit = create_available_unit()

    with inventory_transaction(at(NOON)) as tx:
        event = transition_unit(tx, unit.unit_id, "available", "discarded", "expired")

    assert BloodUnit.objects.get(pk=unit.pk).status == "discarded"
    stored = BloodUnitEvent.objects.get(pk=event.pk)
    assert (stored.unit_id, stored.from_status, stored.to_status, stored.reason) == (
        unit.unit_id,
        "available",
        "discarded",
        "expired",
    )
    assert (stored.occurred_at, stored.reservation, stored.request) == (NOON, None, None)
    assert_invariants()


@pytest.mark.django_db
def test_r2_reserving_opens_a_24_hour_reservation_for_the_request():
    unit = create_available_unit()
    request = create_request(requested_at=NOON, processed_at=NOON)

    with inventory_transaction(at(NOON)) as tx:
        event = transition_unit(
            tx, unit.unit_id, "available", "reserved", "reserved", request=request
        )

    reservation = Reservation.objects.get(unit=unit)
    assert (reservation.origin, reservation.status, reservation.request_id) == (
        "request",
        "active",
        request.pk,
    )
    assert (reservation.created_at, reservation.expires_at, reservation.finished_at) == (
        NOON,
        NOON + timedelta(hours=24),
        None,
    )
    stored = BloodUnitEvent.objects.get(pk=event.pk)
    assert (stored.reservation_id, stored.request_id, stored.occurred_at) == (
        reservation.pk,
        request.pk,
        NOON,
    )
    assert_invariants()


@pytest.mark.django_db
@pytest.mark.parametrize("origin", ["request", "legacy_import"])
@pytest.mark.parametrize(
    ("to_status", "reason", "closed_as"),
    [
        ("transfused", "transfused", "transfused"),
        ("available", "reservation_expired", "expired"),
        ("discarded", "expired", "unit_discarded"),
        ("discarded", "manual_discard", "unit_discarded"),
    ],
)
def test_r2_leaving_reserved_closes_the_reservation_at_the_transaction_instant(
    origin, to_status, reason, closed_as
):
    reservation = create_reserved_unit(origin=origin)

    with inventory_transaction(at(NOON)) as tx:
        event = transition_unit(tx, reservation.unit_id, "reserved", to_status, reason)

    closed = Reservation.objects.get(pk=reservation.pk)
    assert (closed.status, closed.finished_at, closed.expires_at) == (
        closed_as,
        NOON,
        reservation.expires_at,
    )
    stored = BloodUnitEvent.objects.get(pk=event.pk)
    assert (stored.reservation_id, stored.request_id) == (reservation.pk, reservation.request_id)
    assert BloodUnit.objects.get(pk=reservation.unit_id).status == to_status
    assert_invariants()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "to_status"),
    [("discarded", "available"), ("transfused", "reserved"), ("available", "transfused")],
)
def test_r2_a_transition_the_rules_do_not_allow_writes_nothing(status, to_status):
    unit = create_unit(status=status)
    create_event(unit=unit, to_status=status, reason="imported")
    before = stored_rows()

    with pytest.raises(InvalidTransitionError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, status, to_status, "expired")
    assert stored_rows() == before


@pytest.mark.django_db
def test_a_unit_stored_in_another_status_than_expected_is_not_changed():
    reservation = create_reserved_unit()
    before = stored_rows()

    with pytest.raises(InventoryStateError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, reservation.unit_id, "available", "discarded", "expired")
    assert stored_rows() == before


@pytest.mark.django_db
def test_a_reserved_unit_without_its_active_reservation_is_not_changed():
    unit = create_unit(status="reserved")
    create_event(unit=unit, to_status="reserved", reason="imported")
    before = stored_rows()

    with pytest.raises(InventoryStateError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "reserved", "available", "reservation_expired")
    assert stored_rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize("to_status", ["reserved", "discarded"])
def test_only_a_reservation_takes_a_request(to_status):
    unit = create_available_unit()
    request = None if to_status == "reserved" else create_request()
    before = stored_rows()

    with pytest.raises(ValueError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "available", to_status, "reserved", request=request)
    assert stored_rows() == before


@pytest.mark.django_db
def test_12_a_failure_writing_the_event_rolls_the_transition_back(monkeypatch):
    unit = create_available_unit()
    request = create_request(requested_at=NOON, processed_at=NOON)
    before = stored_rows()
    save = BloodUnitEvent.save

    def save_an_invalid_event(event, **kwargs):
        # A real PostgreSQL failure: the reason CHECK rejects the row.
        event.reason = "not_a_reason"
        save(event, **kwargs)

    monkeypatch.setattr(BloodUnitEvent, "save", save_an_invalid_event)
    with pytest.raises(IntegrityError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "available", "reserved", "reserved", request=request)

    monkeypatch.undo()
    assert stored_rows() == before
    assert BloodUnit.objects.get(pk=unit.pk).status == "available"
