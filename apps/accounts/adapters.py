"""Pocket ID sign-in. Pocket ID only lets in people created there, so any
of them may sign in; what they see depends on their household membership."""

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.utils.http import url_has_allowed_host_and_scheme


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False

    def is_safe_url(self, url):
        return bool(url) and url_has_allowed_host_and_scheme(url, allowed_hosts=None)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return True

    def populate_user(self, request, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        claims = _claims(sociallogin.account.extra_data)
        username = (claims.get("preferred_username") or "").strip()[:150]
        user.username = username or f"pocketid-{sociallogin.account.uid}"[:150]
        _apply_profile(user, claims)
        return user

    def pre_social_login(self, request, sociallogin):
        if sociallogin.is_existing:
            user = sociallogin.user
            if _apply_profile(user, _claims(sociallogin.account.extra_data)):
                user.save(update_fields=["email", "first_name", "last_name"])


def _claims(extra_data):
    extra = extra_data or {}
    return extra.get("userinfo") or extra


def _apply_profile(user, claims) -> bool:
    changed = False
    for field, key in (("email", "email"), ("first_name", "given_name"), ("last_name", "family_name")):
        value = (claims.get(key) or "").strip()[:150]
        if value and getattr(user, field) != value:
            setattr(user, field, value)
            changed = True
    return changed
