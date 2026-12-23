"""bootstrap: apply the migrations and import the dataset; with --demo, also replay the dataset's
requests at their own times. Safe to run again (plan section 4)."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Final

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from blood_bank import clock
from blood_bank.errors import BusinessRuleViolation
from blood_bank.integrations.dataset import (
    REQUESTS_FILE,
    DatasetError,
    RequestRecord,
    read_dataset,
    read_requests,
)
from blood_bank.services.allocation import BloodRequestInput, allocate
from blood_bank.services.dataset_import import ImportConflictError, import_dataset

# The session advisory lock that serializes initializations. An arbitrary key, distinct from
# the transactional lock that inventory writes take.
INITIALIZATION_LOCK_KEY: Final = 1_001
# The demo timeline (plan section 4): the import before the first request of the dataset, which
# the replay processes from 08:12 to 15:00 on 16-12-2026, and the API from FIXED_NOW, 16:00.
DEMO_IMPORT_AT: Final = datetime.fromisoformat("2026-12-16T08:00:00-03:00")


class Command(BaseCommand):
    help = (
        "Apply the migrations and import the dataset in DATASET_DIR; with --demo, also replay its "
        "requests. Safe to run again."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--demo",
            action="store_true",
            help="Import at --import-at, then replay the dataset's requests at their own times.",
        )
        parser.add_argument(
            "--import-at",
            type=datetime.fromisoformat,
            default=DEMO_IMPORT_AT,
            help=f"With --demo, the instant of the import (default {DEMO_IMPORT_AT.isoformat()}).",
        )

    def handle(self, *args, **options) -> None:
        directory = Path(settings.DATASET_DIR)
        demo = options["demo"]
        try:
            # Read and validated first: no file I/O while holding the lock or a transaction.
            dataset = read_dataset(directory)
            requests = read_requests(directory / REQUESTS_FILE) if demo else ()
            with initialization_lock():
                call_command(
                    "migrate",
                    interactive=False,
                    verbosity=options["verbosity"],
                    stdout=self.stdout,
                )
                import_at = options["import_at"]
                summary = import_dataset(dataset, now=(lambda: import_at) if demo else clock.now)
                self.stdout.write(
                    f"Dataset imported from {directory}: donors {summary.donors}, facilities "
                    f"{summary.facilities}, units {summary.units}, legacy reservations "
                    f"{summary.reservations}, events {summary.events}."
                )
                if demo:
                    self.stdout.write(_replay(requests))
        except (DatasetError, ImportConflictError, BusinessRuleViolation, ValueError) as error:
            raise CommandError(str(error)) from error


def _replay(records: tuple[RequestRecord, ...]) -> str:
    """Process the dataset's requests in chronological order, each at its own time, through the
    same service as the API: a request_id already stored (a retry in the file, or a run after
    another) answers its stored outcome and writes nothing (R6). Each request commits on its own,
    so an interrupted run resumes where it stopped."""
    outcomes: Counter[str] = Counter()
    replayed = 0
    # sorted() is stable: two lines with the same time keep the file's order.
    for record in sorted(records, key=lambda record: record.requested_at):
        request = BloodRequestInput(
            request_id=record.request_id,
            facility_id=record.facility_id,
            patient_id=record.patient_id,
            patient_id_type=record.patient_id_type,
            recipient_blood_group=record.recipient_blood_group,
            component=record.component,
            requested_quantity=record.quantity,
            requested_at=record.requested_at,
        )
        result = allocate(request, now=lambda record=record: record.requested_at)
        if result.replayed:
            replayed += 1
        else:
            outcomes[result.request.outcome] += 1
    detail = ", ".join(f"{count} {outcome}" for outcome, count in sorted(outcomes.items()))
    return (
        f"Requests in {REQUESTS_FILE}: {len(records)} lines, {outcomes.total()} evaluated"
        f"{f' ({detail})' if detail else ''}, {replayed} already registered."
    )


@contextmanager
def initialization_lock() -> Iterator[None]:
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
