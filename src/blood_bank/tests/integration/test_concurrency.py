"""R6 under real concurrency (#25-#31, #41, #42): threads with their own PostgreSQL connections.

Without the test transaction: what each worker commits is what the others see. contend() starts
every request only once all of them wait for the inventory lock. Which one takes it first is up
to PostgreSQL: the tests never assume it, they read it from processed_at (TickingClock).
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import OperationalError

from blood_bank.domain.blood import BloodGroup
from blood_bank.errors import BusinessRuleViolation
from blood_bank.models import BloodRequest, BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services import inventory
from blood_bank.services.allocation import allocate, request_fingerprint
from blood_bank.services.inventory import (
    InventoryBusyError,
    apply_expirations,
    inventory_transaction,
)
from blood_bank.services.reservations import transfuse
from blood_bank.tests import concurrency
from blood_bank.tests.concurrency import (
    LockHolder,
    TickingClock,
    contend,
    inventory_lock_waiters,
    other_client_sessions,
    wait_until,
)
from blood_bank.tests.integration.test_allocation_service import (
    PROCESSED_AT,
    new_request,
    red_cells,
)
from blood_bank.tests.integrity import assert_invariants, stored_rows

pytestmark = pytest.mark.django_db(transaction=True)


def allocations(facility, clock, *changes: dict):
    """One allocate() call per change, each a request of its own unless it sets request_id."""
    return [
        lambda change=change, n=n: allocate(
            new_request(facility, **({"request_id": f"REQ-C{n}"} | change)), clock
        )
        for n, change in enumerate(changes, start=1)
    ]


def in_lock_order(workers) -> list:
    """The results, in the order their requests took the lock."""
    return sorted((worker.value() for worker in workers), key=lambda result: result.at)


def reserved(result) -> list[str]:
    return [reservation.unit_id for reservation, _ in result.reservations]


def test_25_one_unit_and_two_requests_fulfill_one_and_reject_the_other(facility):
    red_cells("S-1", "O+", date(2026, 12, 20))

    clock = TickingClock(PROCESSED_AT)
    first, second = in_lock_order(contend(*allocations(facility, clock, {}, {})))

    assert (first.request.outcome, reserved(first)) == ("fulfilled", ["S-1"])
    assert (second.request.outcome, second.request.rejection_reason) == (
        "rejected",
        "no_compatible_units",
    )
    assert second.request.available_compatible_units == 0
    assert Reservation.objects.count() == 1
    assert_invariants()


def test_26_two_units_and_two_requests_fulfill_both_with_different_units(facility):
    red_cells("S-1", "O+", date(2026, 12, 18))
    red_cells("S-2", "O+", date(2026, 12, 20))

    clock = TickingClock(PROCESSED_AT)
    first, second = in_lock_order(contend(*allocations(facility, clock, {}, {})))

    # R4: the first to take the lock gets the unit that expires first.
    assert (reserved(first), reserved(second)) == (["S-1"], ["S-2"])
    assert {first.request.outcome, second.request.outcome} == {"fulfilled"}
    assert_invariants()


def test_27_the_same_request_in_parallel_is_evaluated_once_and_replayed_once(facility):
    red_cells("S-1", "O+", date(2026, 12, 18))
    red_cells("S-2", "O+", date(2026, 12, 20))
    same = {"request_id": "REQ-SAME"}

    first, second = in_lock_order(
        contend(*allocations(facility, TickingClock(PROCESSED_AT), same, same))
    )

    assert (first.replayed, second.replayed) == (False, True)
    assert first.request.pk == second.request.pk == "REQ-SAME"
    assert reserved(first) == reserved(second) == ["S-1"]
    assert (BloodRequest.objects.count(), Reservation.objects.count()) == (1, 1)
    assert BloodUnit.objects.get(pk="S-2").status == "available"
    assert_invariants()


def test_28_two_requests_for_three_of_five_units_fulfill_one_and_leave_two(facility):
    for n in range(1, 6):
        red_cells(f"S-{n}", "O+", date(2026, 12, 16 + n))
    three = {"requested_quantity": 3}

    first, second = in_lock_order(
        contend(*allocations(facility, TickingClock(PROCESSED_AT), three, three))
    )

    assert (first.request.outcome, reserved(first)) == ("fulfilled", ["S-1", "S-2", "S-3"])
    assert (second.request.outcome, second.request.rejection_reason) == (
        "rejected",
        "insufficient_compatible_units",
    )
    assert second.request.available_compatible_units == 2
    available = BloodUnit.objects.filter(status="available").order_by("unit_id")
    assert list(available.values_list("unit_id", flat=True)) == ["S-4", "S-5"]
    assert_invariants()


def test_29_an_impossible_request_does_not_take_units_from_a_satisfiable_one(facility):
    """12 O- units; 30 and 5 requested at once. The 5 get the five best units by R4 (earliest
    expiry: N-12 to N-08), whichever request takes the lock first."""
    for n in range(1, 13):
        red_cells(f"N-{n:02}", "O-", date(2026, 12, 31) - timedelta(days=n))
    o_neg = {"recipient_blood_group": BloodGroup.O_NEG}

    workers = contend(
        *allocations(
            facility,
            TickingClock(PROCESSED_AT),
            o_neg | {"requested_quantity": 30},
            o_neg | {"requested_quantity": 5},
        )
    )
    big, small = (worker.value() for worker in workers)

    assert (small.request.outcome, reserved(small)) == (
        "fulfilled",
        ["N-12", "N-11", "N-10", "N-09", "N-08"],
    )
    assert (big.request.outcome, big.request.rejection_reason) == (
        "rejected",
        "insufficient_compatible_units",
    )
    # Evaluated first, the 30 see all 12; after the 5 were reserved, 7.
    assert big.request.available_compatible_units == (12 if big.at < small.at else 7)
    assert BloodUnit.objects.filter(status="available").count() == 7
    assert_invariants()


def test_30_a_sweep_and_an_allocation_never_reserve_an_expired_unit(facility):
    red_cells("X-1", "O+", date(2026, 12, 16))
    red_cells("S-1", "O+", date(2026, 12, 20))
    clock = TickingClock(PROCESSED_AT)

    def sweep():
        with inventory_transaction(clock) as tx:
            return tx.at, apply_expirations(tx)

    (swept_at, swept), allocated = (
        worker.value() for worker in contend(sweep, *allocations(facility, clock, {}))
    )

    assert reserved(allocated) == ["S-1"]
    assert not Reservation.objects.filter(unit_id="X-1").exists()
    # Discarded once, by whichever took the lock first.
    assert BloodUnitEvent.objects.filter(unit_id="X-1", reason="expired").count() == 1
    assert [event.unit_id for event in swept] == (["X-1"] if swept_at < allocated.at else [])
    assert_invariants()


def test_31_a_lock_timeout_writes_nothing_and_a_retry_works(facility, fake_clock, monkeypatch):
    red_cells("S-1", "O+", date(2026, 12, 20))
    red_cells("S-9", "O+", date(2026, 12, 16))
    # A real lock_timeout, shorter than the 5 s of production to keep the test fast.
    monkeypatch.setattr(inventory, "LOCK_TIMEOUT", "200ms")
    before = stored_rows()

    with LockHolder(), pytest.raises(InventoryBusyError) as caught:
        allocate(new_request(facility), fake_clock)

    assert caught.value.code == "INVENTORY_BUSY"
    assert stored_rows() == before
    retry = allocate(new_request(facility), fake_clock)
    assert (retry.replayed, reserved(retry)) == (False, ["S-1"])
    assert BloodUnit.objects.get(pk="S-9").status == "discarded"
    assert_invariants()


def test_41_a_unit_that_expires_while_the_request_waits_is_discarded_not_reserved(
    facility, fake_clock
):
    """Plan section 5: the instant is read after the lock. X-1 expires on 17-12; the request
    starts waiting at 23:59:59 on 16-12 and takes the lock at 00:00:01 on 17-12 (Santiago)."""
    red_cells("X-1", "O+", date(2026, 12, 17))
    red_cells("S-1", "O+", date(2026, 12, 20))
    fake_clock.current = datetime(2026, 12, 17, 2, 59, 59, tzinfo=UTC)
    taken_at = datetime(2026, 12, 17, 3, 0, 1, tzinfo=UTC)

    [worker] = contend(
        *allocations(facility, fake_clock, {}),
        while_waiting=lambda: setattr(fake_clock, "current", taken_at),
    )
    result = worker.value()

    assert (result.request.processed_at, reserved(result)) == (taken_at, ["S-1"])
    discard = BloodUnitEvent.objects.get(unit_id="X-1", reason="expired")
    assert discard.occurred_at == taken_at
    assert not Reservation.objects.filter(unit_id="X-1").exists()
    assert_invariants()


def test_42_the_same_id_with_different_payloads_in_parallel_is_evaluated_once(facility):
    for n in range(1, 4):
        red_cells(f"S-{n}", "O+", date(2026, 12, 20))
    payloads = [{"request_id": "REQ-SAME"}, {"request_id": "REQ-SAME", "requested_quantity": 2}]

    workers = contend(*allocations(facility, TickingClock(PROCESSED_AT), *payloads))

    outcomes = list(zip(workers, payloads, strict=True))
    [winner] = [(worker.result, payload) for worker, payload in outcomes if worker.error is None]
    [loser] = [worker.error for worker in workers if worker.error is not None]
    assert isinstance(loser, BusinessRuleViolation) and loser.code == "REQUEST_ID_CONFLICT"
    result, payload = winner
    stored = BloodRequest.objects.get()
    assert stored.fingerprint == request_fingerprint(new_request(facility, **payload))
    assert Reservation.objects.count() == stored.reserved_quantity == len(result.reservations)
    assert_invariants()


def test_18_the_same_reservation_transfused_twice_in_parallel_is_transfused_once(facility):
    red_cells("S-1", "O+", date(2026, 12, 20))
    clock = TickingClock(PROCESSED_AT)
    reservation_id = allocate(new_request(facility), clock).reservations[0][0].pk

    workers = contend(*[lambda: transfuse(reservation_id, clock)] * 2)

    results = [worker.value() for worker in workers]
    rejections = [result.rejection.code for result in results if result.rejection is not None]
    assert rejections == ["RESERVATION_NOT_ACTIVE"]
    assert BloodUnit.objects.get(pk="S-1").status == "transfused"
    assert BloodUnitEvent.objects.filter(reason="transfused").count() == 1
    assert_invariants()


def test_a_lock_holder_that_cannot_take_the_lock_fails_and_leaves_nothing_behind(monkeypatch):
    monkeypatch.setattr(concurrency, "HOLDER_LOCK_TIMEOUT", "100ms")
    with LockHolder():
        with pytest.raises(AssertionError, match="Could not take") as failure, LockHolder():
            pass
        assert isinstance(failure.value.__cause__, OperationalError)
        assert inventory_lock_waiters() == 0
        # Only the first holder's session remains.
        wait_until(lambda: other_client_sessions() == 1, "the failed holder's session to close")


def test_contend_reports_why_it_could_not_take_the_lock(monkeypatch):
    monkeypatch.setattr(concurrency, "HOLDER_LOCK_TIMEOUT", "100ms")
    with LockHolder():
        with pytest.raises(AssertionError, match="Could not take") as failure:
            contend(lambda: None)
        assert isinstance(failure.value.__cause__, OperationalError)
        assert inventory_lock_waiters() == 0
        wait_until(lambda: other_client_sessions() == 1, "the failed holder's session to close")
