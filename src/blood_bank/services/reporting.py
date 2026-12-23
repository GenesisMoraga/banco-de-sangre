"""Reads at an instant (plan section 6): effective statuses, never a write.

Nothing here takes the inventory lock, runs the monotonic guard or persists an expiry: each read
applies the due expiries in memory with the domain's effective statuses, so it is right whether
or not the maintenance has run. Like the writes, a read receives a time provider, now: it runs in
one snapshot and takes its instant once, after the snapshot (_read_at).
"""

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db import connection, transaction
from django.utils import timezone

from blood_bank import clock
from blood_bank.domain.alerts import is_expiring_soon, is_low_stock
from blood_bank.domain.blood import BloodGroup, Component, days_until_expiration, is_expired
from blood_bank.domain.donors import CandidateDonor
from blood_bank.domain.donors import donor_call_list as call_order
from blood_bank.domain.lifecycle import ReservationStatus, UnitStatus
from blood_bank.domain.replenishment import (
    HORIZON_DAYS,
    history_start,
    observed_days,
    recommend_weekly_order,
    weekly_demand,
)
from blood_bank.integrations.dataset import Thresholds
from blood_bank.models import BloodRequest, BloodUnit, BloodUnitEvent, Donor, Reservation
from blood_bank.services.allocation import effective_reservations
from blood_bank.services.inventory import effective_status, live_units


@dataclass(frozen=True)
class UnitView:
    unit: BloodUnit
    at: datetime
    # The effective status at `at`.
    status: UnitStatus
    # The persisted history, in the canonical order (occurred_at, id).
    events: tuple[BloodUnitEvent, ...]


@dataclass(frozen=True)
class RequestView:
    """A stored request, its original outcome unchanged, and its reservations at `at`."""

    request: BloodRequest
    at: datetime
    # In priority order, each with its effective status at `at`.
    reservations: tuple[tuple[Reservation, ReservationStatus], ...]


@contextmanager
def _read_at(now: Callable[[], datetime]) -> Iterator[datetime]:
    """One read-only snapshot of the database for a read, and the instant it is read at (D5, D6,
    D11).

    In READ COMMITTED each statement sees the latest commits, so a write committed between two
    statements would mix two states that never existed together. REPEATABLE READ makes every
    statement see the database as of the first query; READ ONLY makes PostgreSQL refuse a write.
    SET TRANSACTION does not take that snapshot, the first query does: the instant is read only
    after it. Every row the read sees was then committed before its instant, and no instant a
    writer recorded is after it, as long as the clock never goes back (plan section 4). It is not
    the inventory as it was at that instant: a write whose instant precedes it but that commits
    after the snapshot is not seen.

    Only the outermost transaction can set the isolation: inside an outer atomic() (a test's) the
    read runs in that transaction, with its isolation, so callers must not wrap reads in one.
    """
    if connection.in_atomic_block:
        yield now()
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute("SELECT 1")
        yield now()


def unit_view(unit_id: str, now: Callable[[], datetime]) -> UnitView | None:
    """A unit with its effective status and its history; None if it does not exist."""
    with _read_at(now) as at:
        unit = BloodUnit.objects.with_hold_end().filter(pk=unit_id).first()
        if unit is None:
            return None
        status = effective_status(unit, at=at, today=clock.local_date(at))
        events = tuple(unit.events.chronological())
        return UnitView(unit=unit, at=at, status=status, events=events)


def request_view(request_id: str, now: Callable[[], datetime]) -> RequestView | None:
    """A stored request as allocate() answered it, with its reservations' effective statuses;
    None if it does not exist."""
    with _read_at(now) as at:
        stored = BloodRequest.objects.filter(pk=request_id).first()
        if stored is None:
            return None
        reservations = effective_reservations(stored, at=at, today=clock.local_date(at))
        return RequestView(request=stored, at=at, reservations=reservations)


@dataclass(frozen=True)
class ExpiringUnit:
    unit: BloodUnit
    # The effective status at the instant of the read: available or reserved.
    status: UnitStatus
    # Days before its expiry date, counted from the local date of the read.
    days_left: int


@dataclass(frozen=True)
class GroupStock:
    """The red cell units of a group effectively available, against its threshold (R7)."""

    blood_group: BloodGroup
    available_units: int
    threshold: int

    @property
    def in_alert(self) -> bool:
        return is_low_stock(self.available_units, self.threshold)


@dataclass(frozen=True)
class Alerts:
    at: datetime
    # By expiry date, then unit_id.
    expiring_units: tuple[ExpiringUnit, ...]
    # Only the groups in alert, in the order of BloodGroup.
    low_stock: tuple[GroupStock, ...]


@dataclass(frozen=True)
class DonorCallList:
    """The donors to call for a group, in call order (R8), and that group's stock (R7)."""

    at: datetime
    donors: tuple[CandidateDonor, ...]
    stock: GroupStock


def alerts(now: Callable[[], datetime], thresholds: Thresholds) -> Alerts:
    """R7: the units about to expire and the red cell groups in low stock.

    Both come from one read of the units that can still change (available or reserved), with
    the due expiries applied in memory: an expired unit is neither about to expire nor in stock,
    and a unit whose hold is over is available again.
    """
    with _read_at(now) as at:
        units = list(live_units())
    today = clock.local_date(at)
    expiring = [
        ExpiringUnit(
            unit=unit,
            status=effective_status(unit, at=at, today=today),
            days_left=days_until_expiration(unit.expires_on, today),
        )
        for unit in units
        if is_expiring_soon(
            Component(unit.component), unit.expires_on, today, thresholds.expiry_alert_days
        )
    ]
    expiring.sort(key=lambda item: (item.unit.expires_on, item.unit.unit_id))
    stocks = _group_stocks(units, BloodGroup, thresholds, at=at, today=today)
    return Alerts(
        at=at,
        expiring_units=tuple(expiring),
        low_stock=tuple(stock for stock in stocks if stock.in_alert),
    )


def donor_call_list(
    blood_group: BloodGroup, now: Callable[[], datetime], thresholds: Thresholds
) -> DonorCallList:
    """R8: the group's eligible donors in call order, whether or not the group is in low stock
    (R7), which the result also reports."""
    with _read_at(now) as at:
        today = clock.local_date(at)
        units = live_units().filter(blood_group=blood_group)
        [stock] = _group_stocks(units, [blood_group], thresholds, at=at, today=today)
        candidates = [
            CandidateDonor(
                donor_id=donor.donor_id,
                blood_group=BloodGroup(donor.blood_group),
                last_donation_on=donor.last_donation_on,
                deferred=donor.deferred,
            )
            for donor in Donor.objects.filter(blood_group=blood_group)
        ]
    return DonorCallList(at=at, donors=call_order(blood_group, candidates, today), stock=stock)


def _group_stocks(
    units: Iterable[BloodUnit],
    groups: Iterable[BloodGroup],
    thresholds: Thresholds,
    *,
    at: datetime,
    today: date,
) -> list[GroupStock]:
    """The red cell units effectively available of each group, against its threshold (R7)."""
    available = Counter(
        unit.blood_group
        for unit in units
        if unit.component == Component.RED_CELLS
        and effective_status(unit, at=at, today=today) == UnitStatus.AVAILABLE
    )
    return [
        GroupStock(
            blood_group=group,
            available_units=available[group],
            threshold=thresholds.stock_by_group[group],
        )
        for group in groups
    ]


@dataclass(frozen=True)
class GroupRecommendation:
    """The weekly order of one red cell group (plan section 9). The demand is that of recipients
    of the group, as if each were covered by its identical group."""

    blood_group: BloodGroup
    # Units requested for recipients of the group in the window, fulfilled or not: a rejected
    # request is demand the stock could not meet. A retry is the same stored request, counted once.
    requested_units: int
    # Of those, the units reserved.
    reserved_units: int
    weekly_demand: int
    # Effectively available now, and of those, the ones still valid at the end of the week.
    available_units: int
    usable_units: int
    threshold: int
    recommended_units: int

    @property
    def in_alert(self) -> bool:
        return is_low_stock(self.available_units, self.threshold)


@dataclass(frozen=True)
class WeeklyRecommendation:
    at: datetime
    # The history window, local dates, both included.
    history_start: date
    history_end: date
    # The last local day of the week covered; units expiring by then are not usable.
    horizon_end: date
    observed_days: int
    # Stored requests in the window (a retry is not a new request).
    requests: int
    # The eight groups, in the order of BloodGroup.
    groups: tuple[GroupRecommendation, ...]


def weekly_recommendation(
    now: Callable[[], datetime], thresholds: Thresholds
) -> WeeklyRecommendation:
    """The red cell units to order for the next 7 days, per group (plan section 9).

    Demand: the stored requests whose requested_at falls on a local day of the window, by
    recipient group. Stock: red cell units effectively available now that are still valid on the
    last day of the week (R5). One snapshot, like every read; nothing is written.
    """
    with _read_at(now) as at:
        today = clock.local_date(at)
        start = history_start(today)
        horizon_end = today + timedelta(days=HORIZON_DAYS)
        zone = timezone.get_default_timezone()
        # Local midnights, so the window follows the business dates of settings.TIME_ZONE.
        requests = list(
            BloodRequest.objects.filter(
                requested_at__gte=datetime.combine(start, time.min, zone),
                requested_at__lt=datetime.combine(today + timedelta(days=1), time.min, zone),
            ).values_list(
                "recipient_blood_group", "requested_quantity", "reserved_quantity", "requested_at"
            )
        )
        units = list(live_units().filter(component=Component.RED_CELLS))
    first_request_on = min((clock.local_date(row[3]) for row in requests), default=None)
    days = observed_days(first_request_on, today)
    requested: Counter[str] = Counter()
    reserved: Counter[str] = Counter()
    for recipient, quantity, reserved_quantity, _ in requests:
        requested[recipient] += quantity
        reserved[recipient] += reserved_quantity
    available = [
        unit for unit in units if effective_status(unit, at=at, today=today) == UnitStatus.AVAILABLE
    ]
    groups = []
    for blood_group in BloodGroup:
        group_units = [unit for unit in available if unit.blood_group == blood_group]
        usable = sum(not is_expired(unit.expires_on, horizon_end) for unit in group_units)
        demand = weekly_demand(requested[blood_group], days)
        threshold = thresholds.stock_by_group[blood_group]
        groups.append(
            GroupRecommendation(
                blood_group=blood_group,
                requested_units=requested[blood_group],
                reserved_units=reserved[blood_group],
                weekly_demand=demand,
                available_units=len(group_units),
                usable_units=usable,
                threshold=threshold,
                recommended_units=recommend_weekly_order(demand, threshold, usable),
            )
        )
    return WeeklyRecommendation(
        at=at,
        history_start=start,
        history_end=today,
        horizon_end=horizon_end,
        observed_days=days,
        requests=len(requests),
        groups=tuple(groups),
    )
