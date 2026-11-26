"""Pairing a screen, and recognising a paired one on each request."""

from __future__ import annotations

import datetime as dt
import secrets

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import HubDevice, PairingRequest, hash_secret, new_user_code

COOKIE = "vhub_device"
COOKIE_MAX_AGE = 60 * 60 * 24 * 365 * 10  # a screen stays paired until revoked
REQUEST_LIFETIME = dt.timedelta(minutes=10)
POLL_INTERVAL = 5
LAST_SEEN_RESOLUTION = dt.timedelta(minutes=5)


def start() -> tuple[PairingRequest, str]:
    """A new pairing request and its device code (kept by the screen)."""
    device_code = secrets.token_urlsafe(32)
    for _ in range(5):
        try:
            with transaction.atomic():
                req = PairingRequest.objects.create(
                    device_code_hash=hash_secret(device_code),
                    user_code=new_user_code(),
                    expires_at=timezone.now() + REQUEST_LIFETIME,
                )
            return req, device_code
        except IntegrityError:  # a user code collision: draw again
            continue
    raise RuntimeError("couldn't draw a free pairing code")


def find(device_code: str) -> PairingRequest | None:
    if not device_code:
        return None
    return PairingRequest.objects.filter(device_code_hash=hash_secret(device_code)).first()


def open_request(user_code: str) -> PairingRequest | None:
    req = PairingRequest.objects.filter(user_code=user_code, status=PairingRequest.Status.PENDING).first()
    return req if req is not None and not req.is_expired else None


@transaction.atomic
def approve(req: PairingRequest, *, household, name: str, approved_by) -> HubDevice:
    req = PairingRequest.objects.select_for_update().get(pk=req.pk)
    if req.status != PairingRequest.Status.PENDING or req.is_expired:
        raise ValueError("that code isn't waiting any more")
    token = secrets.token_urlsafe(32)
    device = HubDevice.objects.create(
        household=household,
        name=(name or "").strip()[:60] or "Kitchen screen",
        token_hash=hash_secret(token),
        approved_by=approved_by,
    )
    req.status = PairingRequest.Status.APPROVED
    req.device = device
    req.pending_token = token
    req.save(update_fields=["status", "device", "pending_token"])
    return device


def deny(req: PairingRequest):
    PairingRequest.objects.filter(pk=req.pk, status=PairingRequest.Status.PENDING).update(
        status=PairingRequest.Status.DENIED
    )


@transaction.atomic
def claim(device_code: str):
    """The screen's poll. Returns (status, token or None)."""
    req = PairingRequest.objects.select_for_update().filter(device_code_hash=hash_secret(device_code)).first()
    if req is None:
        return "expired", None
    if req.status == PairingRequest.Status.APPROVED:
        token = req.pending_token
        req.status = PairingRequest.Status.CLAIMED
        req.pending_token = ""
        req.save(update_fields=["status", "pending_token"])
        return "approved", token
    if req.status == PairingRequest.Status.DENIED:
        return "denied", None
    if req.status == PairingRequest.Status.CLAIMED or req.is_expired:
        return "expired", None
    return "pending", None


def device_for(request) -> HubDevice | None:
    raw = request.COOKIES.get(COOKIE)
    if not raw:
        return None
    device = (
        HubDevice.objects.select_related("household")
        .filter(token_hash=hash_secret(raw), revoked_at__isnull=True)
        .first()
    )
    if device is not None:
        now = timezone.now()
        if device.last_seen_at is None or now - device.last_seen_at >= LAST_SEEN_RESOLUTION:
            HubDevice.objects.filter(pk=device.pk).update(last_seen_at=now)
    return device


def revoke(device: HubDevice):
    HubDevice.objects.filter(pk=device.pk, revoked_at__isnull=True).update(revoked_at=timezone.now())
