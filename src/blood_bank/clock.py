"""The only source of the current time: services receive it as a provider, the domain as values."""

from datetime import date, datetime

from django.conf import settings
from django.utils import timezone


def now() -> datetime:
    """The current instant, timezone-aware: settings.FIXED_NOW in the demo, else the real one, in
    UTC."""
    return settings.FIXED_NOW or timezone.now()


def local_date(at: datetime) -> date:
    """The business date of an instant (timezone-aware) in settings.TIME_ZONE, America/Santiago."""
    # The default time zone, not the active one: business dates never depend on a request.
    return timezone.localdate(at, timezone.get_default_timezone())
