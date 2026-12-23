"""R7 alerts and the R8 call list, read at an instant from the stored inventory (#7, #8).

The domain rules have their own unit tests: these check what the services select from
PostgreSQL, at the local date of the instant, without maintenance and without writing.
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.integrations.dataset import Thresholds
from blood_bank.services import reporting
from blood_bank.services.donations import DonationInput, register_donation
from blood_bank.services.reporting import alerts, donor_call_list
from blood_bank.tests.builders import (
    AT,
    create_available_unit,
    create_donor,
    create_event,
    create_reserved_unit,
    create_unit,
)
from blood_bank.tests.conftest import FakeClock
from blood_bank.tests.integration.test_reads import committed_meanwhile
from blood_bank.tests.integrity import stored_rows

pytestmark = pytest.mark.django_db

# 12:00 on 16-12 in Santiago (UTC-3); a unit reserved at AT (08:00) is held until 08:00 on 17-12.
NOON = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
# 23:00 on 16-12 in Santiago, already 17-12 in UTC.
LATE_EVENING = datetime(2026, 12, 17, 2, 0, tzinfo=UTC)
HOLD_END = AT + timedelta(hours=24)


def thresholds(**stock: int) -> Thresholds:
    """A threshold of 0 (never low) for every group but the given ones, e.g. O_NEG=2."""
    return Thresholds(
        stock_by_group={group: stock.get(group.name, 0) for group in BloodGroup},
        expiry_alert_days={Component.RED_CELLS: 3, Component.PLASMA: 3, Component.PLATELETS: 1},
    )


def terminal_unit(status: str, **fields) -> str:
    unit = create_unit(status=status, **fields)
    create_event(unit=unit, to_status=status, reason="imported")
    return unit.unit_id


def expiring(at: datetime) -> list[tuple[str, str, int]]:
    return [
        (item.unit.unit_id, item.status, item.days_left)
        for item in alerts(FakeClock(at), thresholds()).expiring_units
    ]


# --- expiry alerts -----------------------------------------------------------------------------


def test_8_units_within_their_component_window_are_about_to_expire():
    create_available_unit(unit_id="R-1", expires_on=date(2026, 12, 17))
    create_available_unit(unit_id="R-3", expires_on=date(2026, 12, 19))
    create_available_unit(unit_id="P-1", component="platelets", expires_on=date(2026, 12, 17))
    create_available_unit(unit_id="Q-3", component="plasma", expires_on=date(2026, 12, 19))
    # Out of their windows, or expired (R5: from the expiry date on).
    create_available_unit(unit_id="R-4", expires_on=date(2026, 12, 20))
    create_available_unit(unit_id="P-2", component="platelets", expires_on=date(2026, 12, 18))
    create_available_unit(unit_id="R-0", expires_on=date(2026, 12, 16))

    assert expiring(NOON) == [
        ("P-1", "available", 1),
        ("R-1", "available", 1),
        ("Q-3", "available", 3),
        ("R-3", "available", 3),
    ]


def test_8_reserved_units_are_included_with_their_effective_status():
    create_reserved_unit(reserved_at=AT, unit_id="R-H", expires_on=date(2026, 12, 18))
    create_reserved_unit(
        reserved_at=AT - timedelta(days=1), unit_id="R-E", expires_on=date(2026, 12, 18)
    )
    terminal_unit("transfused", expires_on=date(2026, 12, 18))
    terminal_unit("discarded", expires_on=date(2026, 12, 18))

    # R-E's hold ended at 08:00 on 16-12: it is effectively available again.
    assert expiring(NOON) == [("R-E", "available", 2), ("R-H", "reserved", 2)]


def test_8_the_days_left_count_from_the_local_date_of_the_instant():
    create_available_unit(unit_id="R-1", expires_on=date(2026, 12, 17))
    # Still 16-12 in Santiago: one day left, not expired.
    assert expiring(LATE_EVENING) == [("R-1", "available", 1)]


# --- low stock ---------------------------------------------------------------------------------


def stock_alerts(at: datetime, limits: Thresholds) -> dict[str, tuple[int, int]]:
    return {
        stock.blood_group: (stock.available_units, stock.threshold)
        for stock in alerts(FakeClock(at), limits).low_stock
    }


def test_8_a_group_is_in_low_stock_strictly_under_its_threshold():
    for group, count in (("O-", 2), ("A-", 1), ("O+", 3)):
        for _ in range(count):
            create_available_unit(blood_group=group)

    limits = thresholds(O_NEG=2, A_NEG=2, O_POS=1, AB_NEG=1, B_POS=0)

    # O- equals its threshold, O+ is over it and B+ has 0 of 0: none of them is in alert.
    assert stock_alerts(NOON, limits) == {"A-": (1, 2), "AB-": (0, 1)}


def test_8_only_red_cells_effectively_available_count_as_stock():
    counted = [
        create_available_unit(blood_group="O-"),
        # Its hold is over but not processed yet: effectively available.
        create_reserved_unit(reserved_at=AT - timedelta(days=1), blood_group="O-").unit,
    ]
    create_reserved_unit(reserved_at=AT, blood_group="O-")
    create_available_unit(blood_group="O-", expires_on=date(2026, 12, 16))
    create_available_unit(blood_group="O-", component="platelets", expires_on=date(2026, 12, 19))
    terminal_unit("transfused", blood_group="O-")
    terminal_unit("discarded", blood_group="O-")

    assert stock_alerts(NOON, thresholds(O_NEG=3)) == {"O-": (len(counted), 3)}


def test_8_r7_reads_write_nothing_and_take_one_query(django_assert_num_queries):
    create_reserved_unit(reserved_at=AT - timedelta(days=1), expires_on=date(2026, 12, 17))
    create_available_unit(expires_on=date(2026, 12, 16))
    before = stored_rows()

    with django_assert_num_queries(1):
        result = alerts(FakeClock(NOON), thresholds(O_NEG=5))

    assert result.at == NOON
    assert stored_rows() == before


# --- donor call list ---------------------------------------------------------------------------


def test_7_eligible_donors_of_the_group_are_called_longest_without_donating_first():
    # 91, 90 and 89 days before 16-12 (R8: 90 or more).
    create_donor(donor_id="D-91", blood_group="O-", last_donation_on=date(2026, 9, 16))
    create_donor(donor_id="D-90", blood_group="O-", last_donation_on=date(2026, 9, 17))
    create_donor(donor_id="D-89", blood_group="O-", last_donation_on=date(2026, 9, 18))
    # The same date: by donor_id.
    create_donor(donor_id="D-90B", blood_group="O-", last_donation_on=date(2026, 9, 17))
    create_donor(
        donor_id="D-DEF", blood_group="O-", last_donation_on=date(2026, 1, 1), deferred=True
    )
    create_donor(donor_id="D-POS", blood_group="O+", last_donation_on=date(2026, 1, 1))
    before = stored_rows()

    call = donor_call_list(BloodGroup.O_NEG, FakeClock(NOON), thresholds())

    assert [donor.donor_id for donor in call.donors] == ["D-91", "D-90", "D-90B"]
    assert call.at == NOON
    assert stored_rows() == before


def test_7_eligibility_counts_days_from_the_local_date_of_the_instant():
    # 90 days before 17-12 (the UTC date), 89 before 16-12 (the local date).
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 9, 18))
    assert donor_call_list(BloodGroup.O_NEG, FakeClock(LATE_EVENING), thresholds()).donors == ()


@pytest.mark.parametrize(("units", "in_alert"), [(1, True), (2, False)])
def test_7_the_call_list_tells_whether_its_group_is_in_low_stock(units, in_alert):
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 1, 1))
    for _ in range(units):
        create_available_unit(blood_group="O-")
    create_available_unit(blood_group="A-")

    call = donor_call_list(BloodGroup.O_NEG, FakeClock(NOON), thresholds(O_NEG=2, A_NEG=5))

    # The list does not depend on the alert.
    assert [donor.donor_id for donor in call.donors] == ["D-1"]
    assert (call.stock.blood_group, call.stock.available_units, call.stock.threshold) == (
        "O-",
        units,
        2,
    )
    assert call.stock.in_alert is in_alert


def test_7_a_group_without_eligible_donors_has_an_empty_list():
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 12, 1))
    call = donor_call_list(BloodGroup.AB_NEG, FakeClock(NOON), thresholds(AB_NEG=2))
    assert (call.donors, call.stock.in_alert) == ((), True)


@pytest.mark.django_db(transaction=True)
def test_d6_the_call_list_and_its_stock_are_read_from_one_snapshot(monkeypatch):
    create_donor(donor_id="D-1", blood_group="O-", last_donation_on=date(2026, 1, 1))
    for _ in range(9):
        create_available_unit(blood_group="O-")
    limits = thresholds(O_NEG=10)
    donation = DonationInput(
        "U-NEW", BloodGroup.O_NEG, Component.RED_CELLS, date(2026, 12, 16), donor_id="D-1"
    )
    read_stocks = reporting._group_stocks

    def donated_between_the_two_queries(*args, **kwargs):
        stocks = read_stocks(*args, **kwargs)
        committed_meanwhile(lambda: register_donation(donation, FakeClock(NOON)))
        return stocks

    monkeypatch.setattr(reporting, "_group_stocks", donated_between_the_two_queries)
    call = donor_call_list(BloodGroup.O_NEG, FakeClock(NOON), limits)

    # Before the donation: 9 units, in alert, and D-1 still eligible.
    assert (call.stock.available_units, call.stock.in_alert) == (9, True)
    assert [donor.donor_id for donor in call.donors] == ["D-1"]

    monkeypatch.undo()
    later = donor_call_list(BloodGroup.O_NEG, FakeClock(NOON), limits)
    assert (later.stock.available_units, later.stock.in_alert, later.donors) == (10, False, ())
