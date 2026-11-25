import datetime as dt

from django.contrib.auth.signals import user_logged_in
from django.core import mail
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.households.invites import accept_by_email
from apps.households.models import HouseholdInvite, HouseholdMember


def avery_row(household):
    return HouseholdMember.objects.create(household=household, display_name="Avery", role="admin", vtodo_assignee_id=3)


def test_admin_invites_an_existing_member_by_email(signed_in, household):
    avery = avery_row(household)
    resp = signed_in.post(reverse("household"), {"op": "invite", "member": avery.pk, "email": "avery@example.com"})
    assert resp.status_code == 302 and "link=" in resp["Location"]
    invite = HouseholdInvite.objects.get()
    assert (invite.member, invite.role, invite.email) == (avery, "admin", "avery@example.com")
    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == ["avery@example.com"]
    assert f"/invite/{invite.token}/" in msg.body
    page = signed_in.get(resp["Location"]).content.decode()
    assert f"/invite/{invite.token}/" in page  # the link to copy too
    assert "Invited avery@example.com, emailed" in page


def test_signing_in_with_the_invited_email_joins(household, adult, django_user_model):
    avery = avery_row(household)
    HouseholdInvite.objects.create(household=household, member=avery, display_name="Avery", email="Avery@Example.com", role="admin")
    user = django_user_model.objects.create_user("averyquinn", email="avery@example.com")
    request = RequestFactory().get("/")
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.contrib.sessions.backends.db import SessionStore

    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    user_logged_in.send(sender=user.__class__, request=request, user=user)
    avery.refresh_from_db()
    assert avery.user == user
    assert HouseholdInvite.objects.get().accepted_by == user
    # Twice is fine.
    assert accept_by_email(user) == []


POCKET_ID = {
    "openid_connect": {"APPS": [{"provider_id": "pocketid", "name": "Pocket ID", "client_id": "x", "secret": "y",
                                 "settings": {"server_url": "https://id.example.test"}}]}
}


def test_the_link_works_for_any_email(client, household, adult, django_user_model, settings):
    settings.SOCIALACCOUNT_PROVIDERS = POCKET_ID
    invite = HouseholdInvite.objects.create(household=household, display_name="Grandma", email="g@example.com", role="member")
    url = reverse("invite", args=[invite.token])
    # Signed out: the sign-in card, coming back here afterwards.
    html = client.get(url).content.decode()
    assert "Join CPU" in html and "next=%2Finvite%2F" in html
    other = django_user_model.objects.create_user("grandma", email="different@example.com")
    client.force_login(other)
    resp = client.get(url)
    assert resp.status_code == 302 and resp["Location"] == reverse("household")
    member = HouseholdMember.objects.get(user=other)
    assert (member.display_name, member.role, member.household) == ("Grandma", "member", household)
    # Used up.
    client.logout()
    assert client.get(url).status_code == 404


def test_expired_invites_dont_work(client, household, django_user_model):
    invite = HouseholdInvite.objects.create(
        household=household, display_name="X", email="x@example.com", role="member",
        expires_at=timezone.now() - dt.timedelta(minutes=1),
    )
    assert client.get(reverse("invite", args=[invite.token])).status_code == 404
    user = django_user_model.objects.create_user("x", email="x@example.com")
    assert accept_by_email(user) == []


def test_only_admins_invite_and_kids_cant_be_invited(client, household, django_user_model):
    member_user = django_user_model.objects.create_user("m")
    HouseholdMember.objects.create(household=household, user=member_user, display_name="M", role="member")
    client.force_login(member_user)
    client.post(reverse("household"), {"op": "invite", "email": "z@example.com", "name": "Z"})
    assert not HouseholdInvite.objects.exists()


def test_kid_role_refused(signed_in, household):
    resp = signed_in.post(reverse("household"), {"op": "invite", "email": "k@example.com", "name": "K", "role": "kid"}, follow=True)
    assert "kids don" in resp.content.decode()
    assert not HouseholdInvite.objects.exists()


def test_new_invite_replaces_the_old_and_revoke(signed_in, household):
    for _ in range(2):
        signed_in.post(reverse("household"), {"op": "invite", "email": "n@example.com", "name": "N", "role": "member"})
    invite = HouseholdInvite.objects.get()
    signed_in.post(reverse("household"), {"op": "revoke", "invite": invite.pk})
    assert not HouseholdInvite.objects.exists()


def test_household_page_and_sign_out(signed_in):
    html = signed_in.get(reverse("household")).content.decode()
    assert "Sign out" in html and "Eloise" in html and "Uses the kitchen screen" in html
    resp = signed_in.post(reverse("logout"))
    assert resp.status_code == 302
    assert signed_in.get("/hub/").status_code == 302  # signed out


def test_photos_page_has_sign_out(signed_in):
    assert 'action="/logout/"' in signed_in.get(reverse("photos:manage")).content.decode()


def test_allauth_pages_use_the_vhub_layout(client, db, settings):
    settings.SOCIALACCOUNT_PROVIDERS = POCKET_ID
    html = client.get("/accounts/oidc/pocketid/login/").content.decode()
    assert "auth-card" in html


def test_accept_locks_without_an_outer_join(household, adult, django_user_model):
    """Postgres refuses FOR UPDATE on the nullable side of an outer join,
    which broke Avery's first sign-in. CI runs this on Postgres."""
    from apps.households.invites import accept

    avery = avery_row(household)
    invite = HouseholdInvite.objects.create(household=household, member=avery, display_name="Avery", email="a@example.com", role="admin")
    user = django_user_model.objects.create_user("averyquinn", email="a@example.com")
    assert accept(invite, user) == avery


def test_a_failed_join_never_stops_sign_in(household, django_user_model, monkeypatch):
    from apps.households import invites

    def boom(user):
        raise RuntimeError("database said no")

    monkeypatch.setattr(invites, "accept_by_email", boom)
    user = django_user_model.objects.create_user("z", email="z@example.com")
    user_logged_in.send(sender=user.__class__, request=None, user=user)  # doesn't raise
