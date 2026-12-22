"""R8: donor eligibility and call order. Dates were checked with GNU date."""

from datetime import date

import pytest

from blood_bank.domain.blood import BloodGroup
from blood_bank.domain.donors import CandidateDonor, donor_call_list, is_eligible

TODAY = date(2026, 12, 16)


@pytest.mark.parametrize(
    ("last_donation_on", "today", "expected"),
    [
        pytest.param(date(2026, 9, 18), TODAY, False, id="89 days"),
        pytest.param(date(2026, 9, 17), TODAY, True, id="90 days"),
        pytest.param(date(2026, 9, 16), TODAY, True, id="91 days"),
        pytest.param(TODAY, TODAY, False, id="donated today"),
        pytest.param(date(2027, 12, 3), date(2028, 3, 1), False, id="89 days through feb 29"),
        pytest.param(date(2027, 12, 2), date(2028, 3, 1), True, id="90 days through feb 29"),
    ],
)
def test_r8_eligible_from_90_days_after_the_last_donation(last_donation_on, today, expected):
    assert is_eligible(last_donation_on, False, today) is expected


@pytest.mark.parametrize(
    "last_donation_on",
    [pytest.param(date(2026, 9, 16), id="91 days"), pytest.param(date(2026, 9, 18), id="89 days")],
)
def test_r8_a_deferred_donor_is_never_eligible(last_donation_on):
    assert is_eligible(last_donation_on, True, TODAY) is False


def donor(donor_id: str, blood_group: str, last_donation_on: date, deferred: bool = False):
    return CandidateDonor(donor_id, BloodGroup(blood_group), last_donation_on, deferred)


def test_r8_call_list_has_only_eligible_donors_of_the_group_longest_without_donating_first():
    recent = donor("D-1", "O-", date(2026, 11, 1))
    deferred = donor("D-2", "O-", date(2026, 1, 10), deferred=True)
    other_group = donor("D-3", "O+", date(2026, 2, 1))
    later = donor("D-4", "O-", date(2026, 8, 1))
    earlier = donor("D-5", "O-", date(2026, 5, 1))

    call_list = donor_call_list(
        BloodGroup.O_NEG, [recent, deferred, other_group, later, earlier], TODAY
    )

    assert call_list == (earlier, later)


def test_r8_donor_id_breaks_ties_between_equal_last_donations():
    second = donor("D-31", "A+", date(2026, 6, 1))
    first = donor("D-30", "A+", date(2026, 6, 1))

    assert donor_call_list(BloodGroup.A_POS, [second, first], TODAY) == (first, second)


@pytest.mark.parametrize(
    "donors",
    [
        pytest.param([], id="no donors"),
        pytest.param([donor("D-1", "O-", date(2026, 11, 1))], id="no eligible donor"),
        pytest.param([donor("D-1", "O+", date(2026, 1, 1))], id="no donor of the group"),
    ],
)
def test_r8_empty_call_list(donors):
    assert donor_call_list(BloodGroup.O_NEG, donors, TODAY) == ()
