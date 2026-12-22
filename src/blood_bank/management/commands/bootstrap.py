"""bootstrap: apply the migrations and import the dataset, safe to run again (plan section 4)."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from blood_bank import clock
from blood_bank.integrations.dataset import DatasetError, read_dataset
from blood_bank.services.dataset_import import ImportConflictError, import_dataset

# The session advisory lock that serializes initializations. An arbitrary key, distinct from
# the transactional lock that inventory writes take.
INITIALIZATION_LOCK_KEY: Final = 1_001


class Command(BaseCommand):
    help = "Apply the migrations and import the dataset in DATASET_DIR. Safe to run again."

    def handle(self, *args, **options) -> None:
        directory = Path(settings.DATASET_DIR)
        try:
            # Read and validated first: no file I/O while holding the lock or a transaction.
            dataset = read_dataset(directory)
            with _initialization_lock():
                call_command(
                    "migrate",
                    interactive=False,
                    verbosity=options["verbosity"],
                    stdout=self.stdout,
                )
                summary = import_dataset(dataset, now=clock.now)
        except (DatasetError, ImportConflictError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"Dataset imported from {directory}: donors {summary.donors}, facilities "
            f"{summary.facilities}, units {summary.units}, legacy reservations "
            f"{summary.reservations}, events {summary.events}."
        )


@contextmanager
def _initialization_lock() -> Iterator[None]:
    """Hold the initialization lock on the connection that migrates and imports.

    A session lock, so it spans the migrations and the import transaction; PostgreSQL also
    releases it if the process dies.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [INITIALIZATION_LOCK_KEY])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [INITIALIZATION_LOCK_KEY])
