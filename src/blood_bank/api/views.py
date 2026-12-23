"""Thin HTTP views: validate the input, call one service, map its result (plan section 8).

A view never opens a transaction: each service owns its own, so a rejection keeps the mandatory
expiries the service committed. Business rejections the services return become their HTTP error;
the ones they raise, like every other exception, go through api.errors.exception_handler.
"""

from django.conf import settings
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from blood_bank import clock
from blood_bank.api import openapi
from blood_bank.api.errors import error_response, rejection_response
from blood_bank.api.serializers import (
    AlertsSerializer,
    AllocationSerializer,
    BloodRequestSerializer,
    CallListQuerySerializer,
    DiscardSerializer,
    DonationSerializer,
    DonorCallListSerializer,
    EventSerializer,
    RequestSerializer,
    ReservationSerializer,
    UnitSerializer,
    UnitViewSerializer,
    WeeklyRecommendationSerializer,
)
from blood_bank.domain.blood import BloodGroup
from blood_bank.errors import ErrorCode
from blood_bank.integrations.dataset import THRESHOLDS_FILE, Thresholds, read_thresholds
from blood_bank.services.allocation import allocate
from blood_bank.services.donations import register_donation
from blood_bank.services.reporting import (
    alerts,
    donor_call_list,
    request_view,
    unit_view,
    weekly_recommendation,
)
from blood_bank.services.reservations import discard_unit, transfuse

E = ErrorCode


def _thresholds() -> Thresholds:
    # Read on every request, outside any transaction: a small file, and an edit applies at once.
    return read_thresholds(settings.DATASET_DIR / THRESHOLDS_FILE)


class DonationsView(APIView):
    @extend_schema(
        summary="Registrar una donación",
        description=(
            "Registra una unidad donada con su vencimiento según el componente (R1: 42, 5 o 365 "
            "días desde la extracción). Si el donante existe, su última donación avanza (nunca "
            "retrocede). Una donación histórica ya vencida responde 201 con `status: discarded`: "
            "se registra y se descarta en el mismo instante, con sus dos eventos (R5)."
        ),
        request=DonationSerializer,
        responses={
            201: UnitSerializer,
            **openapi.errors(
                E.VALIDATION_ERROR,
                E.MALFORMED_REQUEST,
                E.COLLECTION_DATE_IN_FUTURE,
                E.DUPLICATE_UNIT_ID,
                E.UNKNOWN_DONOR,
                E.DONOR_BLOOD_GROUP_MISMATCH,
                E.INVENTORY_BUSY,
                invalid=openapi.INVALID_DONATION,
            ),
        },
        parameters=[openapi.RETRY_AFTER],
        examples=openapi.DONATION_EXAMPLES,
    )
    def post(self, request):
        donation = DonationSerializer(data=request.data)
        donation.is_valid(raise_exception=True)
        unit = register_donation(donation.to_input(), clock.now)
        return Response(UnitSerializer(unit).data, status=201)


class BloodRequestsView(APIView):
    @extend_schema(
        summary="Evaluar una solicitud de glóbulos rojos",
        description=(
            "Evalúa una solicitud nueva y reserva sus unidades por 24 h, todo o nada: primero el "
            "grupo idéntico, luego los compatibles y O- al final, cada nivel por vencimiento más "
            "próximo (R3, R4). Antes se descartan las unidades vencidas y se liberan las reservas "
            "terminadas, aunque la solicitud se rechace (R5).\n\n"
            "201: solicitud registrada, también si su resultado es `rejected` (con su déficit). "
            "200: el mismo `request_id` con el mismo contenido clínico (`requested_at` no cuenta) "
            "devuelve el resultado original con `replayed: true`, sin evaluar ni escribir (R6). "
            "Los estados de las reservas son los efectivos en `as_of`."
        ),
        request=BloodRequestSerializer,
        responses={
            201: AllocationSerializer,
            200: AllocationSerializer,
            **openapi.errors(
                E.VALIDATION_ERROR,
                E.MALFORMED_REQUEST,
                E.REQUEST_ID_CONFLICT,
                E.UNSUPPORTED_COMPONENT,
                E.UNKNOWN_FACILITY,
                E.INVENTORY_BUSY,
                E.CLOCK_REGRESSION,
            ),
        },
        parameters=[openapi.RETRY_AFTER],
        examples=openapi.BLOOD_REQUEST_EXAMPLES,
    )
    def post(self, request):
        blood_request = BloodRequestSerializer(data=request.data)
        blood_request.is_valid(raise_exception=True)
        result = allocate(blood_request.to_input(), clock.now)
        status = 200 if result.replayed else 201
        return Response(AllocationSerializer(result).data, status=status)


class BloodRequestDetailView(APIView):
    @extend_schema(
        summary="Consultar una solicitud",
        description=(
            "El resultado original de la solicitud, que nunca cambia, y el estado efectivo de sus "
            "reservas en `as_of`: una reserva cuyas 24 h terminaron se informa `expired` aunque el "
            "mantenimiento no haya corrido. No escribe nada."
        ),
        responses={200: RequestSerializer, **openapi.errors(E.REQUEST_NOT_FOUND)},
        examples=openapi.REQUEST_DETAIL_EXAMPLES,
    )
    def get(self, request, request_id: str):
        view = request_view(request_id, clock.now)
        if view is None:
            return error_response(
                E.REQUEST_NOT_FOUND,
                f"Request {request_id} does not exist.",
                {"request_id": request_id},
            )
        return Response(RequestSerializer(view).data)


class TransfuseView(APIView):
    @extend_schema(
        summary="Transfundir una reserva",
        description=(
            "Transfunde la unidad de una reserva activa (R2). Si al evaluarla sus 24 h ya "
            "terminaron (409 `RESERVATION_EXPIRED`) o la unidad venció (409 `UNIT_EXPIRED`), la "
            "transfusión no se aplica, pero la liberación o el descarte quedan registrados. Una "
            "reserva antigua nunca llega a una unidad reservada de nuevo para otra solicitud."
        ),
        request=None,
        responses={
            200: ReservationSerializer,
            **openapi.errors(
                E.RESERVATION_NOT_FOUND,
                E.RESERVATION_NOT_ACTIVE,
                E.RESERVATION_EXPIRED,
                E.UNIT_EXPIRED,
                E.INVENTORY_BUSY,
                E.CLOCK_REGRESSION,
            ),
        },
        parameters=[openapi.RETRY_AFTER],
        examples=openapi.TRANSFUSION_EXAMPLES,
    )
    def post(self, request, reservation_id: int):
        result = transfuse(reservation_id, clock.now)
        if result.rejection is not None:
            return rejection_response(result.rejection)
        return Response(ReservationSerializer(result.reservation).data)


class UnitDetailView(APIView):
    @extend_schema(
        summary="Consultar una unidad y su bitácora",
        description=(
            "La unidad con su estado efectivo en `as_of` (una vencida se informa `discarded` y "
            "una reservada cuyas 24 h terminaron, `available`) y su bitácora, que muestra solo "
            "hechos registrados, en orden (occurred_at, id). No escribe nada."
        ),
        responses={200: UnitViewSerializer, **openapi.errors(E.UNIT_NOT_FOUND)},
        examples=openapi.UNIT_EXAMPLES,
    )
    def get(self, request, unit_id: str):
        view = unit_view(unit_id, clock.now)
        if view is None:
            return error_response(
                E.UNIT_NOT_FOUND, f"Unit {unit_id} does not exist.", {"unit_id": unit_id}
            )
        return Response(UnitViewSerializer(view).data)


class DiscardView(APIView):
    @extend_schema(
        summary="Dar de baja una unidad",
        description=(
            "Baja manual de una unidad disponible o reservada, con su motivo (R2); si estaba "
            "reservada, su reserva se cierra. Una unidad transfundida, descartada o que la misma "
            "evaluación registra como vencida responde 409 `INVALID_STATE_TRANSITION`."
        ),
        request=DiscardSerializer,
        responses={
            200: EventSerializer,
            **openapi.errors(
                E.VALIDATION_ERROR,
                E.MALFORMED_REQUEST,
                E.UNIT_NOT_FOUND,
                E.INVALID_STATE_TRANSITION,
                E.INVENTORY_BUSY,
                E.CLOCK_REGRESSION,
                invalid=openapi.INVALID_DISCARD,
            ),
        },
        parameters=[openapi.RETRY_AFTER],
        examples=openapi.DISCARD_EXAMPLES,
    )
    def post(self, request, unit_id: str):
        body = DiscardSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        result = discard_unit(unit_id, body.validated_data["reason"], clock.now)
        if result.rejection is not None:
            return rejection_response(result.rejection)
        return Response(EventSerializer(result.event).data)


class AlertsView(APIView):
    @extend_schema(
        summary="Alertas de vencimiento y de stock bajo",
        description=(
            "Las unidades disponibles o reservadas que vencen dentro de los días configurados "
            "por componente, y los grupos con menos glóbulos rojos disponibles que su umbral "
            "(R7, `umbrales.json`). Estados efectivos en `as_of`; no escribe nada."
        ),
        responses={200: AlertsSerializer, **openapi.errors()},
        examples=openapi.ALERT_EXAMPLES,
    )
    def get(self, request):
        thresholds = _thresholds()
        return Response(AlertsSerializer(alerts(clock.now, thresholds)).data)


class DonorCallListView(APIView):
    @extend_schema(
        summary="Donantes a convocar",
        description=(
            "Los donantes elegibles del grupo, en orden de convocatoria: sin diferimiento y con "
            "90 días o más desde su última donación, la más antigua primero (R8). Incluye el "
            "stock del grupo y si está en alerta (R7); la lista se entrega igual si no lo está."
        ),
        parameters=[
            OpenApiParameter(
                "blood_group",
                enum=[group.value for group in BloodGroup],
                required=True,
                description="Grupo sanguíneo. En la URL, + se escribe %2B: `blood_group=O%2B`.",
            )
        ],
        responses={
            200: DonorCallListSerializer,
            **openapi.errors(E.VALIDATION_ERROR, invalid=openapi.INVALID_CALL_LIST),
        },
        examples=openapi.CALL_LIST_EXAMPLES,
    )
    def get(self, request):
        query = CallListQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        thresholds = _thresholds()
        group = query.validated_data["blood_group"]
        call_list = donor_call_list(group, clock.now, thresholds)
        return Response(DonorCallListSerializer(call_list).data)


class WeeklyRecommendationView(APIView):
    @extend_schema(
        summary="Recomendación semanal de glóbulos rojos",
        description=(
            "Unidades a pedir por grupo para los próximos 7 días. Es una estimación determinista "
            "y explicable, no un modelo predictivo:\n\n"
            "- Demanda: las solicitudes registradas cuya hora `requested_at` cae en los últimos "
            "28 días locales (hoy incluido), por grupo del receptor, cumplidas o rechazadas: una "
            "rechazada es demanda que el stock no cubrió. Un reintento no suma: es la misma "
            "solicitud. Se supone que cada grupo se cubre con su grupo idéntico.\n"
            "- `weekly_demand` = techo(unidades pedidas / `observed_days` × 7), con "
            "`observed_days` en días calendario desde la primera solicitud de la ventana.\n"
            "- `recommended_units` = max(0, `weekly_demand` + umbral − `usable_units`), donde "
            "`usable_units` son las disponibles que siguen vigentes al final de la semana.\n"
            "- Sin historial (`observed_days` = 0) solo se repone hasta el umbral.\n\n"
            "Limitación: el dataset trae un solo día de demanda (`observed_days` = 1), así que "
            "la recomendación multiplica ese día por 7 y una sola solicitud grande la domina. "
            "Estados efectivos en `as_of`; no escribe nada."
        ),
        responses={200: WeeklyRecommendationSerializer, **openapi.errors()},
        examples=openapi.WEEKLY_EXAMPLES,
    )
    def get(self, request):
        thresholds = _thresholds()
        recommendation = weekly_recommendation(clock.now, thresholds)
        return Response(WeeklyRecommendationSerializer(recommendation).data)
