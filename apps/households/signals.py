from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver


@receiver(user_logged_in)
def join_invited_households(sender, request, user, **kwargs):
    from .invites import accept_by_email

    joined = accept_by_email(user)
    if joined and request is not None:
        from django.contrib import messages

        names = ", ".join(sorted({m.household.name for m in joined}))
        messages.success(request, f"Welcome to {names}!")
