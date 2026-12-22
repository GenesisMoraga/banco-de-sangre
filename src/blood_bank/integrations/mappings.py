"""The original files' Spanish values and their internal equivalents, in one place.

Only blood_bank.integrations knows the original vocabulary: the rest of the code uses the domain
enums.
"""

from collections.abc import Mapping
from typing import Final

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import UnitStatus

# The files write the groups as the domain does ("O-", "AB+").
BLOOD_GROUPS: Final[Mapping[str, BloodGroup]] = {group.value: group for group in BloodGroup}

COMPONENTS: Final[Mapping[str, Component]] = {
    "globulos_rojos": Component.RED_CELLS,
    "plaquetas": Component.PLATELETS,
    "plasma": Component.PLASMA,
}

UNIT_STATUSES: Final[Mapping[str, UnitStatus]] = {
    "disponible": UnitStatus.AVAILABLE,
    "reservada": UnitStatus.RESERVED,
    "transfundida": UnitStatus.TRANSFUSED,
    "descartada": UnitStatus.DISCARDED,
}

YES_NO: Final[Mapping[str, bool]] = {"si": True, "no": False}
