from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode

from . import invites
from .access import household_required
from .models import HouseholdInvite, HouseholdMember


@household_required
def household(request):
    """Who's in the household, and (for admins) inviting the adults."""
    hh = request.household
    is_admin = request.membership.role == HouseholdMember.Role.ADMIN
    new_link = None
    if request.method == "POST":
        if not is_admin:
            messages.error(request, "Only an admin can invite people.")
            return redirect("household")
        op = request.POST.get("op")
        if op == "invite":
            member = None
            if request.POST.get("member"):
                member = get_object_or_404(HouseholdMember, pk=request.POST["member"], household=hh)
            try:
                invite = invites.create_invite(
                    household=hh,
                    invited_by=request.user,
                    email=request.POST.get("email", ""),
                    role=request.POST.get("role") or (member.role if member else HouseholdMember.Role.MEMBER),
                    member=member,
                    display_name=request.POST.get("name", ""),
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("household")
            if invites.send_invite_email(request, invite):
                messages.success(request, f"Invited {invite.display_name}. They'll get an email at {invite.email}.")
            else:
                messages.success(request, f"Invited {invite.display_name}. Send them the link below.")
            return redirect(f"{reverse('household')}?link={invite.pk}")
        if op == "add_calendar":
            from django.core.validators import URLValidator

            from apps.calendars.models import CalendarSource

            name = request.POST.get("name", "").strip()[:60]
            url = request.POST.get("url", "").strip()
            if url.startswith("webcal://"):
                url = "https://" + url[len("webcal://"):]
            try:
                URLValidator(schemes=["https"])(url)
            except ValidationError:
                messages.error(request, "That isn't an https calendar address (ICS).")
                return redirect("household")
            member = hh.members.filter(pk=request.POST.get("member") or 0).first()
            CalendarSource.objects.create(household=hh, name=name or "Calendar", url=url, member=member)
            messages.success(request, f"Added {name or 'the calendar'}. It shows on the hub within a minute.")
            return redirect("household")
        if op == "remove_calendar":
            from apps.calendars.models import CalendarSource

            CalendarSource.objects.filter(pk=request.POST.get("calendar"), household=hh).delete()
            messages.success(request, "Calendar removed.")
            return redirect("household")
        if op == "revoke_device":
            from apps.devices.models import HubDevice
            from apps.devices.pairing import revoke

            device = get_object_or_404(HubDevice, pk=request.POST.get("device"), household=hh)
            revoke(device)
            messages.success(request, f"{device.name} is unpaired. It'll show a new pairing code.")
            return redirect("household")
        if op == "revoke":
            HouseholdInvite.objects.filter(pk=request.POST.get("invite"), household=hh, accepted_at__isnull=True).delete()
            messages.success(request, "Invite cancelled.")
        return redirect("household")

    if is_admin and request.GET.get("link"):
        new_link = HouseholdInvite.objects.filter(pk=request.GET["link"], household=hh).first()
    open_invites = [i for i in hh.invites.filter(accepted_at__isnull=True).select_related("member") if i.is_open]
    pending_by_member = {i.member_id: i for i in open_invites if i.member_id}
    members = list(hh.members.select_related("user"))
    for m in members:
        m.pending = pending_by_member.get(m.pk)
    return render(
        request,
        "households/household.html",
        {
            "household": hh,
            "members": members,
            "is_admin": is_admin,
            "other_invites": [i for i in open_invites if not i.member_id],
            "new_link": invites.invite_url(request, new_link) if new_link else "",
            "new_link_invite": new_link,
            "email_enabled": invites.email_enabled(),
            "adult_roles": [(r.value, r.label) for r in invites.ADULT_ROLES],
            "devices": hh.devices.filter(revoked_at__isnull=True).select_related("approved_by"),
            "calendars": hh.calendars.select_related("member"),
        },
    )


def invite(request, token):
    """The link in an invite email. Signed in: join and go on. Not yet:
    the sign-in card, which comes back here afterwards."""
    found = invites.open_invite(token)
    if found is None:
        return render(request, "households/invite_gone.html", status=404)
    if request.user.is_authenticated:
        invites.accept(found, request.user)
        messages.success(request, f"Welcome to {found.household.name}!")
        return redirect("household")
    start = reverse("openid_connect_login", kwargs={"provider_id": settings.POCKET_ID_PROVIDER_ID})
    start = f"{start}?{urlencode({'next': request.path})}"
    configured = bool(settings.SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"])
    return render(request, "accounts/login.html", {"start_url": start, "configured": configured, "invite": found})
