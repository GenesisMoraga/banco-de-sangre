from django.urls import include, path

urlpatterns = [
    path("api/", include("blood_bank.api.urls")),
]

# A JSON 404 for any route that does not exist, like every other API error.
handler404 = "blood_bank.api.errors.not_found"
