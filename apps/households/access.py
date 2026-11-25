"""Who can see which household.

Phase 0 has no paired devices yet: the hub screens need an adult (Admin or
Member) signed in, which is how the kitchen screen's browser stays signed in
until pairing (RFC 8628) lands in Phase 1.
"""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import render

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
        return view(request, *args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.membership.role != HouseholdMember.Role.ADMIN:
            raise Http404()
        return view(request, *args, **kwargs)

    return household_required(wrapper)
