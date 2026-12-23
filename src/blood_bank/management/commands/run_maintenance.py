"""run_maintenance: persist the expiries that are due (R5, R2), once or in a loop."""

import math
import time
from typing import Final

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from blood_bank import clock
from blood_bank.domain.lifecycle import UnitStatus
from blood_bank.services.inventory import InventoryBusyError, run_expirations

DEFAULT_INTERVAL_SECONDS: Final = 60


class Command(BaseCommand):
    help = "Persist the unit expiries and the ended reservations that are due."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--loop", action="store_true", help="Run again every --interval seconds until stopped."
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=DEFAULT_INTERVAL_SECONDS,
            help=f"Seconds between runs with --loop (default {DEFAULT_INTERVAL_SECONDS}).",
        )

    def handle(self, *args, loop: bool, interval: float, **options) -> None:
        # Checked before any run: NaN passes "<= 0", and neither NaN nor infinity can be waited.
        if not math.isfinite(interval) or interval <= 0:
            raise CommandError("--interval must be a positive, finite number of seconds.")
        while True:
            try:
                self._run_once()
            except InventoryBusyError as error:
                if not loop:
                    raise CommandError(str(error)) from error
                self.stderr.write(f"{error} Next run in {interval:g} s.")
            if not loop:
                return
            # Each run has committed or rolled back: the wait holds no transaction and no lock. Each
            # run is independent, so no idle connection is kept for the server to close (D8).
            connection.close()
            time.sleep(interval)

    def _run_once(self) -> None:
        events = run_expirations(clock.now)
        discarded = sum(event.to_status == UnitStatus.DISCARDED for event in events)
        released = sum(event.to_status == UnitStatus.AVAILABLE for event in events)
        self.stdout.write(
            f"Maintenance: {discarded} units discarded, {released} reservations released."
        )
