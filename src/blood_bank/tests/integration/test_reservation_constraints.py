"""#10: PostgreSQL constraints of reservations, the only source of their timing."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db.models import ProtectedError

from blood_bank.tests.builders import (
    AT,
    AT_PLUS_24_HOURS,
    create_request,
    create_reservation,
    create_unit,
)
from blood_bank.tests.integrity import assert_violates

pytestmark = pytest.mark.django_db

LATER = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
EARLIER = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


def test_an_active_reservation_for_a_request_is_accepted():
    reservation = create_reservation()
    assert (reservation.origin, reservation.status, reservation.finished_at) == (
        "request",
        "active",
        None,
    )


def test_a_legacy_reservation_has_no_request():
    assert create_reservation(origin="legacy_import", request=None).request is None


@pytest.mark.parametrize(
    ("status", "finished_at"),
    [
        ("transfused", AT),
        ("transfused", AT_PLUS_24_HOURS - MICROSECOND),
        ("expired", AT_PLUS_24_HOURS),
        ("expired", AT_PLUS_24_HOURS + MICROSECOND),
        ("unit_discarded", AT),
        ("unit_discarded", AT_PLUS_24_HOURS + MICROSECOND),
    ],
)
def test_a_closed_reservation_has_its_finish_instant(status, finished_at):
    create_reservation(status=status, finished_at=finished_at)


@pytest.mark.parametrize("finished_at", [AT, AT_PLUS_24_HOURS - MICROSECOND])
def test_r2_a_reservation_expires_only_once_its_hold_is_over(finished_at):
    assert_violates(
        lambda: create_reservation(status="expired", finished_at=finished_at),
        "reservation_expired_once_its_hold_ends",
    )


@pytest.mark.parametrize("finished_at", [AT_PLUS_24_HOURS, AT_PLUS_24_HOURS + MICROSECOND])
def test_r2_a_reservation_is_transfused_only_while_its_hold_lasts(finished_at):
    assert_violates(
        lambda: create_reservation(status="transfused", finished_at=finished_at),
        "reservation_transfused_while_its_hold_lasts",
    )


def test_a_unit_keeps_its_closed_reservations_next_to_the_active_one():
    unit = create_unit(status="reserved")
    for status, finished_at in (
        ("expired", AT_PLUS_24_HOURS),
        ("expired", AT_PLUS_24_HOURS),
        ("transfused", LATER),
    ):
        create_reservation(unit=unit, status=status, finished_at=finished_at)
    create_reservation(unit=unit)
    assert unit.reservations.count() == 4


def test_two_units_can_each_have_an_active_reservation():
    create_reservation()
    create_reservation()


def test_a_unit_has_at_most_one_active_reservation():
    unit = create_unit(status="reserved")
    create_reservation(unit=unit)
    assert_violates(lambda: create_reservation(unit=unit), "reservation_one_active_per_unit")


@pytest.mark.parametrize(
    ("origin", "with_request"),
    [("request", False), ("legacy_import", True)],
    ids=["request origin without request (NULL)", "legacy reservation with a request"],
)
def test_the_origin_matches_the_request(origin, with_request):
    request = create_request() if with_request else None
    assert_violates(
        lambda: create_reservation(origin=origin, request=request),
        "reservation_origin_matches_request",
    )


def test_a_reservation_rejects_an_unknown_origin():
    assert_violates(
        lambda: create_reservation(origin="manual", request=None),
        "reservation_origin_valid",
        "reservation_origin_matches_request",
    )


def test_a_reservation_rejects_an_unknown_status():
    assert_violates(
        lambda: create_reservation(status="cancelled", finished_at=LATER),
        "reservation_status_valid",
    )


@pytest.mark.parametrize("expires_at", [AT, EARLIER], ids=["at creation", "before creation"])
def test_a_reservation_expires_after_its_creation(expires_at):
    assert_violates(
        lambda: create_reservation(created_at=AT, expires_at=expires_at),
        "reservation_expires_after_creation",
    )


def test_an_active_reservation_has_no_finish_instant():
    assert_violates(
        lambda: create_reservation(status="active", finished_at=LATER),
        "reservation_finished_iff_closed",
    )


@pytest.mark.parametrize("status", ["transfused", "expired", "unit_discarded"])
def test_a_closed_reservation_needs_its_finish_instant(status):
    assert_violates(
        lambda: create_reservation(status=status, finished_at=None),
        "reservation_finished_iff_closed",
    )


def test_a_reservation_cannot_finish_before_it_is_created():
    assert_violates(
        lambda: create_reservation(
            created_at=AT,
            expires_at=AT_PLUS_24_HOURS,
            status="unit_discarded",
            finished_at=EARLIER,
        ),
        "reservation_finishes_after_creation",
    )


def test_a_unit_with_reservations_cannot_be_deleted():
    reservation = create_reservation()
    with pytest.raises(ProtectedError):
        reservation.unit.delete()


def test_a_facility_with_requests_cannot_be_deleted():
    request = create_request()
    with pytest.raises(ProtectedError):
        request.facility.delete()
