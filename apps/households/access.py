"""Who can see which household.

- household_required: an adult (Admin or Member) signed in with Pocket ID.
  The phone pages (Household, Photos management) use it.
- hub_access: that, or a paired screen (apps/devices): the hub screens,
  their chores and lists, and the slideshow's photos. A screen never gets
  the phone pages.

The kitchen screen's app announces itself (vHubShell in its user agent); when
it isn't paired it's sent to /pair/ rather than a Pocket ID sign-in it can't
render.
"""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import redirect, render

import observability

from .models import HouseholdMember


def membership_for(user):
    """The signed-in adult's membership: their first household."""
    if not user.is_authenticated:
        return None
    return (
        HouseholdMember.objects.select_related("household")
        .filter(user=user, role__in=[HouseholdMember.Role.ADMIN, HouseholdMember.Role.MEMBER])
        .order_by("household_id")
        .first()
    )


def household_required(view):
    """Sets request.household and request.membership, or says why not."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        membership = membership_for(request.user)
        if membership is None:
            return render(request, "hub/no_household.html", status=403)
        request.membership = membership
        request.household = membership.household
        request.device = None
        return view(request, *args, **kwargs)

    return wrapper


def is_shell(request) -> bool:
    return "vHubShell/" in request.headers.get("User-Agent", "")


def hub_access(view):
    """An adult signed in, or a paired screen. Sets request.household,
    request.membership (None for a screen) and request.device."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.user.is_authenticated:
            return household_required(view)(request, *args, **kwargs)
        from apps.devices.pairing import device_for

        device = device_for(request)
        if device is None:
            if is_shell(request):
                return redirect("pair")
            return redirect_to_login(request.get_full_path())
        observability.set_user_info({"id": f"device:{device.pk}", "username": device.name})
        request.device = device
        request.membership = None
        request.household = device.household
        return view(request, *args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.membership.role != HouseholdMember.Role.ADMIN:
            raise Http404()
        return view(request, *args, **kwargs)

    return household_required(wrapper)
