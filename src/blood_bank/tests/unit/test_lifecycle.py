"""R2: unit status transitions, the 24-hour reservation window and effective statuses."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from blood_bank.domain.lifecycle import (
    RESERVATION_CLOSING_STATUS,
    TRANSITION_REASONS,
    InvalidTransitionError,
    ReservationStatus,
    TransitionReason,
    UnitStatus,
    effective_reservation_status,
    effective_unit_status,
    ensure_effective_transition,
    ensure_transition,
    reservation_expires_at,
)

SANTIAGO = ZoneInfo("America/Santiago")

STATUSES = ("available", "reserved", "transfused", "discarded")

# fmt: off
# 1 = R2 allows changing a unit from the row status to the column status.
TRANSITIONS = {
    #               available  reserved  transfused  discarded
    "available":   (0,         1,        0,          1),
    "reserved":    (1,         0,        1,          1),
    "transfused":  (0,         0,        0,          0),
    "discarded":   (0,         0,        0,          0),
}
# fmt: on

ALLOWED = [
    pytest.param(current, target, id=f"{current} to {target}")
    for current, row in TRANSITIONS.items()
    for column, target in enumerate(STATUSES)
    if row[column]
]
REJECTED = [
    pytest.param(current, target, id=f"{current} to {target}")
    for current, row in TRANSITIONS.items()
    for column, target in enumerate(STATUSES)
    if not row[column]
]


def test_the_table_covers_the_four_statuses():
    assert {status.value for status in UnitStatus} == set(STATUSES) == set(TRANSITIONS)


def test_r2_transition_reasons_are_the_approved_ones():
    """The reasons recorded in the unit event log (plan section 3)."""
    assert {reason.value for reason in TransitionReason} == {
        "donation_registered",
        "imported",
        "reserved",
        "reservation_expired",
        "transfused",
        "expired",
        "manual_discard",
    }


@pytest.mark.parametrize(("current", "target"), ALLOWED)
def test_r2_allowed_transition(current, target):
    ensure_transition(UnitStatus(current), UnitStatus(target))


@pytest.mark.parametrize(("current", "target"), REJECTED)
def test_r2_any_other_transition_is_rejected(current, target):
    with pytest.raises(InvalidTransitionError, match=f"from {current} to {target}"):
        ensure_transition(UnitStatus(current), UnitStatus(target))


@pytest.mark.parametrize(
    ("reserved_at", "expected"),
    [
        pytest.param(
            datetime(2026, 12, 16, 12, 0, tzinfo=SANTIAGO),
            datetime(2026, 12, 17, 15, 0, tzinfo=UTC),
            id="summer time, UTC-3",
        ),
        # Clocks go forward at 00:00 on 6-9-2026: 24 hours later reads 13:00 local, not 12:00.
        pytest.param(
            datetime(2026, 9, 5, 12, 0, tzinfo=SANTIAGO),
            datetime(2026, 9, 6, 16, 0, tzinfo=UTC),
            id="across the change to summer time",
        ),
        # Clocks go back at 00:00 on 5-4-2026: 24 hours later reads 11:00 local, not 12:00.
        pytest.param(
            datetime(2026, 4, 4, 12, 0, tzinfo=SANTIAGO),
            datetime(2026, 4, 5, 15, 0, tzinfo=UTC),
            id="across the change to winter time",
        ),
    ],
)
def test_r2_a_reservation_expires_after_24_hours_of_elapsed_time(reserved_at, expected):
    expires_at = reservation_expires_at(reserved_at)

    assert expires_at == expected
    assert expires_at.utcoffset().total_seconds() == 0


def test_reservation_expires_at_rejects_a_naive_instant():
    with pytest.raises(ValueError, match="timezone-aware"):
        reservation_expires_at(datetime(2026, 12, 16, 12, 0))  # noqa: DTZ001


# A reservation made on 16-12 at 12:00 in Santiago (UTC-3) expires 24 hours later. Each `today`
# below is the local date of its `at`.
RESERVATION_EXPIRES_AT = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)
MIDNIGHT_17 = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)  # 00:00 on 17-12 in Santiago
MICROSECOND = timedelta(microseconds=1)
HOUR = timedelta(hours=1)


@pytest.mark.parametrize(
    ("unit_expires_on", "reservation_expires_at", "at", "today", "unit", "reservation"),
    [
        pytest.param(
            date(2026, 12, 20), RESERVATION_EXPIRES_AT, RESERVATION_EXPIRES_AT - MICROSECOND,
            date(2026, 12, 17), "reserved", "active", id="before 24 hours",
        ),
        pytest.param(
            date(2026, 12, 20), RESERVATION_EXPIRES_AT, RESERVATION_EXPIRES_AT,
            date(2026, 12, 17), "available", "expired", id="exactly 24 hours",
        ),
        pytest.param(
            date(2026, 12, 20), RESERVATION_EXPIRES_AT, RESERVATION_EXPIRES_AT + HOUR,
            date(2026, 12, 17), "available", "expired", id="after 24 hours",
        ),
        pytest.param(
            date(2026, 12, 17), RESERVATION_EXPIRES_AT, MIDNIGHT_17 - MICROSECOND,
            date(2026, 12, 16), "reserved", "active", id="unit valid before local midnight",
        ),
        pytest.param(
            date(2026, 12, 17), RESERVATION_EXPIRES_AT, MIDNIGHT_17,
            date(2026, 12, 17), "discarded", "unit_discarded", id="unit expired, hold active",
        ),
        pytest.param(
            date(2026, 12, 17), MIDNIGHT_17, MIDNIGHT_17,
            date(2026, 12, 17), "discarded", "unit_discarded", id="both expire together",
        ),
        pytest.param(
            date(2026, 12, 17), RESERVATION_EXPIRES_AT, RESERVATION_EXPIRES_AT + HOUR,
            date(2026, 12, 17), "discarded", "unit_discarded", id="both expired, unit expiry wins",
        ),
    ],
)  # fmt: skip
def test_r2_r5_effective_statuses_of_a_reserved_unit_and_its_reservation(
    unit_expires_on, reservation_expires_at, at, today, unit, reservation
):
    assert effective_unit_status(
        UnitStatus.RESERVED, unit_expires_on, reservation_expires_at, at=at, today=today
    ) == UnitStatus(unit)
    assert effective_reservation_status(
        ReservationStatus.ACTIVE, unit_expires_on, reservation_expires_at, at=at, today=today
    ) == ReservationStatus(reservation)


@pytest.mark.parametrize(
    ("expires_on", "expected"),
    [
        pytest.param(date(2026, 12, 18), "available", id="day before expiry"),
        pytest.param(date(2026, 12, 17), "discarded", id="expiry date"),
        pytest.param(date(2026, 12, 16), "discarded", id="day after expiry"),
    ],
)
def test_r5_an_available_unit_is_discarded_once_expired(expires_on, expected):
    status = effective_unit_status(
        UnitStatus.AVAILABLE, expires_on, None, at=RESERVATION_EXPIRES_AT, today=date(2026, 12, 17)
    )

    assert status == UnitStatus(expected)


@pytest.mark.parametrize("status", ["transfused", "discarded"])
def test_r2_terminal_unit_statuses_never_change(status):
    effective = effective_unit_status(
        UnitStatus(status),
        date(2026, 12, 1),
        None,
        at=RESERVATION_EXPIRES_AT,
        today=date(2026, 12, 17),
    )

    assert effective == UnitStatus(status)


@pytest.mark.parametrize("status", ["transfused", "expired", "unit_discarded"])
def test_r2_finished_reservations_keep_their_status(status):
    effective = effective_reservation_status(
        ReservationStatus(status),
        date(2026, 12, 1),
        RESERVATION_EXPIRES_AT,
        at=RESERVATION_EXPIRES_AT + HOUR,
        today=date(2026, 12, 17),
    )

    assert effective == ReservationStatus(status)


# On 4-4-2026 at 24:00 Chile goes back from UTC-3 to UTC-4, so 23:00-23:59 happens twice: first
# with fold=0 (UTC-3), then with fold=1 (UTC-4).
FIRST_23_30 = datetime(2026, 4, 4, 23, 30, tzinfo=SANTIAGO)
SECOND_23_15 = datetime(2026, 4, 4, 23, 15, fold=1, tzinfo=SANTIAGO)


@pytest.mark.parametrize(
    "represent",
    [
        pytest.param(lambda instant: instant, id="Santiago time"),
        pytest.param(lambda instant: instant.astimezone(UTC), id="UTC"),
    ],
)
@pytest.mark.parametrize(
    ("expires_at", "at", "unit", "reservation"),
    [
        pytest.param(FIRST_23_30, SECOND_23_15, "available", "expired", id="45 min after expiry"),
        pytest.param(SECOND_23_15, FIRST_23_30, "reserved", "active", id="45 min before expiry"),
    ],
)
def test_r2_the_24_hours_compare_instants_during_the_repeated_hour(
    represent, expires_at, at, unit, reservation
):
    assert FIRST_23_30.astimezone(UTC) == datetime(2026, 4, 5, 2, 30, tzinfo=UTC)
    assert SECOND_23_15.astimezone(UTC) == datetime(2026, 4, 5, 3, 15, tzinfo=UTC)
    expires_at, at = represent(expires_at), represent(at)
    unit_expires_on, today = date(2026, 4, 20), date(2026, 4, 4)

    assert effective_unit_status(
        UnitStatus.RESERVED, unit_expires_on, expires_at, at=at, today=today
    ) == UnitStatus(unit)
    assert effective_reservation_status(
        ReservationStatus.ACTIVE, unit_expires_on, expires_at, at=at, today=today
    ) == ReservationStatus(reservation)


UNIT_STATES = [
    pytest.param(date(2026, 12, 20), id="valid unit"),
    pytest.param(date(2026, 12, 17), id="expired unit"),
]
NAIVE = datetime(2026, 12, 17, 15, 0)  # noqa: DTZ001
NAIVE_INSTANTS = [
    pytest.param(NAIVE, RESERVATION_EXPIRES_AT, id="naive reservation expiry"),
    pytest.param(RESERVATION_EXPIRES_AT, NAIVE, id="naive at"),
    pytest.param(NAIVE, NAIVE, id="both naive"),
]


@pytest.mark.parametrize("unit_expires_on", UNIT_STATES)
def test_r2_a_reserved_unit_requires_the_expiry_of_its_reservation(unit_expires_on):
    with pytest.raises(ValueError, match="reserved unit needs"):
        effective_unit_status(
            UnitStatus.RESERVED,
            unit_expires_on,
            None,
            at=RESERVATION_EXPIRES_AT,
            today=date(2026, 12, 17),
        )


@pytest.mark.parametrize("unit_expires_on", UNIT_STATES)
@pytest.mark.parametrize(("expires_at", "at"), NAIVE_INSTANTS)
def test_effective_unit_status_rejects_naive_instants(unit_expires_on, expires_at, at):
    with pytest.raises(ValueError, match="timezone-aware"):
        effective_unit_status(
            UnitStatus.RESERVED, unit_expires_on, expires_at, at=at, today=date(2026, 12, 17)
        )


@pytest.mark.parametrize("unit_expires_on", UNIT_STATES)
@pytest.mark.parametrize(("expires_at", "at"), NAIVE_INSTANTS)
def test_effective_reservation_status_rejects_naive_instants(unit_expires_on, expires_at, at):
    with pytest.raises(ValueError, match="timezone-aware"):
        effective_reservation_status(
            ReservationStatus.ACTIVE, unit_expires_on, expires_at, at=at, today=date(2026, 12, 17)
        )


def test_r2_a_reservation_closes_with_the_status_its_unit_leaves_reserved_for():
    """Transfused when used, expired when the unit returns to available, unit_discarded when the
    unit is discarded: one closing status for each status a reserved unit can change to."""
    closing = RESERVATION_CLOSING_STATUS.items()
    assert {unit.value: reservation.value for unit, reservation in closing} == {
        "transfused": "transfused",
        "available": "expired",
        "discarded": "unit_discarded",
    }


def test_r2_each_change_has_its_reasons():
    """Creating a unit (donation_registered, imported) is not a change of status."""
    reasons = {
        (current.value, target.value): {reason.value for reason in allowed}
        for (current, target), allowed in TRANSITION_REASONS.items()
    }
    assert reasons == {
        ("available", "reserved"): {"reserved"},
        ("reserved", "transfused"): {"transfused"},
        ("reserved", "available"): {"reservation_expired"},
        ("available", "discarded"): {"expired", "manual_discard"},
        ("reserved", "discarded"): {"expired", "manual_discard"},
    }


# (current, target, reason, effective status of the unit at the instant of the change)
APPLICABLE = [
    ("available", "reserved", "reserved", "available"),
    ("reserved", "transfused", "transfused", "reserved"),
    ("reserved", "available", "reservation_expired", "available"),
    ("available", "discarded", "expired", "discarded"),
    ("reserved", "discarded", "expired", "discarded"),
    ("available", "discarded", "manual_discard", "available"),
    ("reserved", "discarded", "manual_discard", "reserved"),
]
NOT_APPLICABLE = [
    pytest.param("available", "reserved", "reserved", "discarded", id="reserve an expired unit"),
    pytest.param(
        "reserved", "transfused", "transfused", "discarded", id="transfuse an expired unit"
    ),
    pytest.param("reserved", "transfused", "transfused", "available", id="transfuse an ended hold"),
    pytest.param(
        "reserved", "available", "reservation_expired", "reserved", id="release a current hold"
    ),
    pytest.param(
        "reserved", "available", "reservation_expired", "discarded", id="release an expired unit"
    ),
    pytest.param("available", "discarded", "expired", "available", id="expire a valid unit"),
    pytest.param(
        "available", "discarded", "manual_discard", "discarded", id="withdraw an expired unit"
    ),
    pytest.param(
        "reserved", "discarded", "manual_discard", "available", id="withdraw an ended hold"
    ),
    pytest.param(
        "available", "discarded", "transfused", "available", id="reason of another change"
    ),
    pytest.param("available", "reserved", "manual_discard", "available", id="discard reason"),
    pytest.param("reserved", "available", "expired", "available", id="unit expiry releases"),
    pytest.param("available", "discarded", "imported", "discarded", id="creation reason"),
    pytest.param("discarded", "available", "reservation_expired", "available", id="terminal"),
]


@pytest.mark.parametrize(("current", "target", "reason", "effective"), APPLICABLE)
def test_r2_r5_a_change_applies_when_its_reason_matches_the_effective_status(
    current, target, reason, effective
):
    """An expiry reason records what the effective status already applies; any other reason acts
    on a unit with no pending expiry."""
    ensure_effective_transition(
        UnitStatus(current), UnitStatus(target), TransitionReason(reason), UnitStatus(effective)
    )


@pytest.mark.parametrize(("current", "target", "reason", "effective"), NOT_APPLICABLE)
def test_r2_r5_any_other_change_is_rejected(current, target, reason, effective):
    with pytest.raises(InvalidTransitionError):
        ensure_effective_transition(
            UnitStatus(current), UnitStatus(target), TransitionReason(reason), UnitStatus(effective)
        )
