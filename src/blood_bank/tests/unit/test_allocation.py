"""R4: priority of the units a red cell request reserves, all or nothing.

Expected selections are worked out by hand from R3, R4 and R5.
"""

from datetime import date
from itertools import permutations

import pytest

from blood_bank.domain.allocation import (
    Allocation,
    AllocationOutcome,
    CandidateUnit,
    PriorityTier,
    RejectionReason,
    priority_tier,
    select_units,
)
from blood_bank.domain.blood import BloodGroup

IDENTICAL = PriorityTier.IDENTICAL
COMPATIBLE = PriorityTier.COMPATIBLE
O_NEGATIVE = PriorityTier.O_NEGATIVE

TODAY = date(2026, 12, 16)


def unit(unit_id: str, blood_group: str, expires_on: date) -> CandidateUnit:
    return CandidateUnit(unit_id, BloodGroup(blood_group), expires_on)


def fulfilled(*units: CandidateUnit, available: int) -> Allocation:
    return Allocation(
        outcome=AllocationOutcome.FULFILLED, units=units, available_compatible_units=available
    )


def rejected(reason: RejectionReason, available: int) -> Allocation:
    return Allocation(
        outcome=AllocationOutcome.REJECTED,
        units=(),
        available_compatible_units=available,
        rejection_reason=reason,
    )


@pytest.mark.parametrize(
    ("donor", "recipient", "expected"),
    [
        pytest.param("O-", "O-", IDENTICAL, id="O- is identical for an O- recipient"),
        pytest.param("O+", "O+", IDENTICAL, id="O+ identical"),
        pytest.param("A-", "A-", IDENTICAL, id="A- identical"),
        pytest.param("A+", "A+", IDENTICAL, id="A+ identical"),
        pytest.param("B-", "B-", IDENTICAL, id="B- identical"),
        pytest.param("B+", "B+", IDENTICAL, id="B+ identical"),
        pytest.param("AB-", "AB-", IDENTICAL, id="AB- identical"),
        pytest.param("AB+", "AB+", IDENTICAL, id="AB+ identical"),
        pytest.param("O-", "O+", O_NEGATIVE, id="O- last for O+"),
        pytest.param("O-", "A-", O_NEGATIVE, id="O- last for A-"),
        pytest.param("O-", "A+", O_NEGATIVE, id="O- last for A+"),
        pytest.param("O-", "B-", O_NEGATIVE, id="O- last for B-"),
        pytest.param("O-", "B+", O_NEGATIVE, id="O- last for B+"),
        pytest.param("O-", "AB-", O_NEGATIVE, id="O- last for AB-"),
        pytest.param("O-", "AB+", O_NEGATIVE, id="O- last for AB+"),
        pytest.param("O+", "A+", COMPATIBLE, id="O+ compatible for A+"),
        pytest.param("A-", "A+", COMPATIBLE, id="A- compatible for A+"),
        pytest.param("B-", "AB-", COMPATIBLE, id="B- compatible for AB-"),
        pytest.param("AB-", "AB+", COMPATIBLE, id="AB- compatible for AB+"),
        pytest.param("O+", "O-", None, id="Rh+ not for O-"),
        pytest.param("A+", "A-", None, id="Rh+ not for A-"),
        pytest.param("A-", "O-", None, id="A not for O"),
        pytest.param("B+", "A+", None, id="B not for A"),
        pytest.param("AB+", "B+", None, id="AB not for B"),
    ],
)
def test_r4_priority_tier(donor, recipient, expected):
    assert priority_tier(BloodGroup(donor), BloodGroup(recipient)) == expected


def test_r4_identical_group_before_a_compatible_unit_that_expires_earlier():
    compatible = unit("U-1", "O+", date(2026, 12, 17))
    identical = unit("U-2", "A+", date(2026, 12, 30))

    allocation = select_units(BloodGroup.A_POS, [compatible, identical], 1, TODAY)

    assert allocation == fulfilled(identical, available=2)


def test_r4_compatible_non_o_negative_before_an_o_negative_that_expires_earlier():
    o_negative = unit("U-1", "O-", date(2026, 12, 17))
    compatible = unit("U-2", "A-", date(2026, 12, 25))

    allocation = select_units(BloodGroup.A_POS, [o_negative, compatible], 1, TODAY)

    assert allocation == fulfilled(compatible, available=2)


def test_r4_o_negative_is_the_last_resort_for_another_group():
    o_negative = unit("U-1", "O-", date(2026, 12, 17))
    identical = unit("U-2", "B+", date(2026, 12, 30))
    compatible = unit("U-3", "O+", date(2026, 12, 28))

    allocation = select_units(BloodGroup.B_POS, [o_negative, identical, compatible], 3, TODAY)

    assert allocation == fulfilled(identical, compatible, o_negative, available=3)


def test_r4_o_negative_is_the_identical_group_for_an_o_negative_recipient():
    later = unit("U-1", "O-", date(2026, 12, 20))
    sooner = unit("U-2", "O-", date(2026, 12, 18))

    allocation = select_units(BloodGroup.O_NEG, [later, sooner], 1, TODAY)

    assert allocation == fulfilled(sooner, available=2)


def test_r4_earliest_expiry_first_within_a_tier():
    later = unit("U-1", "A+", date(2026, 12, 25))
    sooner = unit("U-2", "B-", date(2026, 12, 19))

    allocation = select_units(BloodGroup.AB_POS, [later, sooner], 1, TODAY)

    assert allocation == fulfilled(sooner, available=2)


def test_r4_unit_id_breaks_ties_in_tier_and_expiry():
    second = unit("U-1002", "O+", date(2026, 12, 20))
    first = unit("U-1001", "O+", date(2026, 12, 20))

    allocation = select_units(BloodGroup.O_POS, [second, first], 1, TODAY)

    assert allocation == fulfilled(first, available=2)


# For an A+ recipient, O+ and A- are both compatible groups other than O-: the same tier.
X1 = unit("X1", "O+", date(2026, 12, 20))
X2 = unit("X2", "A-", date(2026, 12, 20))


@pytest.mark.parametrize(
    "candidates", [pytest.param([X1, X2], id="X1 first"), pytest.param([X2, X1], id="X2 first")]
)
def test_r4_unit_id_breaks_ties_between_different_groups_of_the_same_tier(candidates):
    assert select_units(BloodGroup.A_POS, candidates, 1, TODAY) == fulfilled(X1, available=2)


def test_r3_incompatible_units_are_never_selected():
    incompatible = unit("U-1", "A+", date(2026, 12, 17))
    compatible = unit("U-2", "O-", date(2026, 12, 25))

    allocation = select_units(BloodGroup.A_NEG, [incompatible, compatible], 1, TODAY)

    assert allocation == fulfilled(compatible, available=1)


def test_r3_only_incompatible_units_reject_the_request():
    units = [unit("U-1", "O+", date(2026, 12, 20)), unit("U-2", "A+", date(2026, 12, 21))]

    allocation = select_units(BloodGroup.A_NEG, units, 1, TODAY)

    assert allocation == rejected(RejectionReason.NO_COMPATIBLE_UNITS, available=0)


def test_r5_expired_units_are_never_selected_nor_counted():
    expires_today = unit("U-1", "O+", TODAY)
    expired = unit("U-2", "O+", date(2026, 12, 10))
    valid = unit("U-3", "O+", date(2026, 12, 17))

    allocation = select_units(BloodGroup.O_POS, [expires_today, expired, valid], 1, TODAY)

    assert allocation == fulfilled(valid, available=1)


def test_r5_only_expired_units_reject_the_request():
    units = [unit("U-1", "O+", TODAY), unit("U-2", "O+", date(2026, 12, 1))]

    allocation = select_units(BloodGroup.O_POS, units, 1, TODAY)

    assert allocation == rejected(RejectionReason.NO_COMPATIBLE_UNITS, available=0)


# Ranking for an A+ recipient on 16-12: A+ 20-12, A+ 25-12 (identical); O+ 18-12, A- 19-12
# (compatible); O- 17-12 (last resort).
STOCK = (
    unit("U-1", "A+", date(2026, 12, 25)),
    unit("U-2", "A-", date(2026, 12, 19)),
    unit("U-3", "O+", date(2026, 12, 18)),
    unit("U-4", "O-", date(2026, 12, 17)),
    unit("U-5", "A+", date(2026, 12, 20)),
)
U1, U2, U3, U4, U5 = STOCK


def test_r4_a_multi_unit_request_takes_the_best_units_in_priority_order():
    allocation = select_units(BloodGroup.A_POS, STOCK, 3, TODAY)

    assert allocation == fulfilled(U5, U1, U3, available=5)


def test_r4_a_request_for_all_the_compatible_units_takes_them_all():
    allocation = select_units(BloodGroup.A_POS, STOCK, 5, TODAY)

    assert allocation == fulfilled(U5, U1, U3, U2, U4, available=5)


def test_all_or_nothing_insufficient_compatible_units_reserve_none():
    allocation = select_units(BloodGroup.A_POS, STOCK, 6, TODAY)

    assert allocation == rejected(RejectionReason.INSUFFICIENT_COMPATIBLE_UNITS, available=5)


def test_r4_the_selection_does_not_depend_on_the_input_order():
    selections = {select_units(BloodGroup.A_POS, order, 3, TODAY) for order in permutations(STOCK)}

    assert selections == {fulfilled(U5, U1, U3, available=5)}


def test_select_units_does_not_modify_the_candidates():
    candidates = list(STOCK)

    select_units(BloodGroup.A_POS, candidates, 3, TODAY)

    assert candidates == list(STOCK)


@pytest.mark.parametrize("quantity", [0, -1])
def test_select_units_requires_at_least_one_unit(quantity):
    with pytest.raises(ValueError, match="at least one unit"):
        select_units(BloodGroup.A_POS, STOCK, quantity, TODAY)
