from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from blood_bank.api import views

urlpatterns = [
    path("donations/", views.DonationsView.as_view(), name="donations"),
    path("blood-requests/", views.BloodRequestsView.as_view(), name="blood-requests"),
    path(
        "blood-requests/<str:request_id>/",
        views.BloodRequestDetailView.as_view(),
        name="blood-request",
    ),
    path(
        "reservations/<int:reservation_id>/transfuse/",
        views.TransfuseView.as_view(),
        name="transfuse",
    ),
    path("units/<str:unit_id>/", views.UnitDetailView.as_view(), name="unit"),
    path("units/<str:unit_id>/discard/", views.DiscardView.as_view(), name="discard"),
    path("alerts/", views.AlertsView.as_view(), name="alerts"),
    path("donors/call-list/", views.DonorCallListView.as_view(), name="donor-call-list"),
    path(
        "replenishment/weekly/",
        views.WeeklyRecommendationView.as_view(),
        name="weekly-recommendation",
    ),
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
]
