"""bootstrap without --demo: migrations, then the dataset import, under the initialization lock."""

import shutil
import threading
import time
from datetime import UTC, datetime
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.core.management.commands.migrate import Command as MigrateCommand
from django.db import connection

from blood_bank import clock
from blood_bank.management.commands.bootstrap import INITIALIZATION_LOCK_KEY
from blood_bank.models import BloodUnit, BloodUnitEvent, Donor, HealthcareFacility, Reservation
from blood_bank.tests.integrity import assert_invariants
from config.paths import ORIGINAL_DATASET_DIR

TIMEOUT_SECONDS = 30
MODELS = (Donor, HealthcareFacility, BloodUnit, Reservation, BloodUnitEvent)


def bootstrap() -> str:
    out = StringIO()
    call_command("bootstrap", stdout=out)
    return out.getvalue()


def row_counts() -> dict[str, int]:
    return {model.__name__: model.objects.count() for model in MODELS}


def initialization_locks(condition: str) -> int:
    """Locks on the initialization key in this database (pg_locks spans the whole cluster)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 0"
            " AND objid = %s"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            f" AND {condition}",
            [INITIALIZATION_LOCK_KEY],
        )
        return cursor.fetchone()[0]


def held_by_this_session() -> int:
    return initialization_locks("granted AND pid = pg_backend_pid()")


def sessions_waiting() -> int:
    """Other sessions waiting for the lock: not filtered by pid, they are other backends."""
    return initialization_locks("NOT granted")


@pytest.fixture
def dataset_copy(settings, tmp_path):
    """A copy of the original files that a test may change; DATASET_DIR points to it."""
    directory = shutil.copytree(ORIGINAL_DATASET_DIR, tmp_path / "dataset")
    settings.DATASET_DIR = directory
    return directory


@pytest.mark.django_db
def test_bootstrap_migrates_and_imports_the_dataset_dir_at_the_current_instant(dataset_copy):
    before = datetime.now(UTC)
    output = bootstrap()
    after = datetime.now(UTC)

    assert "Operations to perform" in output
    assert "units 200" in output and "legacy reservations 14" in output
    assert row_counts() == {
        "Donor": 80,
        "HealthcareFacility": 1,
        "BloodUnit": 200,
        "Reservation": 14,
        "BloodUnitEvent": 200,
    }
    instants = set(BloodUnitEvent.objects.values_list("occurred_at", flat=True))
    assert len(instants) == 1 and before <= instants.pop() <= after
    assert_invariants()


@pytest.mark.django_db
def test_the_migrations_and_then_the_import_run_under_the_initialization_lock(
    dataset_copy, monkeypatch
):
    seen = []
    migrate = MigrateCommand.handle
    current_time = clock.now

    def migrate_and_record(self, *args, **options):
        seen.append(("migrate", held_by_this_session()))
        return migrate(self, *args, **options)

    def now_and_record():
        seen.append(("import", held_by_this_session()))
        return current_time()

    monkeypatch.setattr(MigrateCommand, "handle", migrate_and_record)
    monkeypatch.setattr(clock, "now", now_and_record)
    bootstrap()
    assert seen == [("migrate", 1), ("import", 1)]


@pytest.mark.django_db
def test_a_second_bootstrap_changes_nothing(dataset_copy):
    bootstrap()
    before = {model.__name__: list(model.objects.order_by("pk").values()) for model in MODELS}

    assert "units 0" in bootstrap()
    after = {model.__name__: list(model.objects.order_by("pk").values()) for model in MODELS}
    assert after == before


@pytest.mark.django_db
def test_an_invalid_record_stops_bootstrap_before_anything_is_written(dataset_copy):
    with (dataset_copy / "unidades.csv").open("a", encoding="utf-8", newline="") as file:
        file.write("U-9999,O+,globulos_rojos,2026-12-01,perdida\r\n")

    with pytest.raises(CommandError, match=r"unidades\.csv, line 202, field estado.*'perdida'"):
        bootstrap()
    assert set(row_counts().values()) == {0}


@pytest.mark.django_db
def test_bootstrap_releases_its_lock_when_the_import_fails(dataset_copy):
    bootstrap()
    BloodUnit.objects.filter(unit_id="U-1001").update(blood_group="O-")

    with pytest.raises(CommandError, match="U-1001"):
        bootstrap()
    assert held_by_this_session() == 0


@pytest.mark.django_db(transaction=True)
def test_a_bootstrap_waits_for_the_one_in_progress(dataset_copy):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [INITIALIZATION_LOCK_KEY])
    output, errors = StringIO(), []

    def second_bootstrap() -> None:
        try:
            call_command("bootstrap", stdout=output)
        except Exception as error:  # reported to the test thread
            errors.append(error)
        finally:
            connection.close()

    worker = threading.Thread(target=second_bootstrap)
    worker.start()
    try:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        while sessions_waiting() == 0:
            assert time.monotonic() < deadline, "bootstrap never waited for the lock"
            time.sleep(0.01)
        assert output.getvalue() == ""
        assert set(row_counts().values()) == {0}
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [INITIALIZATION_LOCK_KEY])
        worker.join(TIMEOUT_SECONDS)

    assert not worker.is_alive()
    assert errors == []
    assert row_counts()["BloodUnit"] == 200
