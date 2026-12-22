"""R3: red cell compatibility, checked for the 64 donor and recipient combinations.

The table is written by hand from the statement: O receives O; A receives A or O; B receives B or
O; AB receives any group. An Rh negative recipient only receives Rh negative; Rh positive, both.
"""

import pytest

from blood_bank.domain.blood import BloodGroup, compatible_donor_groups

GROUPS = ("O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+")

# fmt: off
# 1 = the recipient (row) can receive red cells from the donor (column).
COMPATIBILITY = {
    #          O-  O+  A-  A+  B-  B+  AB- AB+
    "O-":     (1,  0,  0,  0,  0,  0,  0,  0),
    "O+":     (1,  1,  0,  0,  0,  0,  0,  0),
    "A-":     (1,  0,  1,  0,  0,  0,  0,  0),
    "A+":     (1,  1,  1,  1,  0,  0,  0,  0),
    "B-":     (1,  0,  0,  0,  1,  0,  0,  0),
    "B+":     (1,  1,  0,  0,  1,  1,  0,  0),
    "AB-":    (1,  0,  1,  0,  1,  0,  1,  0),
    "AB+":    (1,  1,  1,  1,  1,  1,  1,  1),
}
# fmt: on


def test_there_are_exactly_the_eight_groups_of_the_table():
    assert {group.value for group in BloodGroup} == set(GROUPS) == set(COMPATIBILITY)


@pytest.mark.parametrize(
    ("recipient", "donor", "expected"),
    [
        pytest.param(recipient, donor, bool(row[column]), id=f"{donor} to {recipient}")
        for recipient, row in COMPATIBILITY.items()
        for column, donor in enumerate(GROUPS)
    ],
)
def test_r3_compatibility_matches_the_statement_table(recipient, donor, expected):
    compatible = BloodGroup(donor) in compatible_donor_groups(BloodGroup(recipient))
    assert compatible is expected
