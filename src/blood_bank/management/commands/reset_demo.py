"""reset_demo: erase every inventory row so that bootstrap --demo starts again from the files."""

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from blood_bank.management.commands.bootstrap import initialization_lock


class Command(BaseCommand):
    help = (
        "Erase every row of the blood bank tables (units, requests, reservations, events, donors, "
        "facilities). Destructive: requires --yes. Run bootstrap --demo afterwards."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--yes", action="store_true", help="Confirm the erasure.")

    def handle(self, *args, yes: bool, **options) -> None:
        if not yes:
            raise CommandError("This erases the whole inventory: run it again with --yes.")
        _ensure_local_demo_database()
        models = apps.get_app_config("blood_bank").get_models()
        tables = ", ".join(connection.ops.quote_name(model._meta.db_table) for model in models)
        # One statement, so no table is left half reset; under the initialization lock, so it never
        # runs while bootstrap imports or replays. It bypasses the insert-only protection, as a
        # reset must (plan section 3).
        with initialization_lock(), connection.cursor() as cursor:
            cursor.execute(f"TRUNCATE {tables} RESTART IDENTITY")
        self.stdout.write(f"Erased {tables}. Run bootstrap --demo to load the demo again.")


def _ensure_local_demo_database() -> None:
    """Deny by default (D14): erase only the Compose demo's own PostgreSQL, before any SQL.

    The effective connection must reach the Compose database service (settings.LOCAL_DATABASE_HOST,
    which only resolves inside the project's network) and come from the POSTGRES_* variables, never
    from DATABASE_URL: that names a deliberate external database, whatever its host. --yes
    confirms the erasure; it does not prove the target.
    """
    host = connection.settings_dict["HOST"]
    if settings.DATABASE_FROM_URL or host != settings.LOCAL_DATABASE_HOST:
        raise CommandError(
            "reset_demo erases only the local Compose demo database (the db service, configured "
            "by the POSTGRES_* variables); this connection is not it. Nothing was erased."
        )
