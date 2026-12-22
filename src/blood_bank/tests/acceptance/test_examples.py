"""Tests of the acceptance examples adapter.

They check that each case of ejemplos_aceptacion.json is read correctly, not that the application
satisfies the criterion: the CA1-CA7 tests arrive with the stages that implement each criterion.
Expected values are copied from the JSON file.
"""

import json
from datetime import date

import pytest

from blood_bank.tests.acceptance.examples import (
    EXAMPLES_PATH,
    DonorCallExample,
    DonorExample,
    ExpiredUnitExample,
    RejectionExample,
    ReservationExample,
    RetryExample,
    ShelfLifeExample,
    StockUnit,
    load_acceptance_examples,
)


def test_reads_the_reference_date():
    assert load_acceptance_examples().reference_date == date(2026, 12, 16)


def test_reads_ca1_stock_and_expected_reservation():
    assert load_acceptance_examples().ca1 == ReservationExample(
        recipient_blood_group="O+",
        units=(
            StockUnit(unit_id="U-101", blood_group="O+", expires_on=date(2026, 12, 20)),
            StockUnit(unit_id="U-102", blood_group="O+", expires_on=date(2026, 12, 18)),
        ),
        expected_reserved_unit_id="U-102",
    )


def test_reads_ca2_units_without_component_or_status_and_the_unit_left_for_last():
    assert load_acceptance_examples().ca2 == ReservationExample(
        recipient_blood_group="A+",
        units=(
            StockUnit(unit_id="U-301", blood_group="A-", expires_on=date(2026, 12, 25)),
            StockUnit(unit_id="U-302", blood_group="O+", expires_on=date(2026, 12, 20)),
            StockUnit(unit_id="U-303", blood_group="O-", expires_on=date(2026, 12, 22)),
        ),
        expected_reserved_unit_id="U-302",
        expected_last_resort_unit_id="U-303",
    )


def test_reads_ca3_and_keeps_the_expected_rejection_text_verbatim():
    assert load_acceptance_examples().ca3 == RejectionExample(
        recipient_blood_group="A-",
        units=(
            StockUnit(unit_id="U-401", blood_group="O+", expires_on=date(2026, 12, 20)),
            StockUnit(unit_id="U-402", blood_group="A+", expires_on=date(2026, 12, 21)),
        ),
        expected_text="rechazada: sin unidades compatibles",
    )


def test_reads_ca4_collection_dates_expected_expiries_and_alert_text():
    assert load_acceptance_examples().ca4 == ShelfLifeExample(
        red_cells_collected_on=date(2026, 11, 5),
        expected_red_cells_expires_on=date(2026, 12, 17),
        platelets_collected_on=date(2026, 12, 12),
        expected_platelets_expires_on=date(2026, 12, 17),
        expected_platelets_alert_text="vence en 1 día",
    )


def test_reads_ca5_request_id_submissions_and_expected_reservations():
    assert load_acceptance_examples().ca5 == RetryExample(
        request_id="REQ-9001", submissions=2, expected_reservations=1
    )


def test_reads_ca6_unit_and_assumes_a_recipient_of_the_unit_group():
    assert load_acceptance_examples().ca6 == ExpiredUnitExample(
        unit_id="U-501",
        blood_group="O+",
        collected_on=date(2026, 11, 1),
        recipient_blood_group="O+",
        expected_text="rechazada y la unidad queda descartada (venció el 2026-12-13)",
    )


def test_reads_ca7_donors_as_not_deferred_donors_of_the_group_in_alert():
    assert load_acceptance_examples().ca7 == DonorCallExample(
        blood_group="O-",
        donors=(
            DonorExample(donor_id="D-10", last_donation_on=date(2026, 9, 10), deferred=False),
            DonorExample(donor_id="D-11", last_donation_on=date(2026, 10, 1), deferred=False),
        ),
        expected_eligible_donor_ids=("D-10",),
    )


def test_reads_each_ca4_expected_expiry_from_its_own_field(tmp_path):
    """The original file gives both components the same expected expiry, which hides a swap."""
    raw = json.loads(EXAMPLES_PATH.read_text(encoding="utf-8"))
    raw["CA4"]["plaquetas_esperado_vence"] = "2026-12-18"
    modified = tmp_path / "ejemplos_aceptacion.json"
    modified.write_text(json.dumps(raw), encoding="utf-8")

    ca4 = load_acceptance_examples(modified).ca4

    assert ca4.expected_red_cells_expires_on == date(2026, 12, 17)
    assert ca4.expected_platelets_expires_on == date(2026, 12, 18)


@pytest.mark.parametrize(
    ("pick_unit", "field", "value"),
    [
        (lambda raw: raw["CA1"]["unidades"][0], "estado", "reservada"),
        (lambda raw: raw["CA6"]["unidad"], "componente", "plaquetas"),
    ],
    ids=["CA1 reserved unit", "CA6 platelets unit"],
)
def test_rejects_a_stated_unit_that_is_not_an_available_red_cell_unit(
    tmp_path, pick_unit, field, value
):
    """The adapter drops component and status, so a value it would lose must fail loudly."""
    raw = json.loads(EXAMPLES_PATH.read_text(encoding="utf-8"))
    pick_unit(raw)[field] = value
    modified = tmp_path / "ejemplos_aceptacion.json"
    modified.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="is not an available red cell unit"):
        load_acceptance_examples(modified)
