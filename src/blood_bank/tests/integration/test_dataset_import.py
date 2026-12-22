"""#33: the initial import of the dataset, its legacy reservations and events, and re-imports."""

import csv
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import DataError

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import UnitStatus, effective_unit_status
from blood_bank.integrations.dataset import (
    Dataset,
    DonorRecord,
    FacilityRecord,
    UnitRecord,
    read_dataset,
)
from blood_bank.models import (
    BloodUnit,
    BloodUnitEvent,
    Donor,
    HealthcareFacility,
    Reservation,
)
from blood_bank.services.dataset_import import (
    ImportConflictError,
    ImportSummary,
    import_dataset,
)
from blood_bank.services.inventory import ClockRegressionError
from blood_bank.tests.builders import create_event
from blood_bank.tests.integration.test_inventory import inventory_lock_held_here
from blood_bank.tests.integrity import assert_invariants
from config.paths import ORIGINAL_DATASET_DIR

pytestmark = pytest.mark.django_db

# 08:00 in Santiago (UTC-3 in December), the import instant of the demo (plan section 4).
IMPORT_AT = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
HOLD_END = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 16, 19, 0, tzinfo=UTC)
LEGACY_RESERVED_UNITS = {
    "U-1022", "U-1037", "U-1071", "U-1076", "U-1088", "U-1094", "U-1109",
    "U-1116", "U-1123", "U-1131", "U-1141", "U-1145", "U-1147", "U-1149",
}  # fmt: skip
EXPIRED_BUT_AVAILABLE_ON_DECEMBER_16 = {
    "U-1021", "U-1038", "U-1053", "U-1061", "U-1084", "U-1086", "U-1105", "U-1107",
    "U-1138", "U-1140", "U-1142", "U-1143", "U-1150", "U-1167", "U-1168", "U-1171",
}  # fmt: skip

SYNTHETIC = Dataset(
    donors=(DonorRecord("007", BloodGroup.AB_NEG, date(2026, 9, 30), True),),
    facilities=(FacilityRecord("000123", "Clínica (ficticia)", "05", "05101", "07"),),
    units=(
        UnitRecord(
            "B-1", BloodGroup.O_NEG, Component.RED_CELLS, date(2026, 12, 10), UnitStatus.RESERVED
        ),
        UnitRecord(
            "B-2", BloodGroup.A_POS, Component.PLASMA, date(2026, 12, 1), UnitStatus.AVAILABLE
        ),
    ),
)


def import_original(at: datetime = IMPORT_AT) -> ImportSummary:
    return import_dataset(read_dataset(ORIGINAL_DATASET_DIR), now=lambda: at)


def snapshot() -> dict[str, list[dict]]:
    """Every stored row, to prove an import changed nothing."""
    models = (Donor, HealthcareFacility, BloodUnit, Reservation, BloodUnitEvent)
    return {model.__name__: list(model.objects.order_by("pk").values()) for model in models}


def test_33_imports_the_original_dataset():
    assert import_original() == ImportSummary(
        donors=80, facilities=1, units=200, reservations=14, events=200
    )
    assert (Donor.objects.count(), Donor.objects.filter(deferred=True).count()) == (80, 8)
    assert list(HealthcareFacility.objects.values()) == [
        {
            "deis_code": "999003",
            "name": "Hospital Aurora (ficticio)",
            "region_code": "13",
            "commune_code": "13101",
            "health_service_code": "11",
        }
    ]
    assert Counter(BloodUnit.objects.values_list("status", flat=True)) == {
        "available": 126,
        "transfused": 42,
        "discarded": 18,
        "reserved": 14,
    }
    assert_invariants()


@pytest.mark.parametrize(
    ("unit_id", "component", "collected_on", "expires_on"),
    [
        ("U-1001", "plasma", date(2026, 10, 12), date(2027, 10, 12)),
        ("U-1002", "red_cells", date(2026, 12, 3), date(2027, 1, 14)),
        ("U-1038", "platelets", date(2026, 12, 11), date(2026, 12, 16)),
    ],
)
def test_33_each_unit_expires_by_the_shelf_life_of_its_component(
    unit_id, component, collected_on, expires_on
):
    import_original()
    unit = BloodUnit.objects.get(unit_id=unit_id)
    assert (unit.component, unit.collected_on, unit.expires_on) == (
        component,
        collected_on,
        expires_on,
    )
    assert (unit.created_at, unit.donor) == (IMPORT_AT, None)


def test_33_units_listed_as_reserved_get_a_legacy_reservation_from_the_import_instant():
    import_original()
    reservations = Reservation.objects.all()
    assert {reservation.unit_id for reservation in reservations} == LEGACY_RESERVED_UNITS
    assert set(
        reservations.values_list(
            "origin", "request", "status", "created_at", "expires_at", "finished_at"
        )
    ) == {("legacy_import", None, "active", IMPORT_AT, HOLD_END, None)}
    assert set(
        BloodUnit.objects.filter(unit_id__in=LEGACY_RESERVED_UNITS).values_list("status", flat=True)
    ) == {"reserved"}


def test_33_each_unit_gets_one_imported_event_in_file_order():
    import_original()
    with (ORIGINAL_DATASET_DIR / "unidades.csv").open(encoding="utf-8", newline="") as file:
        file_order = [row["unidad_id"] for row in csv.DictReader(file)]

    events = list(BloodUnitEvent.objects.order_by("id"))
    assert [event.unit_id for event in events] == file_order
    statuses = dict(BloodUnit.objects.values_list("unit_id", "status"))
    reservations = dict(Reservation.objects.values_list("unit_id", "pk"))
    for event in events:
        assert (event.from_status, event.to_status, event.reason) == (
            None,
            statuses[event.unit_id],
            "imported",
        )
        assert (event.occurred_at, event.request_id) == (IMPORT_AT, None)
        assert event.reservation_id == reservations.get(event.unit_id)
    assert_invariants()


def test_33_expired_units_keep_their_imported_status_until_the_expiry_is_processed():
    """The import records the file; R5 applies to the effective status, never by rewriting it."""
    import_original()
    today = date(2026, 12, 16)
    expired = BloodUnit.objects.filter(status__in=["available", "reserved"], expires_on__lte=today)

    assert {unit.unit_id for unit in expired} == EXPIRED_BUT_AVAILABLE_ON_DECEMBER_16
    assert {unit.status for unit in expired} == {"available"}
    assert not BloodUnitEvent.objects.filter(reason="expired").exists()
    assert {
        effective_unit_status(unit.status, unit.expires_on, None, at=IMPORT_AT, today=today)
        for unit in expired
    } == {"discarded"}


def test_33_the_valid_red_cell_stock_right_after_the_import():
    import_original()
    stock = BloodUnit.objects.filter(
        component="red_cells", status="available", expires_on__gt=date(2026, 12, 16)
    )
    assert Counter(stock.values_list("blood_group", flat=True)) == {
        "O-": 9,
        "O+": 29,
        "A-": 6,
        "A+": 29,
        "B-": 3,
        "B+": 6,
        "AB+": 2,
    }


def test_33_a_second_import_creates_and_changes_nothing():
    import_original()
    before = snapshot()

    assert import_original(at=LATER) == ImportSummary(0, 0, 0, 0, 0)
    assert snapshot() == before


def test_33_a_reimport_keeps_later_changes_and_does_not_restart_legacy_holds():
    import_original()
    transfused_at = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)
    reservation = Reservation.objects.get(unit_id="U-1022")
    Reservation.objects.filter(pk=reservation.pk).update(
        status="transfused", finished_at=transfused_at
    )
    BloodUnit.objects.filter(unit_id="U-1022").update(status="transfused")
    create_event(
        unit_id="U-1022",
        from_status="reserved",
        to_status="transfused",
        reason="transfused",
        reservation=reservation,
        occurred_at=transfused_at,
    )
    Donor.objects.filter(donor_id="D-1").update(last_donation_on=date(2026, 12, 16))
    changed = snapshot()

    assert import_original(at=LATER) == ImportSummary(0, 0, 0, 0, 0)
    assert snapshot() == changed
    assert not Reservation.objects.filter(unit_id="U-1022", status="active").exists()
    assert_invariants()


def test_33_a_reimport_creates_only_the_records_the_database_lacks():
    import_dataset(SYNTHETIC, now=lambda: IMPORT_AT)
    before = snapshot()
    new_unit = UnitRecord(
        "B-3", BloodGroup.B_NEG, Component.RED_CELLS, date(2026, 12, 12), UnitStatus.RESERVED
    )
    new_donor = DonorRecord("D-9", BloodGroup.O_POS, date(2026, 5, 2), False)
    extended = Dataset(
        donors=(*SYNTHETIC.donors, new_donor),
        facilities=SYNTHETIC.facilities,
        units=(*SYNTHETIC.units, new_unit),
    )

    assert import_dataset(extended, now=lambda: LATER) == ImportSummary(1, 0, 1, 1, 1)
    after = snapshot()
    for name, rows in before.items():
        assert all(row in after[name] for row in rows), f"a stored {name} row changed"
    new_reservation = Reservation.objects.get(unit_id="B-3")
    assert (new_reservation.created_at, new_reservation.expires_at) == (
        LATER,
        datetime(2026, 12, 17, 19, 0, tzinfo=UTC),
    )
    assert BloodUnitEvent.objects.get(unit_id="B-3").occurred_at == LATER
    assert_invariants()


@pytest.mark.parametrize(
    ("changed", "fragment"),
    [
        (
            replace(SYNTHETIC, units=(replace(SYNTHETIC.units[0], blood_group="A-"),)),
            r"B-1.*blood_group",
        ),
        (
            replace(SYNTHETIC, units=(replace(SYNTHETIC.units[0], component="plasma"),)),
            r"B-1.*component",
        ),
        (
            replace(
                SYNTHETIC, units=(replace(SYNTHETIC.units[0], collected_on=date(2026, 12, 11)),)
            ),
            r"B-1.*collected_on",
        ),
        (
            replace(SYNTHETIC, donors=(replace(SYNTHETIC.donors[0], blood_group="O-"),)),
            r"007.*blood_group",
        ),
        (
            replace(SYNTHETIC, facilities=(replace(SYNTHETIC.facilities[0], name="Otra"),)),
            r"000123.*name",
        ),
    ],
)
def test_33_a_record_that_contradicts_a_stored_row_stops_the_import(changed, fragment):
    import_dataset(SYNTHETIC, now=lambda: IMPORT_AT)
    before = snapshot()
    new_unit = UnitRecord(
        "B-3", BloodGroup.B_NEG, Component.RED_CELLS, date(2026, 12, 12), UnitStatus.AVAILABLE
    )

    with pytest.raises(ImportConflictError, match=fragment):
        import_dataset(replace(changed, units=(*changed.units, new_unit)), now=lambda: LATER)
    assert snapshot() == before


def test_33_a_failure_while_writing_leaves_nothing_behind():
    too_long = UnitRecord(
        "U" * 40, BloodGroup.O_NEG, Component.RED_CELLS, date(2026, 12, 10), UnitStatus.AVAILABLE
    )
    dataset = replace(SYNTHETIC, units=(*SYNTHETIC.units, too_long))
    with pytest.raises(DataError):
        import_dataset(dataset, now=lambda: IMPORT_AT)
    assert all(rows == [] for rows in snapshot().values())


def test_33_the_import_instant_must_be_timezone_aware():
    with pytest.raises(ValueError):
        import_dataset(SYNTHETIC, now=lambda: datetime(2026, 12, 16, 8, 0))  # noqa: DTZ001
    assert all(rows == [] for rows in snapshot().values())


def test_33_the_import_instant_is_read_under_the_inventory_lock():
    def now() -> datetime:
        assert inventory_lock_held_here()
        return IMPORT_AT

    assert import_dataset(SYNTHETIC, now=now).units == 2


def test_33_an_import_with_nothing_new_never_fails_for_an_earlier_instant():
    """The monotonic guard runs on the first timestamped write: an import that writes nothing
    does not check it (plan 1.2)."""
    import_original()
    before = snapshot()

    assert import_original(at=IMPORT_AT - timedelta(days=1)) == ImportSummary(0, 0, 0, 0, 0)
    assert snapshot() == before


def test_33_new_units_imported_before_the_latest_recorded_instant_write_nothing():
    import_dataset(SYNTHETIC, now=lambda: LATER)
    before = snapshot()
    new_unit = UnitRecord(
        "B-3", BloodGroup.B_NEG, Component.RED_CELLS, date(2026, 12, 12), UnitStatus.AVAILABLE
    )
    new_donor = DonorRecord("D-9", BloodGroup.O_POS, date(2026, 5, 2), False)
    extended = Dataset(
        donors=(*SYNTHETIC.donors, new_donor),
        facilities=SYNTHETIC.facilities,
        units=(*SYNTHETIC.units, new_unit),
    )

    with pytest.raises(ClockRegressionError):
        import_dataset(extended, now=lambda: IMPORT_AT)
    assert snapshot() == before
