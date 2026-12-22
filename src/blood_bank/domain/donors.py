"""R8: eligible donors and the order in which to call them."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Final

from blood_bank.domain.blood import BloodGroup

# R8: days that must pass since the last donation.
DONATION_INTERVAL_DAYS: Final = 90


@dataclass(frozen=True)
class CandidateDonor:
    donor_id: str
    blood_group: BloodGroup
    last_donation_on: date
    deferred: bool


def is_eligible(last_donation_on: date, deferred: bool, today: date) -> bool:
    """R8: not deferred and last donated 90 days or more before today."""
    return not deferred and (today - last_donation_on).days >= DONATION_INTERVAL_DAYS


def donor_call_list(
    blood_group: BloodGroup, donors: Iterable[CandidateDonor], today: date
) -> tuple[CandidateDonor, ...]:
    """R8: eligible donors of a group, longest without donating first, then by donor_id."""
    return tuple(
        sorted(
            (
                donor
                for donor in donors
                if donor.blood_group == blood_group
                and is_eligible(donor.last_donation_on, donor.deferred, today)
            ),
            key=lambda donor: (donor.last_donation_on, donor.donor_id),
        )
    )
