from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView

from apps.households import settings_views
from apps.households import views as household_views


def root(request):
    """The kitchen screen goes to the hub; a person on their phone or computer
    to Photos (the phone pages), with the hub one tap away; anyone else to
    the hub, which sends them to sign in or pair."""
    from django.shortcuts import redirect

    from apps.devices.pairing import COOKIE
    from apps.households.access import is_shell

    if is_shell(request) or request.COOKIES.get(COOKIE) or not request.user.is_authenticated:
        return redirect("hub:home")
    return redirect("photos:manage")


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz", healthz),
    path("", root, name="root"),
    path("", include("apps.accounts.urls")),
    path("accounts/login/", RedirectView.as_view(url="/login/", query_string=True)),
    path("accounts/", include("allauth.urls")),
    path("hub/", include("apps.hub.urls")),
    path("photos/", include("apps.photos.urls")),
    path("household/", household_views.household, name="household"),
    path("household/settings/", settings_views.hub_settings, name="hub-settings"),
    path("", include("apps.devices.urls")),
    path("invite/<str:token>/", household_views.invite, name="invite"),
    path("admin/", admin.site.urls),
]
