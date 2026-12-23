"""reset_demo: erases the inventory only when confirmed, so bootstrap --demo starts again."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

from blood_bank.models import (
    BloodRequest,
    BloodUnit,
    BloodUnitEvent,
    Donor,
    HealthcareFacility,
    Reservation,
)
from blood_bank.tests.builders import create_reserved_unit

MODELS = (Donor, HealthcareFacility, BloodUnit, BloodRequest, Reservation, BloodUnitEvent)


def counts() -> list[int]:
    return [model.objects.count() for model in MODELS]


@pytest.mark.django_db
def test_without_confirmation_nothing_is_erased():
    create_reserved_unit()
    before = counts()
    with pytest.raises(CommandError, match="--yes"):
        call_command("reset_demo", stdout=StringIO())
    assert counts() == before


def assert_refused_without_any_sql():
    """D14: the target is checked before anything runs on it, --yes included."""
    before = counts()
    with CaptureQueriesContext(connection) as queries, pytest.raises(CommandError, match="local"):
        call_command("reset_demo", yes=True, stdout=StringIO())
    assert len(queries) == 0
    assert counts() == before


@pytest.mark.django_db
def test_d14_a_database_configured_by_database_url_is_never_reset(settings):
    """Even when that URL names the same host: deny by default."""
    create_reserved_unit()
    settings.DATABASE_FROM_URL = True
    assert_refused_without_any_sql()


@pytest.mark.django_db
@pytest.mark.parametrize("host", ["db.example.com", "localhost", "10.0.0.5", ""])
def test_d14_a_connection_to_another_host_is_never_reset(monkeypatch, host):
    """The effective connection Django uses, not the environment: its host must be the Compose
    demo's database service."""
    create_reserved_unit()
    monkeypatch.setitem(connection.settings_dict, "HOST", host)
    assert_refused_without_any_sql()


# Committed rows: TRUNCATE refuses a table with deferred constraint checks pending in the
# transaction, which pytest's transaction around each test would leave.
@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_confirmed_it_erases_every_table_and_restarts_the_identifiers():
    create_reserved_unit()
    call_command("reset_demo", yes=True, stdout=StringIO())
    assert counts() == [0] * len(MODELS)
    # The next reservation and event get the first identifiers again, as on a new database.
    reservation = create_reserved_unit()
    assert reservation.id == 1
    assert min(BloodUnitEvent.objects.values_list("id", flat=True)) == 1
