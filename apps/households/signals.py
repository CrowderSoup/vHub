import logging

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver


log = logging.getLogger(__name__)


@receiver(user_logged_in)
def join_invited_households(sender, request, user, **kwargs):
    """Join any household this person's email was invited to. A failure here
    is reported but never stops the sign-in itself."""
    from .invites import accept_by_email

    try:
        joined = accept_by_email(user)
    except Exception:
        log.exception("joining invited households failed for user %s", user.pk)
        return
    if joined and request is not None:
        from django.contrib import messages

        names = ", ".join(sorted({m.household.name for m in joined}))
        messages.success(request, f"Welcome to {names}!")
