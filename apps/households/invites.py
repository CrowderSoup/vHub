"""Inviting an adult into a household, by email.

An admin invites someone from the Household page. vHub emails them a link
(when email is set up) and shows the link to copy either way. They join the
moment they sign in with Pocket ID:

- through the link (/invite/<token>/), whatever their email; or
- on any sign-in whose Pocket ID email matches an open invite
  (accept_by_email, from the user_logged_in signal).

No one has to run anything after they sign in.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import Household, HouseholdInvite, HouseholdMember

log = logging.getLogger(__name__)

ADULT_ROLES = (HouseholdMember.Role.ADMIN, HouseholdMember.Role.MEMBER)


def create_invite(*, household: Household, invited_by, email: str, role: str, member=None, display_name="") -> HouseholdInvite:
    email = (email or "").strip()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise ValidationError("That doesn't look like an email address.") from exc
    if role not in ADULT_ROLES:
        raise ValidationError("Only adults are invited; kids don't sign in.")
    if member is not None:
        if member.household_id != household.pk:
            raise ValidationError("That person isn't in this household.")
        if member.user_id:
            raise ValidationError(f"{member.display_name} has already joined.")
        display_name = member.display_name
    display_name = (display_name or "").strip()[:40] or email.split("@")[0][:40]
    if HouseholdMember.objects.filter(household=household, user__email__iexact=email).exists():
        raise ValidationError(f"{email} is already in {household.name}.")
    with transaction.atomic():
        # One open invite per address and household: a new one replaces the old.
        HouseholdInvite.objects.filter(household=household, email__iexact=email, accepted_at__isnull=True).delete()
        return HouseholdInvite.objects.create(
            household=household,
            member=member,
            display_name=display_name,
            email=email,
            role=role,
            invited_by=invited_by,
        )


def invite_url(request, invite: HouseholdInvite) -> str:
    return request.build_absolute_uri(reverse("invite", args=[invite.token]))


def email_enabled() -> bool:
    return settings.EMAIL_ENABLED


def send_invite_email(request, invite: HouseholdInvite) -> bool:
    """Email the invite. False (and nothing sent) when email isn't set up or
    the send fails; the page then offers the link to copy."""
    if not email_enabled():
        return False
    url = invite_url(request, invite)
    body = (
        f"Hi {invite.display_name},\n\n"
        f"{invite.inviter_name} invited you to {invite.household.name} on vHub, the family hub: "
        "chores, the grocery lists and photos for the screen downstairs.\n\n"
        f"Join here (sign in with Pocket ID, as {invite.email}):\n{url}\n\n"
        f"The link works until {invite.expires_at:%B %-d}.\n"
    )
    try:
        send_mail(
            f"{invite.inviter_name} invited you to {invite.household.name} on vHub",
            body,
            None,
            [invite.email],
        )
    except Exception:
        log.exception("invite email to household %s failed", invite.household_id)
        return False
    invite.emailed_at = timezone.now()
    invite.save(update_fields=["emailed_at"])
    return True


@transaction.atomic
def accept(invite: HouseholdInvite, user) -> HouseholdMember:
    """Put `user` in the invite's household. Safe to call twice."""
    # Lock only the invite row. select_related("member") here would be an
    # outer join (member is nullable), which Postgres won't lock FOR UPDATE.
    invite = HouseholdInvite.objects.select_for_update().get(pk=invite.pk)
    existing = HouseholdMember.objects.filter(household_id=invite.household_id, user=user).first()
    if existing is not None:
        member = existing
    elif invite.member is not None and invite.member.user_id is None:
        member = invite.member
        member.user = user
        member.role = invite.role
        member.save(update_fields=["user", "role"])
    else:
        last = HouseholdMember.objects.filter(household_id=invite.household_id).order_by("-sort_order").first()
        member = HouseholdMember.objects.create(
            household_id=invite.household_id,
            user=user,
            display_name=invite.display_name,
            role=invite.role,
            sort_order=(last.sort_order + 1) if last else 0,
        )
    if invite.accepted_at is None:
        invite.accepted_at = timezone.now()
        invite.accepted_by = user
        invite.save(update_fields=["accepted_at", "accepted_by"])
    log.info("user %s joined household %s", user.pk, invite.household_id)
    return member


def open_invite(token: str) -> HouseholdInvite | None:
    invite = HouseholdInvite.objects.select_related("household", "invited_by").filter(token=token).first()
    return invite if invite is not None and invite.is_open else None


def accept_by_email(user) -> list[HouseholdMember]:
    """Join every household with an open invite for this user's email."""
    if not user.email:
        return []
    invites = HouseholdInvite.objects.filter(
        email__iexact=user.email, accepted_at__isnull=True, expires_at__gt=timezone.now()
    )
    return [accept(invite, user) for invite in invites]
