"""The weekly recommendation read (plan section 9, #43, #44): demand from the stored requests of
the last 28 local days, stock usable at the end of the week, R7 thresholds. A read: no writes."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from blood_bank.domain.blood import BloodGroup
from blood_bank.integrations.dataset import Thresholds
from blood_bank.models import BloodRequest, BloodUnit, BloodUnitEvent, Reservation
from blood_bank.services.allocation import BloodRequestInput, allocate
from blood_bank.services.reporting import weekly_recommendation
from blood_bank.tests.builders import (
    create_available_unit,
    create_request,
    create_reserved_unit,
)
from blood_bank.tests.conftest import FakeClock

SANTIAGO = timezone(timedelta(hours=-3))
# 16:00 on 16-12 in Santiago (UTC-3 in December).
NOW = FakeClock(datetime(2026, 12, 16, 19, 0, tzinfo=UTC))
THRESHOLDS = Thresholds(
    stock_by_group=dict.fromkeys(BloodGroup, 10) | {BloodGroup.O_POS: 25},
    expiry_alert_days={},
)


def local(day: int, month: int = 12, hour: int = 12, minute: int = 0) -> datetime:
    """A Santiago time in November or December 2026 (summer time, UTC-3)."""
    return datetime(2026, month, day, hour, minute, tzinfo=SANTIAGO)


def group(result, blood_group: str):
    [found] = [g for g in result.groups if g.blood_group == blood_group]
    return found


def request(blood_group: str, quantity: int, at: datetime, **fields) -> BloodRequest:
    return create_request(
        recipient_blood_group=blood_group,
        requested_quantity=quantity,
        reserved_quantity=quantity,
        available_compatible_units=quantity,
        requested_at=at,
        processed_at=at,
        **fields,
    )


@pytest.mark.django_db
def test_43_without_history_it_only_tops_up_to_the_threshold():
    create_available_unit(blood_group="A+")
    result = weekly_recommendation(NOW, THRESHOLDS)
    assert (result.observed_days, result.requests) == (0, 0)
    assert (result.history_start, result.history_end, result.horizon_end) == (
        date(2026, 11, 19),
        date(2026, 12, 16),
        date(2026, 12, 23),
    )
    assert [g.blood_group for g in result.groups] == list(BloodGroup)
    a_pos = group(result, "A+")
    assert (a_pos.weekly_demand, a_pos.usable_units, a_pos.recommended_units) == (0, 1, 9)
    assert group(result, "O+").recommended_units == 25


@pytest.mark.django_db
def test_one_day_of_history_projects_it_over_seven_days():
    request("O+", 2, local(16, hour=9))
    request("O+", 1, local(16, hour=11))
    request("A-", 1, local(16, hour=10))
    result = weekly_recommendation(NOW, THRESHOLDS)
    assert (result.observed_days, result.requests) == (1, 3)
    o_pos = group(result, "O+")
    assert (o_pos.requested_units, o_pos.weekly_demand, o_pos.recommended_units) == (3, 21, 46)
    assert group(result, "A-").weekly_demand == 7
    assert group(result, "B+").weekly_demand == 0


@pytest.mark.django_db
def test_days_without_requests_count_as_zero_demand():
    request("A+", 3, local(6, hour=9))  # 11 calendar days up to 16-12, 9 of them empty
    request("A+", 1, local(16, hour=9))
    result = weekly_recommendation(NOW, THRESHOLDS)
    a_pos = group(result, "A+")
    assert (result.observed_days, a_pos.requested_units) == (11, 4)
    assert a_pos.weekly_demand == 3  # 4 / 11 * 7 = 2.5..., rounded up


@pytest.mark.django_db
def test_the_window_holds_the_28_local_days_up_to_today():
    request("B+", 5, local(19, month=11, hour=0))  # 00:00 of the first day: inside
    request("B+", 9, local(18, month=11, hour=23, minute=59))  # the day before: outside
    request("B+", 9, local(17, hour=9))  # after today (a client's time): outside
    result = weekly_recommendation(NOW, THRESHOLDS)
    assert (result.observed_days, result.requests) == (28, 1)
    assert group(result, "B+").requested_units == 5
    assert group(result, "B+").weekly_demand == 2  # 5 / 28 * 7 = 1.25


@pytest.mark.django_db
def test_44_a_retry_is_the_same_request_counted_once(facility):
    create_available_unit(blood_group="AB+")
    first = BloodRequestInput(
        request_id="REQ-R",
        facility_id=facility.deis_code,
        patient_id="PAC-1",
        patient_id_type="7",
        recipient_blood_group=BloodGroup.AB_POS,
        component="red_cells",
        requested_quantity=1,
        requested_at=local(16, hour=10),
    )
    allocate(first, FakeClock(local(16, hour=10)))
    retry = BloodRequestInput(**{**vars(first), "requested_at": local(16, hour=10, minute=2)})
    assert allocate(retry, FakeClock(local(16, hour=10, minute=2))).replayed
    ab_pos = group(weekly_recommendation(NOW, THRESHOLDS), "AB+")
    assert (ab_pos.requested_units, ab_pos.weekly_demand) == (1, 7)


@pytest.mark.django_db
def test_a_rejected_request_is_demand_that_was_not_reserved():
    request("O-", 2, local(16, hour=9))
    create_request(
        recipient_blood_group="O-",
        requested_quantity=30,
        reserved_quantity=0,
        available_compatible_units=12,
        outcome="rejected",
        rejection_reason="insufficient_compatible_units",
        requested_at=local(16, hour=10),
        processed_at=local(16, hour=10),
    )
    o_neg = group(weekly_recommendation(NOW, THRESHOLDS), "O-")
    assert (o_neg.requested_units, o_neg.reserved_units, o_neg.weekly_demand) == (32, 2, 224)


@pytest.mark.django_db
def test_only_units_usable_at_the_end_of_the_week_cover_it():
    create_available_unit(blood_group="B-", expires_on=date(2026, 12, 24))  # usable on 23-12
    create_available_unit(blood_group="B-", expires_on=date(2026, 12, 23))  # expired that day
    create_available_unit(blood_group="B-", expires_on=date(2026, 12, 16))  # expired today
    create_available_unit(blood_group="B-", component="platelets", expires_on=date(2026, 12, 20))
    create_reserved_unit(blood_group="B-", reserved_at=local(16, hour=9))  # held
    b_neg = group(weekly_recommendation(NOW, THRESHOLDS), "B-")
    assert (b_neg.available_units, b_neg.usable_units, b_neg.in_alert) == (2, 1, True)
    assert b_neg.recommended_units == 9


@pytest.mark.django_db
def test_enough_usable_stock_needs_no_order():
    for _ in range(12):
        create_available_unit(blood_group="AB-")
    request("AB-", 1, local(16, hour=9))  # weekly demand 7: 7 + 10 - 12 = 5
    assert group(weekly_recommendation(NOW, THRESHOLDS), "AB-").recommended_units == 5
    for _ in range(5):
        create_available_unit(blood_group="AB-")
    ab_neg = group(weekly_recommendation(NOW, THRESHOLDS), "AB-")
    assert (ab_neg.usable_units, ab_neg.recommended_units, ab_neg.in_alert) == (17, 0, False)


@pytest.mark.django_db
def test_the_recommendation_writes_nothing():
    create_reserved_unit(reserved_at=local(14, hour=9))  # its hold is over: effective only
    request("O-", 1, local(16, hour=9))
    before = [m.objects.count() for m in (BloodRequest, BloodUnit, Reservation, BloodUnitEvent)]
    statuses = list(BloodUnit.objects.values_list("unit_id", "status"))
    weekly_recommendation(NOW, THRESHOLDS)
    after = [m.objects.count() for m in (BloodRequest, BloodUnit, Reservation, BloodUnitEvent)]
    assert after == before
    assert list(BloodUnit.objects.values_list("unit_id", "status")) == statuses
