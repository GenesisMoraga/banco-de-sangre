"""#10: PostgreSQL constraints of blood units, donors and healthcare facilities."""

from datetime import date

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from psycopg.errors import ForeignKeyViolation

from blood_bank.models import HealthcareFacility
from blood_bank.tests.builders import create_donor, create_facility, create_unit
from blood_bank.tests.integrity import assert_violates

pytestmark = pytest.mark.django_db

BLOOD_GROUPS = ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"]


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("blood_group", BLOOD_GROUPS),
        ("component", ["red_cells", "platelets", "plasma"]),
        ("status", ["available", "reserved", "transfused", "discarded"]),
    ],
)
def test_a_unit_accepts_every_valid_enum_value(field, values):
    for value in values:
        create_unit(**{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("blood_group", "O"),
        ("blood_group", "o-"),
        ("blood_group", "AB"),
        ("blood_group", ""),
        ("component", "whole"),
        ("component", "plaquetas"),
        ("component", ""),
        ("status", "lost"),
        ("status", "Available"),
        ("status", ""),
    ],
)
def test_a_unit_rejects_a_value_outside_its_enum(field, value):
    assert_violates(lambda: create_unit(**{field: value}), f"bloodunit_{field}_valid")


@pytest.mark.parametrize(
    "expires_on", [date(2026, 12, 1), date(2026, 11, 30)], ids=["same day", "day before"]
)
def test_a_unit_expires_after_its_collection_date(expires_on):
    assert_violates(
        lambda: create_unit(collected_on=date(2026, 12, 1), expires_on=expires_on),
        "bloodunit_expires_after_collection",
    )


def test_r1_the_shelf_life_itself_is_not_a_database_constraint():
    """Only the order of the dates is enforced: the shelf life is a domain parameter (R1)."""
    create_unit(component="red_cells", collected_on=date(2026, 12, 1), expires_on=date(2026, 12, 2))


def test_a_unit_may_have_no_donor():
    assert create_unit(donor=None).donor is None


def test_a_unit_references_an_existing_donor():
    donor = create_donor()
    assert create_unit(donor=donor).donor == donor


def test_a_unit_cannot_reference_a_missing_donor():
    # Django creates foreign keys DEFERRABLE INITIALLY DEFERRED: they are checked at commit.
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        create_unit(donor_id="D-MISSING")
        connection.check_constraints()
    assert isinstance(caught.value.__cause__, ForeignKeyViolation)


def test_a_donor_with_units_cannot_be_deleted():
    donor = create_donor()
    create_unit(donor=donor)
    with pytest.raises(ProtectedError):
        donor.delete()


@pytest.mark.parametrize("value", ["O", "", "0-"])
def test_a_donor_rejects_a_blood_group_outside_its_enum(value):
    assert_violates(lambda: create_donor(blood_group=value), "donor_blood_group_valid")


def test_a_donor_accepts_every_blood_group():
    for blood_group in BLOOD_GROUPS:
        create_donor(blood_group=blood_group)


def test_facility_codes_keep_their_leading_zeros():
    create_facility(
        deis_code="000123", region_code="01", commune_code="01101", health_service_code="01"
    )
    stored = HealthcareFacility.objects.get(deis_code="000123")
    assert (stored.region_code, stored.commune_code, stored.health_service_code) == (
        "01",
        "01101",
        "01",
    )
