import segno
from django.contrib import messages
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_POST

from apps.households.access import household_required
from apps.households.models import HouseholdMember

from . import pairing
from .models import normalize_code

SESSION_KEY = "pairing_device_code"
# Wrong codes typed on /activate/, per person, before a pause.
MAX_FAILED_CODES = 10
FAILED_CODES_WINDOW = 10 * 60


def pair(request):
    """The screen's side: a code and a QR code to approve it from a phone."""
    if pairing.device_for(request) is not None:
        return redirect("hub:home")
    req = pairing.find(request.session.get(SESSION_KEY, ""))
    if req is None or req.status != req.Status.PENDING or req.is_expired:
        req, device_code = pairing.start()
        request.session[SESSION_KEY] = device_code
    activate = request.build_absolute_uri(reverse("activate"))
    full = f"{activate}?{urlencode({'code': req.user_code})}"
    qr = segno.make(full, error="m").svg_inline(scale=10, border=2, dark="#11161D", light="#FFFFFF", omitsize=True)
    return render(
        request,
        "devices/pair.html",
        {
            "code": req.user_code,
            "activate_short": activate.split("://", 1)[1].rstrip("/"),
            "qr": qr,
            "interval": pairing.POLL_INTERVAL,
        },
    )


@require_POST
def pair_poll(request):
    status, token = pairing.claim(request.session.get(SESSION_KEY, ""))
    response = JsonResponse({"status": status})
    if status == "approved":
        request.session.pop(SESSION_KEY, None)
        response.set_cookie(
            pairing.COOKIE,
            token,
            max_age=pairing.COOKIE_MAX_AGE,
            secure=request.is_secure(),
            httponly=True,
            samesite="Lax",
        )
    return response


@household_required
def activate(request):
    """The phone's side: an admin approves the code on the screen."""
    is_admin = request.membership.role == HouseholdMember.Role.ADMIN
    code = normalize_code(request.POST.get("code") or request.GET.get("code") or "")
    context = {"code": code, "household": request.household, "is_admin": is_admin, "name": "Kitchen screen"}
    if request.method == "POST" and is_admin:
        failures_key = f"pair-fail:{request.user.pk}"
        if cache.get(failures_key, 0) >= MAX_FAILED_CODES:
            context["error"] = "Too many wrong codes. Wait ten minutes, then try again."
            return render(request, "devices/activate.html", context, status=429)
        req = pairing.open_request(code) if code else None
        if req is None:
            cache.set(failures_key, cache.get(failures_key, 0) + 1, FAILED_CODES_WINDOW)
            context["error"] = "That code isn't waiting for approval. Check the screen: codes last ten minutes."
            return render(request, "devices/activate.html", context, status=400)
        if request.POST.get("op") == "deny":
            pairing.deny(req)
            messages.success(request, "Not paired. The screen will show a new code.")
            return redirect("household")
        name = request.POST.get("name", "")
        device = pairing.approve(req, household=request.household, name=name, approved_by=request.user)
        messages.success(request, f"Paired {device.name}. It'll switch to the hub in a few seconds.")
        return redirect("household")
    return render(request, "devices/activate.html", context)
