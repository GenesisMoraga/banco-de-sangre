"""The only source of the current time: services receive it as a provider, the domain as values."""

from datetime import date, datetime

from django.utils import timezone


def now() -> datetime:
    """The current instant, timezone-aware, in UTC."""
    return timezone.now()


def local_date(at: datetime) -> date:
    """The business date of an instant (timezone-aware) in settings.TIME_ZONE, America/Santiago."""
    # The default time zone, not the active one: business dates never depend on a request.
    return timezone.localdate(at, timezone.get_default_timezone())
