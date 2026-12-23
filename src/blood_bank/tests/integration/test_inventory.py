"""The inventory transaction protocol, the monotonic timeline and unit transitions (plan 4-7)."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import IntegrityError, OperationalError, connection

from blood_bank.domain.lifecycle import InvalidTransitionError
from blood_bank.management.commands.bootstrap import INITIALIZATION_LOCK_KEY
from blood_bank.models import BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.inventory import (
    INVENTORY_LOCK_KEY,
    ClockRegressionError,
    InventoryBusyError,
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
# A reservation made at AT (08:00 on 16-12) holds its unit until HOLD_END.
HOLD_END = AT + timedelta(hours=24)
# 00:00 on 17-12 in Santiago: a unit that expires on 17-12 is expired from then on.
DECEMBER_17 = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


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
        transition_unit(tx, unit.unit_id, "available", "discarded", "manual_discard")
    assert stored_rows() == before


@pytest.mark.django_db(transaction=True)
def test_a_copy_of_the_transaction_object_cannot_write_outside_a_transaction():
    """A copy is open again, but outside atomic() its writes would commit one by one. Not a proof
    that the inventory lock is held: only that a transaction is."""
    unit = create_available_unit()
    with inventory_transaction(at(NOON)) as tx:
        pass
    before = stored_rows()

    with pytest.raises(RuntimeError):
        transition_unit(replace(tx), unit.unit_id, "available", "discarded", "manual_discard")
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
            transition_unit(tx, unit.unit_id, "available", "discarded", "manual_discard")
    assert (caught.value.code, caught.value.latest) == ("CLOCK_REGRESSION", NOON)
    assert stored_rows() == before


@pytest.mark.django_db
def test_a_write_at_the_latest_recorded_instant_is_allowed():
    unit = create_available_unit()
    create_available_unit(created_at=NOON)

    with inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "available", "discarded", "manual_discard")
    assert BloodUnit.objects.get(pk=unit.pk).status == "discarded"
    assert_invariants()


@pytest.mark.django_db
def test_r2_a_transition_changes_the_unit_and_records_its_event_at_the_transaction_instant():
    # Expires on 16-12: expired at NOON.
    unit = create_available_unit(expires_on=date(2026, 12, 16))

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
    ("to_status", "reason", "closed_as", "when", "expires_on"),
    [
        ("transfused", "transfused", "transfused", NOON, date(2027, 1, 12)),
        ("available", "reservation_expired", "expired", HOLD_END, date(2027, 1, 12)),
        ("discarded", "expired", "unit_discarded", DECEMBER_17, date(2026, 12, 17)),
        ("discarded", "manual_discard", "unit_discarded", NOON, date(2027, 1, 12)),
    ],
)
def test_r2_leaving_reserved_closes_the_reservation_at_the_transaction_instant(
    origin, to_status, reason, closed_as, when, expires_on
):
    reservation = create_reserved_unit(origin=origin, expires_on=expires_on)

    with inventory_transaction(at(when)) as tx:
        event = transition_unit(tx, reservation.unit_id, "reserved", to_status, reason)

    # The returned event carries the reservation as it was closed, before any new query.
    returned = (event.reservation.status, event.reservation.finished_at)
    closed = Reservation.objects.get(pk=reservation.pk)
    assert returned == (closed.status, closed.finished_at) == (closed_as, when)
    assert closed.expires_at == reservation.expires_at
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
    reserving = to_status == "reserved"
    request, reason = (None, "reserved") if reserving else (create_request(), "manual_discard")
    before = stored_rows()

    with pytest.raises(ValueError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "available", to_status, reason, request=request)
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


def raise_sqlstate(condition: str) -> None:
    """A real PostgreSQL error with the given condition name, raised by the server."""
    with connection.cursor() as cursor:
        cursor.execute(f"DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = '{condition}'; END $$")


@pytest.mark.django_db
@pytest.mark.parametrize("condition", ["lock_not_available", "deadlock_detected"])
def test_a_lock_failure_is_inventory_busy_after_a_complete_rollback(condition, caplog):
    """SQLSTATE 55P03 (lock_timeout) and 40P01 (deadlock): retryable, nothing written."""
    unit = create_available_unit()
    before = stored_rows()

    with pytest.raises(InventoryBusyError) as caught, inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit.unit_id, "available", "discarded", "manual_discard")
        raise_sqlstate(condition)

    assert caught.value.code == "INVENTORY_BUSY"
    assert stored_rows() == before
    # A deadlock means a writer outside the protocol: logged (plan section 7).
    assert ("deadlock" in caplog.text) == (condition == "deadlock_detected")


@pytest.mark.django_db
def test_other_operational_errors_are_not_inventory_busy():
    with pytest.raises(OperationalError) as caught, inventory_transaction(at(NOON)):
        raise_sqlstate("query_canceled")
    assert not isinstance(caught.value, InventoryBusyError)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("to_status", "reason", "expires_on", "when", "applies"),
    [
        ("transfused", "transfused", date(2026, 12, 20), HOLD_END - MICROSECOND, True),
        pytest.param(
            "transfused", "transfused", date(2026, 12, 20), HOLD_END, False, id="hold ended"
        ),
        pytest.param(
            "transfused", "transfused", date(2026, 12, 17), DECEMBER_17, False, id="unit expired"
        ),
        pytest.param(
            "available", "reservation_expired", date(2026, 12, 20), HOLD_END - MICROSECOND, False,
            id="hold not ended",
        ),
        ("available", "reservation_expired", date(2026, 12, 20), HOLD_END, True),
        pytest.param(
            "available", "reservation_expired", date(2026, 12, 17), HOLD_END, False,
            id="unit expired too: R5 first",
        ),
        pytest.param(
            "discarded", "expired", date(2026, 12, 17), DECEMBER_17 - MICROSECOND, False,
            id="unit not expired",
        ),
        ("discarded", "expired", date(2026, 12, 17), DECEMBER_17, True),
        pytest.param(
            "discarded", "manual_discard", date(2026, 12, 17), DECEMBER_17, False,
            id="withdraw an expired unit",
        ),
    ],
)  # fmt: skip
def test_r2_r5_a_reserved_unit_changes_only_as_its_effective_status_allows(
    to_status, reason, expires_on, when, applies
):
    """Codex review D1: the reservation is made at AT and holds the unit until HOLD_END."""
    reservation = create_reserved_unit(expires_on=expires_on)
    before = stored_rows()

    if applies:
        with inventory_transaction(at(when)) as tx:
            transition_unit(tx, reservation.unit_id, "reserved", to_status, reason)
        assert BloodUnit.objects.get(pk=reservation.unit_id).status == to_status
        assert_invariants()
    else:
        with pytest.raises(InvalidTransitionError), inventory_transaction(at(when)) as tx:
            transition_unit(tx, reservation.unit_id, "reserved", to_status, reason)
        assert stored_rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("to_status", "reason", "when", "applies"),
    [
        ("reserved", "reserved", DECEMBER_17 - MICROSECOND, True),
        pytest.param("reserved", "reserved", DECEMBER_17, False, id="reserve an expired unit"),
        ("discarded", "expired", DECEMBER_17, True),
        pytest.param(
            "discarded", "expired", DECEMBER_17 - MICROSECOND, False, id="unit not expired"
        ),
        ("discarded", "manual_discard", DECEMBER_17 - MICROSECOND, True),
        pytest.param(
            "discarded", "manual_discard", DECEMBER_17, False, id="withdraw an expired unit"
        ),
    ],
)
def test_r5_an_available_unit_changes_only_as_its_effective_status_allows(
    to_status, reason, when, applies
):
    unit = create_available_unit(expires_on=date(2026, 12, 17))
    request = None
    if to_status == "reserved":
        request = create_request(requested_at=when, processed_at=when)
    before = stored_rows()

    if applies:
        with inventory_transaction(at(when)) as tx:
            transition_unit(tx, unit.unit_id, "available", to_status, reason, request=request)
        assert BloodUnit.objects.get(pk=unit.pk).status == to_status
        assert_invariants()
    else:
        with pytest.raises(InvalidTransitionError), inventory_transaction(at(when)) as tx:
            transition_unit(tx, unit.unit_id, "available", to_status, reason, request=request)
        assert stored_rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("from_status", "to_status", "reason"),
    [
        ("available", "discarded", "transfused"),
        ("available", "discarded", "reservation_expired"),
        ("available", "discarded", "imported"),
        ("reserved", "available", "expired"),
        ("reserved", "transfused", "manual_discard"),
        ("reserved", "discarded", "donation_registered"),
    ],
)
def test_r2_a_reason_that_does_not_cause_the_change_writes_nothing(from_status, to_status, reason):
    """Codex review D2: the event log never records a change with another change's reason."""
    if from_status == "reserved":
        unit_id = create_reserved_unit().unit_id
    else:
        unit_id = create_available_unit().unit_id
    before = stored_rows()

    with pytest.raises(InvalidTransitionError), inventory_transaction(at(NOON)) as tx:
        transition_unit(tx, unit_id, from_status, to_status, reason)
    assert stored_rows() == before
