"""Persistence: tables, relations and the PostgreSQL constraints that back the invariants.

Business rules live in blood_bank.domain. A constraint here only checks what one row can express;
invariants across tables are checked by tests (plan section 3), never by triggers.
"""

from enum import StrEnum
from typing import Final

from django.db import models
from django.db.models import F, OuterRef, Q, Subquery

from blood_bank.domain.allocation import AllocationOutcome, RejectionReason
from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import ReservationStatus, TransitionReason, UnitStatus

ID_LENGTH: Final = 32
# DEIS and N231 codes are identifiers, not quantities: text keeps any leading zeros.
CODE_LENGTH: Final = 10
NAME_LENGTH: Final = 255
# The largest value of a PostgreSQL integer column, such as a requested quantity.
MAX_INTEGER: Final = 2_147_483_647


def is_url_segment(value: str) -> bool:
    """Whether an identifier can be addressed as one segment of a URL path (D9, D16): a route's
    str converter never matches a /, even encoded as %2F, and clients resolve . and .. as dot
    segments (RFC 3986), even encoded. Any other character reaches the route percent-encoded."""
    return "/" not in value and value not in {".", ".."}


# The canonical order of the unit event log (plan 1.4): history, latest event, invariant checks
# and API. Writes are serialized by the inventory lock, so id order is also write order.
EVENT_ORDER: Final = ("occurred_at", "id")
# The reasons of the event that creates a unit: the only events without a previous status.
_CREATION_REASONS: Final = (
    TransitionReason.DONATION_REGISTERED.value,
    TransitionReason.IMPORTED.value,
)


def enum_field(enum: type[StrEnum], **options) -> models.CharField:
    """A text column for the values of a domain enum; enum_check enforces them in PostgreSQL."""
    return models.CharField(
        max_length=max(len(member) for member in enum),
        choices=[(member.value, member.value) for member in enum],
        **options,
    )


def enum_check(field: str, enum: type[StrEnum]) -> models.CheckConstraint:
    """CHECK that field holds a value of enum. NULL passes, so a nullable field stays optional."""
    return models.CheckConstraint(
        condition=Q(**{f"{field}__in": [member.value for member in enum]}),
        name=f"%(class)s_{field}_valid",
    )


class InsertOnlyError(Exception):
    """The application tried to change or delete an insert-only row."""


class InsertOnlyQuerySet(models.QuerySet):
    """Blocks the QuerySet writes that change or delete stored rows.

    Not covered: raw SQL, migrations, TRUNCATE and Django's private APIs (_update, _raw_delete,
    save_base, which loaddata uses).
    """

    def update(self, **kwargs):
        raise InsertOnlyError(f"{self.model.__name__} rows cannot be updated.")

    def delete(self):
        raise InsertOnlyError(f"{self.model.__name__} rows cannot be deleted.")

    def bulk_update(self, objs, fields, batch_size=None):
        # Django would reach update() inside atomic(savepoint=False), which leaves the caller's
        # transaction unusable: refuse before that.
        raise InsertOnlyError(f"{self.model.__name__} rows cannot be updated.")

    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ):
        if update_conflicts:
            raise InsertOnlyError(f"{self.model.__name__} rows cannot be updated.")
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class InsertOnlyModel(models.Model):
    """Rows are inserted once; the application never updates or deletes them."""

    objects = InsertOnlyQuerySet.as_manager()

    class Meta:
        abstract = True
        # Reverse relations write through the base manager (other.events.add(event) updates the
        # foreign key in bulk): it must be the protected one. It filters no rows.
        base_manager_name = "objects"

    def save(self, **kwargs):
        # _state.adding, not the primary key, tells a new instance from a stored row. A new
        # instance may carry a stored key: forcing the INSERT makes PostgreSQL reject it instead
        # of letting Django overwrite that row with an UPDATE.
        if not self._state.adding:
            raise InsertOnlyError(f"{type(self).__name__} rows cannot be updated.")
        super().save(**(kwargs | {"force_insert": True}))

    def delete(self, *args, **kwargs):
        raise InsertOnlyError(f"{type(self).__name__} rows cannot be deleted.")


class Donor(models.Model):
    donor_id = models.CharField(primary_key=True, max_length=ID_LENGTH)
    blood_group = enum_field(BloodGroup)
    last_donation_on = models.DateField()
    deferred = models.BooleanField()

    class Meta:
        constraints = [enum_check("blood_group", BloodGroup)]

    def __str__(self) -> str:
        return self.donor_id


class HealthcareFacility(models.Model):
    deis_code = models.CharField(primary_key=True, max_length=CODE_LENGTH)
    name = models.CharField(max_length=NAME_LENGTH)
    region_code = models.CharField(max_length=CODE_LENGTH)
    commune_code = models.CharField(max_length=CODE_LENGTH)
    health_service_code = models.CharField(max_length=CODE_LENGTH)

    class Meta:
        verbose_name_plural = "healthcare facilities"

    def __str__(self) -> str:
        return f"{self.deis_code} {self.name}"


class BloodUnitQuerySet(models.QuerySet):
    def with_hold_end(self) -> "BloodUnitQuerySet":
        """Each unit with hold_ends_at: the expires_at of its active reservation, or None.

        In the same statement as the unit, so the pair is always read from one snapshot.
        """
        active = Reservation.objects.filter(
            unit=OuterRef("pk"), status=ReservationStatus.ACTIVE.value
        )
        return self.annotate(hold_ends_at=Subquery(active.values("expires_at")[:1]))


class BloodUnit(models.Model):
    unit_id = models.CharField(primary_key=True, max_length=ID_LENGTH)
    blood_group = enum_field(BloodGroup)
    component = enum_field(Component)
    collected_on = models.DateField()
    expires_on = models.DateField()
    status = enum_field(UnitStatus)
    # PROTECT everywhere: deleting a referenced row would erase history.
    donor = models.ForeignKey(Donor, on_delete=models.PROTECT, null=True, related_name="units")
    created_at = models.DateTimeField()

    objects = BloodUnitQuerySet.as_manager()

    class Meta:
        constraints = [
            enum_check("blood_group", BloodGroup),
            enum_check("component", Component),
            enum_check("status", UnitStatus),
            # Only the order of the dates: the shelf life is a domain parameter (R1) that may
            # change, and each unit keeps the expiry it was registered with.
            models.CheckConstraint(
                condition=Q(expires_on__gt=F("collected_on")),
                name="%(class)s_expires_after_collection",
            ),
        ]

    def __str__(self) -> str:
        return self.unit_id


class BloodRequest(InsertOnlyModel):
    """The original outcome of a request (R6): retries return it unchanged."""

    request_id = models.CharField(primary_key=True, max_length=ID_LENGTH)
    # SHA-256 (hex) of the normalized clinical payload, requested_at excluded.
    fingerprint = models.CharField(max_length=64)
    facility = models.ForeignKey(
        HealthcareFacility, on_delete=models.PROTECT, related_name="requests"
    )
    patient_id = models.CharField(max_length=ID_LENGTH)
    patient_id_type = models.CharField(max_length=CODE_LENGTH)
    recipient_blood_group = enum_field(BloodGroup)
    component = enum_field(Component)
    requested_quantity = models.IntegerField()
    allow_partial = models.BooleanField()
    requested_at = models.DateTimeField()
    # The effective instant of the evaluation, taken after the inventory lock.
    processed_at = models.DateTimeField(db_index=True)
    outcome = enum_field(AllocationOutcome)
    rejection_reason = enum_field(RejectionReason, null=True)
    available_compatible_units = models.IntegerField()
    reserved_quantity = models.IntegerField()

    class Meta(InsertOnlyModel.Meta):
        constraints = [
            enum_check("recipient_blood_group", BloodGroup),
            enum_check("component", Component),
            enum_check("outcome", AllocationOutcome),
            enum_check("rejection_reason", RejectionReason),
            models.CheckConstraint(
                condition=Q(requested_quantity__gte=1), name="%(class)s_requested_at_least_one"
            ),
            models.CheckConstraint(
                condition=Q(
                    reserved_quantity__gte=0, reserved_quantity__lte=F("requested_quantity")
                ),
                name="%(class)s_reserved_within_requested",
            ),
            models.CheckConstraint(
                condition=Q(reserved_quantity__lte=F("available_compatible_units")),
                name="%(class)s_reserved_within_available",
            ),
            # Each outcome and rejection reason, as an implication: "not this value, or its rules".
            models.CheckConstraint(
                condition=~Q(outcome=AllocationOutcome.FULFILLED.value)
                | Q(reserved_quantity=F("requested_quantity"), rejection_reason__isnull=True),
                name="%(class)s_fulfilled_coherent",
            ),
            models.CheckConstraint(
                condition=~Q(outcome=AllocationOutcome.PARTIALLY_FULFILLED.value)
                | Q(
                    allow_partial=True,
                    reserved_quantity__gt=0,
                    reserved_quantity__lt=F("requested_quantity"),
                    reserved_quantity=F("available_compatible_units"),
                    rejection_reason__isnull=True,
                ),
                name="%(class)s_partially_fulfilled_coherent",
            ),
            models.CheckConstraint(
                condition=~Q(outcome=AllocationOutcome.REJECTED.value)
                | Q(reserved_quantity=0, rejection_reason__isnull=False),
                name="%(class)s_rejected_coherent",
            ),
            models.CheckConstraint(
                condition=~Q(rejection_reason=RejectionReason.NO_COMPATIBLE_UNITS.value)
                | Q(available_compatible_units=0),
                name="%(class)s_no_compatible_units_coherent",
            ),
            models.CheckConstraint(
                condition=~Q(rejection_reason=RejectionReason.INSUFFICIENT_COMPATIBLE_UNITS.value)
                | Q(
                    available_compatible_units__gt=0,
                    available_compatible_units__lt=F("requested_quantity"),
                    allow_partial=False,
                ),
                name="%(class)s_insufficient_compatible_units_coherent",
            ),
        ]

    def __str__(self) -> str:
        return self.request_id


class ReservationOrigin(StrEnum):
    REQUEST = "request"
    # Reserved in the original inventory file: there is no request to link.
    LEGACY_IMPORT = "legacy_import"


class Reservation(models.Model):
    """The only source of a reservation's timing: created_at, expires_at and finished_at."""

    unit = models.ForeignKey(BloodUnit, on_delete=models.PROTECT, related_name="reservations")
    request = models.ForeignKey(
        BloodRequest, on_delete=models.PROTECT, null=True, related_name="reservations"
    )
    origin = enum_field(ReservationOrigin)
    status = enum_field(ReservationStatus)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            enum_check("origin", ReservationOrigin),
            enum_check("status", ReservationStatus),
            # Partial: closed reservations of the same unit stay as its history.
            models.UniqueConstraint(
                fields=["unit"],
                condition=Q(status=ReservationStatus.ACTIVE.value),
                name="%(class)s_one_active_per_unit",
            ),
            models.CheckConstraint(
                condition=Q(origin=ReservationOrigin.REQUEST.value, request__isnull=False)
                | Q(origin=ReservationOrigin.LEGACY_IMPORT.value, request__isnull=True),
                name="%(class)s_origin_matches_request",
            ),
            # Not the 24-hour hold itself: that is a domain parameter (R2).
            models.CheckConstraint(
                condition=Q(expires_at__gt=F("created_at")),
                name="%(class)s_expires_after_creation",
            ),
            models.CheckConstraint(
                condition=Q(status=ReservationStatus.ACTIVE.value, finished_at__isnull=True)
                | (~Q(status=ReservationStatus.ACTIVE.value) & Q(finished_at__isnull=False)),
                name="%(class)s_finished_iff_closed",
            ),
            models.CheckConstraint(
                condition=Q(finished_at__isnull=True) | Q(finished_at__gte=F("created_at")),
                name="%(class)s_finishes_after_creation",
            ),
            # The order of the instants only, whatever the hold lasts (R2): a hold ends at
            # expires_at, so a reservation expires from then on and is transfused only before.
            # unit_discarded has no such rule: a unit expires or is withdrawn at any time.
            models.CheckConstraint(
                condition=~Q(status=ReservationStatus.EXPIRED.value)
                | Q(finished_at__gte=F("expires_at")),
                name="%(class)s_expired_once_its_hold_ends",
            ),
            models.CheckConstraint(
                condition=~Q(status=ReservationStatus.TRANSFUSED.value)
                | Q(finished_at__lt=F("expires_at")),
                name="%(class)s_transfused_while_its_hold_lasts",
            ),
        ]

    def __str__(self) -> str:
        return f"Reservation {self.pk} of {self.unit_id}"


class BloodUnitEventQuerySet(InsertOnlyQuerySet):
    def chronological(self) -> "BloodUnitEventQuerySet":
        """Events in EVENT_ORDER, whatever ordering the queryset had."""
        return self.order_by(*EVENT_ORDER)


class BloodUnitEvent(InsertOnlyModel):
    """One status change of a unit: the append-only event log."""

    # Explicit: the id breaks ties between events of the same instant (plan 1.4).
    id = models.BigAutoField(primary_key=True)
    unit = models.ForeignKey(BloodUnit, on_delete=models.PROTECT, related_name="events")
    # NULL only in the event that creates the unit (see from_status_matches_reason).
    from_status = enum_field(UnitStatus, null=True)
    to_status = enum_field(UnitStatus)
    reason = enum_field(TransitionReason)
    reservation = models.ForeignKey(
        Reservation, on_delete=models.PROTECT, null=True, related_name="events"
    )
    request = models.ForeignKey(
        BloodRequest, on_delete=models.PROTECT, null=True, related_name="events"
    )
    occurred_at = models.DateTimeField(db_index=True)
    note = models.TextField(blank=True, default="")

    objects = BloodUnitEventQuerySet.as_manager()

    class Meta(InsertOnlyModel.Meta):
        ordering = EVENT_ORDER
        constraints = [
            enum_check("from_status", UnitStatus),
            enum_check("to_status", UnitStatus),
            enum_check("reason", TransitionReason),
            models.CheckConstraint(
                condition=Q(reason__in=_CREATION_REASONS, from_status__isnull=True)
                | (~Q(reason__in=_CREATION_REASONS) & Q(from_status__isnull=False)),
                name="%(class)s_from_status_matches_reason",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.unit_id}: {self.from_status} -> {self.to_status} ({self.reason})"
