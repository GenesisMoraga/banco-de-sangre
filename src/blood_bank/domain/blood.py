"""Blood groups and components: shelf life (R1), expiry (R5) and red cell compatibility (R3)."""

from datetime import date, timedelta
from enum import StrEnum
from typing import Final


class BloodGroup(StrEnum):
    O_NEG = "O-"
    O_POS = "O+"
    A_NEG = "A-"
    A_POS = "A+"
    B_NEG = "B-"
    B_POS = "B+"
    AB_NEG = "AB-"
    AB_POS = "AB+"


class Component(StrEnum):
    RED_CELLS = "red_cells"
    PLATELETS = "platelets"
    PLASMA = "plasma"


# R1: the statement's example values, not a clinical norm.
SHELF_LIFE_DAYS: Final = {
    Component.RED_CELLS: 42,
    Component.PLATELETS: 5,
    Component.PLASMA: 365,
}


def expiration_date(component: Component, collected_on: date) -> date:
    """R1: the date a unit expires, counting its shelf life from the collection date."""
    return collected_on + timedelta(days=SHELF_LIFE_DAYS[component])


def is_expired(expires_on: date, today: date) -> bool:
    """R5: a unit is expired from its expiry date on; today is a local date."""
    return today >= expires_on


def days_until_expiration(expires_on: date, today: date) -> int:
    """Days left before the expiry date: 1 on the day before it, 0 or less once expired."""
    return (expires_on - today).days


# R3, simplified rules of the statement: O receives O; A receives A or O; B receives B or O; AB
# receives any group.
_ABO_DONORS: Final = {"O": {"O"}, "A": {"A", "O"}, "B": {"B", "O"}, "AB": {"O", "A", "B", "AB"}}


def compatible_donor_groups(recipient: BloodGroup) -> frozenset[BloodGroup]:
    """R3, red cells only: the donor groups a recipient can receive.

    An Rh negative recipient only receives Rh negative units; an Rh positive one receives both.
    """
    recipient_abo, recipient_rh = recipient[:-1], recipient[-1]
    return frozenset(
        donor
        for donor in BloodGroup
        if donor[:-1] in _ABO_DONORS[recipient_abo] and (recipient_rh == "+" or donor[-1] == "-")
    )
