"""Paired screens (the kitchen Skylight) and the pairing requests that make them.

Pairing follows the OAuth 2.0 Device Authorization Grant (RFC 8628) in a
browser's terms: the screen shows a short user code and a QR code, an admin
approves that code on their phone, and the screen then gets its own device
token. The token is a cookie the screen keeps; only its hash is stored.
"""

import hashlib
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.households.models import Household

# No 0/O, 1/I/L, 5/S, 2/Z: the code is read off a screen and typed on a phone.
CODE_ALPHABET = "ABCDEFGHJKMNPQRTUVWXY346789"


def hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def new_user_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(text: str) -> str:
    raw = "".join(c for c in (text or "").upper() if c in CODE_ALPHABET)
    return f"{raw[:4]}-{raw[4:8]}" if len(raw) == 8 else ""


class PairingRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        DENIED = "denied"
        CLAIMED = "claimed"  # the screen has picked up its token

    device_code_hash = models.CharField(max_length=64, unique=True)
    user_code = models.CharField(max_length=9, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    device = models.ForeignKey("HubDevice", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    # The token, between approval and the screen's next poll. Cleared once claimed.
    pending_token = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at


class HubDevice(models.Model):
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="devices")
    name = models.CharField(max_length=60)
    token_hash = models.CharField(max_length=64, unique=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    approved_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-approved_at"]

    def __str__(self):
        return f"{self.name} ({self.household})"

    @property
    def is_active(self):
        return self.revoked_at is None
