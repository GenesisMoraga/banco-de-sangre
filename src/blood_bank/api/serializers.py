"""Request validation and response shapes. Input serializers build the services' inputs; output
serializers describe exactly what the views return, so the OpenAPI document matches it."""

import re
from dataclasses import dataclass
from typing import Final

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from blood_bank.domain.allocation import AllocationOutcome, RejectionReason
from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import ReservationStatus, UnitStatus
from blood_bank.errors import ErrorCode
from blood_bank.models import (
    CODE_LENGTH,
    ID_LENGTH,
    MAX_INTEGER,
    BloodUnit,
    BloodUnitEvent,
    Reservation,
    is_url_segment,
)
from blood_bank.services.allocation import BloodRequestInput
from blood_bank.services.donations import DonationInput


def _choices(enum, **kwargs) -> serializers.ChoiceField:
    return serializers.ChoiceField(choices=list(enum), **kwargs)


# --- inputs ------------------------------------------------------------------------------------


def _path_segment(value: str) -> None:
    """An identifier its URL can address (D9)."""
    if not is_url_segment(value):
        raise serializers.ValidationError("Must not contain / nor be . or ..: it is part of a URL.")


# [+-]HH, [+-]HHMM or [+-]HH:MM, from -23:59 to +23:59 (ISO 8601).
_UTC_OFFSET: Final = re.compile(r"[+-]([01]\d|2[0-3])(:?[0-5]\d)?")


class IsoDateTimeField(serializers.DateTimeField):
    """Python's ISO parser accepts any two digits as the minutes of a UTC offset and normalizes
    them (+02:99 becomes +03:39): the offset is checked as written before DRF parses it (D12)."""

    default_error_messages = {"invalid_offset": "Invalid UTC offset {offset}: use ±HH:MM."}

    def to_internal_value(self, value):
        if isinstance(value, str):
            # The offset starts at the last sign after the date (YYYY-MM-DD).
            offset = re.search(r"[+-][^+-]*$", value[10:])
            if offset and not _UTC_OFFSET.fullmatch(offset.group()):
                self.fail("invalid_offset", offset=offset.group())
        return super().to_internal_value(value)


class DonationSerializer(serializers.Serializer):
    unit_id = serializers.CharField(
        max_length=ID_LENGTH, validators=[_path_segment], help_text="Etiqueta de la bolsa."
    )
    blood_group = _choices(BloodGroup)
    component = _choices(Component)
    collected_on = serializers.DateField(help_text="Fecha de extracción (AAAA-MM-DD).")
    donor_id = serializers.CharField(max_length=ID_LENGTH, required=False, allow_null=True)

    def to_input(self) -> DonationInput:
        return DonationInput(**self.validated_data)


class BloodRequestSerializer(serializers.Serializer):
    request_id = serializers.CharField(
        max_length=ID_LENGTH,
        validators=[_path_segment],
        help_text="Clave de idempotencia: un reintento usa el mismo valor.",
    )
    facility_id = serializers.CharField(max_length=CODE_LENGTH, help_text="Código DEIS.")
    patient_id = serializers.CharField(max_length=ID_LENGTH)
    patient_id_type = serializers.CharField(max_length=CODE_LENGTH)
    recipient_blood_group = _choices(BloodGroup)
    component = _choices(Component)
    requested_quantity = serializers.IntegerField(min_value=1, max_value=MAX_INTEGER)
    allow_partial = serializers.BooleanField(
        default=False, help_text="Por ahora solo false: la reserva parcial aún no está disponible."
    )
    requested_at = IsoDateTimeField(
        required=False,
        help_text=(
            "Cuándo lo pidió el cliente, en ISO 8601 (desplazamiento Z o ±HH:MM); sin zona "
            "horaria se interpreta en America/Santiago. Nunca se usa para evaluar."
        ),
    )

    def validate_allow_partial(self, value: bool) -> bool:
        if value:
            raise serializers.ValidationError("Partial allocation is not supported yet.")
        return value

    def to_input(self) -> BloodRequestInput:
        return BloodRequestInput(**self.validated_data)


class DiscardSerializer(serializers.Serializer):
    reason = serializers.CharField(help_text="Motivo de la baja; queda en la bitácora.")


class CallListQuerySerializer(serializers.Serializer):
    # Not trimmed: an unencoded + arrives as a trailing space and deserves its own hint.
    blood_group = serializers.CharField(trim_whitespace=False)

    def validate_blood_group(self, value: str) -> BloodGroup:
        if value in BloodGroup:
            return BloodGroup(value)
        if value.endswith(" ") and f"{value.rstrip()}+" in BloodGroup:
            raise serializers.ValidationError(
                f"Unknown blood group {value!r}: encode + as %2B in a query string "
                f"(blood_group={value.rstrip()}%2B)."
            )
        raise serializers.ValidationError(f"Unknown blood group {value!r}.")


# --- outputs -----------------------------------------------------------------------------------


class UnitSerializer(serializers.ModelSerializer):
    """A unit as stored right after the operation that changed it."""

    donor_id = serializers.CharField(allow_null=True)

    class Meta:
        model = BloodUnit
        fields = [
            "unit_id",
            "blood_group",
            "component",
            "collected_on",
            "expires_on",
            "status",
            "donor_id",
            "created_at",
        ]


class EventSerializer(serializers.ModelSerializer):
    unit_id = serializers.CharField()
    reservation_id = serializers.IntegerField(allow_null=True)
    request_id = serializers.CharField(allow_null=True)

    class Meta:
        model = BloodUnitEvent
        fields = [
            "id",
            "unit_id",
            "from_status",
            "to_status",
            "reason",
            "note",
            "occurred_at",
            "reservation_id",
            "request_id",
        ]


class UnitViewSerializer(serializers.Serializer):
    """A unit read at as_of: its effective status and its persisted history."""

    unit_id = serializers.CharField(source="unit.unit_id")
    blood_group = _choices(BloodGroup, source="unit.blood_group")
    component = _choices(Component, source="unit.component")
    collected_on = serializers.DateField(source="unit.collected_on")
    expires_on = serializers.DateField(source="unit.expires_on")
    status = _choices(UnitStatus, help_text="Estado efectivo en as_of.")
    donor_id = serializers.CharField(source="unit.donor_id", allow_null=True)
    created_at = serializers.DateTimeField(source="unit.created_at")
    as_of = serializers.DateTimeField(source="at")
    events = EventSerializer(many=True, help_text="Bitácora en orden (occurred_at, id).")


class ReservationSerializer(serializers.ModelSerializer):
    unit_id = serializers.CharField()
    request_id = serializers.CharField(allow_null=True)

    class Meta:
        model = Reservation
        fields = [
            "id",
            "unit_id",
            "request_id",
            "origin",
            "status",
            "created_at",
            "expires_at",
            "finished_at",
        ]


@dataclass(frozen=True)
class _ReservationLine:
    reservation: Reservation
    status: ReservationStatus


class ReservationLineSerializer(serializers.Serializer):
    """One reservation of a request, with its effective status at the request's as_of."""

    id = serializers.IntegerField(source="reservation.pk")
    unit_id = serializers.CharField(source="reservation.unit_id")
    blood_group = _choices(BloodGroup, source="reservation.unit.blood_group")
    expires_on = serializers.DateField(source="reservation.unit.expires_on")
    status = _choices(ReservationStatus, help_text="Estado efectivo en as_of de la solicitud.")
    expires_at = serializers.DateTimeField(source="reservation.expires_at")


class RequestSerializer(serializers.Serializer):
    """A stored request: its original outcome, never re-evaluated, read at as_of."""

    request_id = serializers.CharField(source="request.request_id")
    facility_id = serializers.CharField(source="request.facility_id")
    recipient_blood_group = _choices(BloodGroup, source="request.recipient_blood_group")
    component = _choices(Component, source="request.component")
    requested_quantity = serializers.IntegerField(source="request.requested_quantity")
    allow_partial = serializers.BooleanField(source="request.allow_partial")
    requested_at = serializers.DateTimeField(source="request.requested_at")
    processed_at = serializers.DateTimeField(source="request.processed_at")
    outcome = _choices(AllocationOutcome, source="request.outcome")
    rejection_reason = _choices(RejectionReason, source="request.rejection_reason", allow_null=True)
    reserved_quantity = serializers.IntegerField(source="request.reserved_quantity")
    available_compatible_units = serializers.IntegerField(
        source="request.available_compatible_units"
    )
    shortfall = serializers.SerializerMethodField(
        help_text="Déficit físico: max(0, requested_quantity - available_compatible_units)."
    )
    unfulfilled_quantity = serializers.SerializerMethodField(
        help_text="Unidades que no recibió: requested_quantity - reserved_quantity."
    )
    as_of = serializers.DateTimeField(source="at", help_text="Instante de los estados efectivos.")
    reservations = serializers.SerializerMethodField()

    @extend_schema_field(OpenApiTypes.INT)
    def get_shortfall(self, view) -> int:
        stored = view.request
        return max(0, stored.requested_quantity - stored.available_compatible_units)

    @extend_schema_field(OpenApiTypes.INT)
    def get_unfulfilled_quantity(self, view) -> int:
        return view.request.requested_quantity - view.request.reserved_quantity

    @extend_schema_field(ReservationLineSerializer(many=True))
    def get_reservations(self, view) -> list:
        lines = [_ReservationLine(reservation, status) for reservation, status in view.reservations]
        return ReservationLineSerializer(lines, many=True).data


class AllocationSerializer(RequestSerializer):
    replayed = serializers.BooleanField(
        help_text="true si request_id ya estaba registrado: no se evaluó ni se escribió nada."
    )


class ExpiringUnitSerializer(serializers.Serializer):
    unit_id = serializers.CharField(source="unit.unit_id")
    blood_group = _choices(BloodGroup, source="unit.blood_group")
    component = _choices(Component, source="unit.component")
    expires_on = serializers.DateField(source="unit.expires_on")
    status = _choices(UnitStatus, help_text="Estado efectivo.")
    days_left = serializers.IntegerField()


class GroupStockSerializer(serializers.Serializer):
    blood_group = _choices(BloodGroup)
    available_units = serializers.IntegerField()
    threshold = serializers.IntegerField()


class AlertsSerializer(serializers.Serializer):
    as_of = serializers.DateTimeField(source="at")
    expiring_units = ExpiringUnitSerializer(many=True)
    low_stock = GroupStockSerializer(many=True, help_text="Solo los grupos en alerta.")


class CandidateDonorSerializer(serializers.Serializer):
    donor_id = serializers.CharField()
    last_donation_on = serializers.DateField()


class DonorCallListSerializer(serializers.Serializer):
    as_of = serializers.DateTimeField(source="at")
    blood_group = _choices(BloodGroup, source="stock.blood_group")
    group_in_low_stock_alert = serializers.BooleanField(source="stock.in_alert")
    available_units = serializers.IntegerField(source="stock.available_units")
    threshold = serializers.IntegerField(source="stock.threshold")
    donors = CandidateDonorSerializer(many=True, help_text="En orden de convocatoria (R8).")


class ErrorSerializer(serializers.Serializer):
    code = _choices(ErrorCode)
    message = serializers.CharField()
    details = serializers.DictField()


class ErrorResponseSerializer(serializers.Serializer):
    error = ErrorSerializer()


class GroupRecommendationSerializer(serializers.Serializer):
    blood_group = _choices(BloodGroup, help_text="Grupo del receptor y de las unidades a pedir.")
    requested_units = serializers.IntegerField(
        help_text="Unidades pedidas para receptores del grupo en la ventana, cumplidas o no."
    )
    reserved_units = serializers.IntegerField(help_text="De ellas, las reservadas.")
    weekly_demand = serializers.IntegerField(
        help_text="requested_units / observed_days × 7, redondeado hacia arriba."
    )
    available_units = serializers.IntegerField(help_text="Disponibles ahora (estado efectivo).")
    usable_units = serializers.IntegerField(
        help_text="De las disponibles, las que siguen vigentes en horizon_end."
    )
    threshold = serializers.IntegerField(help_text="Umbral de stock del grupo (R7).")
    in_low_stock_alert = serializers.BooleanField(source="in_alert")
    recommended_units = serializers.IntegerField(
        help_text="max(0, weekly_demand + threshold − usable_units)."
    )


class WeeklyRecommendationSerializer(serializers.Serializer):
    as_of = serializers.DateTimeField(source="at")
    history_start = serializers.DateField(help_text="Primer día local de la ventana de 28 días.")
    history_end = serializers.DateField(help_text="Último día local de la ventana: hoy.")
    horizon_end = serializers.DateField(help_text="Último día de la semana que se cubre.")
    observed_days = serializers.IntegerField(
        help_text=(
            "Días calendario desde la primera solicitud de la ventana hasta hoy; los días sin "
            "solicitudes cuentan como demanda cero. 0: sin historial."
        )
    )
    requests = serializers.IntegerField(
        help_text="Solicitudes registradas en la ventana (un reintento no es una nueva)."
    )
    groups = GroupRecommendationSerializer(many=True)
