"""Households: who lives together, and which vTodo/vJournal data is theirs.

Phase 0 links an existing vTodo workspace and existing vJournal lists by id.
Provisioning them (and the reconcile job) comes later; see vHub Design.
"""

import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


def _valid_timezone(value):
    if value not in zoneinfo.available_timezones():
        raise ValidationError(f"{value} isn't a time zone.")


class Household(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    timezone = models.CharField(max_length=64, default="America/Denver", validators=[_valid_timezone])
    vtodo_workspace_id = models.PositiveIntegerField(null=True, blank=True)
    # Only these projects' tasks are chores, so trip and school projects
    # stay off the hub.
    vtodo_chore_project_ids = models.JSONField(default=list, blank=True)
    # Where the weather on the hub is for (Open-Meteo, apps/hub/weather.py).
    place_name = models.CharField(max_length=120, blank=True)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    fahrenheit = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    @property
    def tz(self):
        return zoneinfo.ZoneInfo(self.timezone)

    @property
    def vupload_owner(self):
        return f"household:{self.pk}"


class HouseholdMember(models.Model):
    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"
        KID = "kid", "Kid"

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="members")
    # Kids don't sign in, so they have no user.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="memberships"
    )
    display_name = models.CharField(max_length=40)
    color = models.CharField(max_length=7, default="#0F766E", help_text="Hex, e.g. #0F766E")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    vtodo_assignee_id = models.PositiveIntegerField(null=True, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["household", "user"], condition=models.Q(user__isnull=False), name="one_membership_per_user"
            )
        ]

    def __str__(self):
        return f"{self.display_name} ({self.household})"

    @property
    def initial(self):
        return self.display_name[:1].upper()

    @property
    def is_adult(self):
        return self.role in (self.Role.ADMIN, self.Role.MEMBER)


class HouseholdList(models.Model):
    """A vJournal list shown on the hub. Hide one (a gift list, say) to keep
    it in vJournal but off the kitchen screen."""

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="lists")
    vjournal_list_id = models.UUIDField()
    title_override = models.CharField(max_length=80, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_hidden = models.BooleanField(default=False)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["household", "vjournal_list_id"], name="one_row_per_list"),
        ]

    def __str__(self):
        return self.title_override or str(self.vjournal_list_id)


def _invite_token():
    import secrets

    return secrets.token_urlsafe(24)


def _invite_expiry():
    import datetime as dt

    from django.utils import timezone

    return timezone.now() + dt.timedelta(days=14)


class HouseholdInvite(models.Model):
    """An adult invited by email. They join when they sign in with Pocket ID,
    either because their Pocket ID email matches or because they came in
    through the invite link (apps/households/invites.py)."""

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="invites")
    # The member row they'll take over (e.g. one made by seed_cpu), or a new one.
    member = models.ForeignKey(HouseholdMember, on_delete=models.CASCADE, null=True, blank=True, related_name="invites")
    display_name = models.CharField(max_length=40)
    email = models.EmailField()
    role = models.CharField(max_length=10, choices=HouseholdMember.Role.choices, default=HouseholdMember.Role.MEMBER)
    token = models.CharField(max_length=64, unique=True, default=_invite_token)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=_invite_expiry)
    emailed_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.email} → {self.household}"

    @property
    def is_open(self):
        from django.utils import timezone

        return self.accepted_at is None and self.expires_at > timezone.now()

    @property
    def inviter_name(self):
        user = self.invited_by
        if user is None:
            return "Someone"
        return user.first_name or user.get_full_name() or user.get_username()
