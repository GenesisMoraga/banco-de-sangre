"""CA4 and CA7 from 02_banco_sangre/ejemplos_aceptacion.json, through the services.

Thresholds come from the original umbrales.json; the expected results only from the examples.
"""

from datetime import UTC, datetime

import pytest

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.integrations.dataset import read_thresholds
from blood_bank.models import BloodUnit
from blood_bank.services.donations import DonationInput, register_donation
from blood_bank.services.reporting import alerts, donor_call_list
from blood_bank.tests.acceptance.examples import load_acceptance_examples
from blood_bank.tests.builders import create_donor
from blood_bank.tests.integrity import assert_invariants, stored_rows
from config.paths import ORIGINAL_DATASET_DIR

pytestmark = pytest.mark.django_db

EXAMPLES = load_acceptance_examples()
THRESHOLDS = read_thresholds(ORIGINAL_DATASET_DIR / "umbrales.json")


def test_the_examples_are_read_on_the_reference_date(fake_clock):
    # 13:00 UTC is 10:00 in Santiago (UTC-3 in December).
    assert fake_clock() == datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
    assert EXAMPLES.reference_date.isoformat() == "2026-12-16"


def test_ca4_donations_expire_by_component_and_platelets_alert_one_day_before(fake_clock):
    ca4 = EXAMPLES.ca4
    # CA assumption: the group does not change the expected result.
    register_donation(
        DonationInput("CA4-GR", BloodGroup.O_POS, Component.RED_CELLS, ca4.red_cells_collected_on),
        fake_clock,
    )
    register_donation(
        DonationInput("CA4-PQ", BloodGroup.O_POS, Component.PLATELETS, ca4.platelets_collected_on),
        fake_clock,
    )

    stored = dict(BloodUnit.objects.values_list("unit_id", "expires_on"))
    assert stored == {
        "CA4-GR": ca4.expected_red_cells_expires_on,
        "CA4-PQ": ca4.expected_platelets_expires_on,
    }
    assert set(BloodUnit.objects.values_list("status", flat=True)) == {"available"}

    expiring = {item.unit.unit_id: item for item in alerts(fake_clock(), THRESHOLDS).expiring_units}
    platelets = expiring["CA4-PQ"]
    assert (platelets.status, platelets.days_left) == ("available", 1)
    # The example's text, pinned here: the services return structured data.
    assert ca4.expected_platelets_alert_text == "vence en 1 día"
    assert_invariants()


def test_ca7_only_donors_90_days_or_more_since_their_last_donation_are_called(fake_clock):
    ca7 = EXAMPLES.ca7
    for donor in ca7.donors:
        create_donor(
            donor_id=donor.donor_id,
            blood_group=ca7.blood_group,
            last_donation_on=donor.last_donation_on,
            deferred=donor.deferred,
        )
    before = stored_rows()

    # No O- unit in stock: the group is in alert, the situation that calls for donors.
    call = donor_call_list(BloodGroup(ca7.blood_group), fake_clock(), THRESHOLDS)

    assert tuple(donor.donor_id for donor in call.donors) == ca7.expected_eligible_donor_ids
    assert (call.stock.available_units, call.stock.in_alert) == (0, True)
    assert stored_rows() == before
