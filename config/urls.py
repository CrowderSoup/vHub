from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView

from apps.households import views as household_views


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz", healthz),
    path("", RedirectView.as_view(url="/hub/", permanent=False)),
    path("", include("apps.accounts.urls")),
    path("accounts/login/", RedirectView.as_view(url="/login/", query_string=True)),
    path("accounts/", include("allauth.urls")),
    path("hub/", include("apps.hub.urls")),
    path("photos/", include("apps.photos.urls")),
    path("household/", household_views.household, name="household"),
    path("", include("apps.devices.urls")),
    path("invite/<str:token>/", household_views.invite, name="invite"),
    path("admin/", admin.site.urls),
]
