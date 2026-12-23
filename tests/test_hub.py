import datetime as dt

from django.urls import reverse

from apps.households.models import Household
from apps.hub.state import EVERYONE, tiles_for
from apps.sources import Chore
from apps.sources.fixture import FixtureSource


def test_hub_needs_sign_in(client, db):
    resp = client.get("/hub/")
    assert resp.status_code == 302
    assert resp["Location"].startswith("/login/")


def test_signed_in_without_household(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("stranger"))
    resp = client.get("/hub/")
    assert resp.status_code == 403
    assert b"No household yet" in resp.content


def test_home_shows_people_everyone_and_lists(signed_in):
    resp = signed_in.get("/hub/")
    assert resp.status_code == 200
    html = resp.content.decode()
    for name in ("Aaron", "Eloise", "Rosa", "Everyone", "Grocery List", "Costco"):
        assert name in html
    # Rosa has 3 chores today, one already done.
    assert "1 of 3 done" in html


def test_everyone_tile_collects_chores_nobody_here_has(signed_in, household):
    source = FixtureSource.shared()
    today = dt.date.today()
    tiles = tiles_for(household, source.chores(household, today))
    everyone = next(t for t in tiles if t.key == EVERYONE)
    titles = {c.title for c in everyone.chores}
    # Unassigned chores, and Avery's (she isn't a member in this test).
    assert "Water the plants" in titles
    assert "Plan this week's dinners" in titles
    # Not yet due.
    assert "Sweep the porch (deep)" not in titles


def test_day_screen(signed_in, household):
    rosa = household.members.get(display_name="Rosa")
    resp = signed_in.get(reverse("hub:day", args=[rosa.pk]))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Tidy your room" in html
    assert 'data-url="/hub/chores/9004/done"' in html
    # Already done today: shown done, not tappable.
    assert "Put laundry away" in html
    assert 'data-chore="9005"' not in html


def test_day_for_someone_with_nothing(signed_in, household):
    household.members.create(display_name="Guest", role="kid", sort_order=9)
    guest = household.members.get(display_name="Guest")
    resp = signed_in.get(reverse("hub:day", args=[guest.pk]))
    assert resp.status_code == 200
    assert b"Nothing to do today" in resp.content


def test_day_for_another_household_member_404s(signed_in, db):
    other = Household.objects.create(name="Other", slug="other")
    stranger = other.members.create(display_name="Z", role="kid")
    assert signed_in.get(reverse("hub:day", args=[stranger.pk])).status_code == 404


def test_complete_chore(signed_in, household):
    resp = signed_in.post(reverse("hub:complete-chore", args=[9004]))
    assert resp.status_code == 204
    chores = FixtureSource.shared().chores(household, dt.date.today())
    assert next(c for c in chores if c.id == 9004).done


def test_complete_chore_not_due_today_404s(signed_in):
    # Deep sweep is due tomorrow.
    assert signed_in.post(reverse("hub:complete-chore", args=[491])).status_code == 404


def test_complete_chore_needs_post(signed_in):
    assert signed_in.get(reverse("hub:complete-chore", args=[9004])).status_code == 405


def test_list_add_new_and_readd_checked(signed_in):
    list_id = "aaaaaaaa-0000-4000-8000-000000000001"
    url = reverse("hub:add-item", args=[list_id])
    resp = signed_in.post(url, {"text": "  Peanut   butter "})
    assert resp.status_code == 200
    assert "<li>Peanut butter</li>" in resp.content.decode()
    # "eggs" matches the checked "Eggs": unchecked, not duplicated.
    resp = signed_in.post(url, {"text": "eggs"})
    html = resp.content.decode()
    assert "<li>Eggs</li>" in html
    assert "+ Eggs" not in html
    lst = FixtureSource.shared().lists(None, [list_id])[0]
    assert [i.text for i in lst.items].count("Eggs") == 1


def test_list_hidden_lists_are_404(signed_in, household):
    household.lists.create(vjournal_list_id="aaaaaaaa-0000-4000-8000-000000000001", is_hidden=True)
    household.lists.create(vjournal_list_id="aaaaaaaa-0000-4000-8000-000000000002")
    assert signed_in.get(reverse("hub:list", args=["aaaaaaaa-0000-4000-8000-000000000001"])).status_code == 404
    resp = signed_in.get("/hub/")
    assert "Grocery List" not in resp.content.decode()


def test_idle_screen_without_photos(signed_in, daytime):
    resp = signed_in.get(reverse("hub:idle"))
    assert resp.status_code == 200
    assert b"Add photos for the slideshow" in resp.content


def test_subtitle():
    today = dt.date(2026, 11, 25)
    assert Chore(1, "x", None, today, "todo", False, 1).subtitle(today) == "Daily"
    late = Chore(1, "x", None, dt.date(2026, 11, 23), "todo", False, 7)
    assert late.subtitle(today) == "Weekly · since Monday"
    assert Chore(1, "x", None, dt.date(2026, 11, 24), "todo", False, 3).subtitle(today) == "Every 3 days · since yesterday"


def test_seed_cpu(db, django_user_model):
    from django.core.management import call_command

    user = django_user_model.objects.create_user("crowdersoup")
    call_command("seed_cpu", file="apps/households/seed.example.json", admin="crowdersoup")
    call_command("seed_cpu", file="apps/households/seed.example.json", admin="crowdersoup")  # twice is fine
    household = Household.objects.get(slug="cpu")
    assert household.vtodo_workspace_id == 4 and household.vtodo_chore_project_ids == [1]
    assert [m.display_name for m in household.members.all()] == ["Aaron", "Avery", "Eloise", "Rosa"]
    assert household.members.get(display_name="Aaron").user == user
    user.refresh_from_db()
    assert user.is_staff and user.is_superuser
    assert household.lists.count() == 2


def test_login_posts_straight_to_pocket_id(client, db, settings):
    settings.SOCIALACCOUNT_PROVIDERS = {
        "openid_connect": {"APPS": [{"provider_id": "pocketid", "name": "Pocket ID", "client_id": "x", "secret": "y",
                                     "settings": {"server_url": "https://id.example.test"}}]}
    }
    html = client.get("/login/?next=/hub/").content.decode()
    # A POST form (with CSRF), not a link: a GET lands on allauth's unstyled confirm page.
    assert 'method="post" action="/accounts/oidc/pocketid/login/?next=%2Fhub%2F"' in html
    assert "csrfmiddlewaretoken" in html


def test_hub_links_to_the_household_page(signed_in):
    html = signed_in.get("/hub/").content.decode()
    assert 'class="hub-menu" hx-boost="false" href="/household/"' in html


def test_screens_share_a_short_read_cache(signed_in, household):
    """Home -> a person -> Home asks vTodo and vJournal once, not every tap."""
    from unittest import mock

    with mock.patch.object(FixtureSource, "chores", autospec=True, side_effect=FixtureSource.chores) as chores, \
            mock.patch.object(FixtureSource, "lists", autospec=True, side_effect=FixtureSource.lists) as lists:
        signed_in.get("/hub/")
        signed_in.get(reverse("hub:day-everyone"))
        signed_in.get("/hub/")
    assert chores.call_count == 1
    assert lists.call_count == 1


def test_a_chore_done_reads_fresh_after(signed_in, household):
    signed_in.get("/hub/")
    assert signed_in.post(reverse("hub:complete-chore", args=[9004])).status_code == 204
    html = signed_in.get("/hub/").content.decode()
    # Rosa's chore 9004 is done now: the page didn't come from the cache.
    assert "2 of 3 done" in html


def test_an_added_item_shows_straight_away(signed_in, household):
    list_id = "aaaaaaaa-0000-4000-8000-000000000001"
    signed_in.get("/hub/")
    resp = signed_in.post(reverse("hub:add-item", args=[list_id]), {"text": "Pickles"})
    assert "Pickles" in resp.content.decode()
    assert "Pickles" in signed_in.get("/hub/").content.decode()


def test_hub_screens_are_boosted_but_not_the_phone_pages(signed_in):
    html = signed_in.get("/hub/").content.decode()
    assert '<div class="hub" hx-boost="true"' in html
    assert 'class="hub-menu" hx-boost="false"' in html
    # The 5-minute refresh's attributes stay on #main; hx-boost still reaches the tiles.
    assert 'hx-disinherit="hx-get hx-trigger hx-select hx-target hx-swap"' in html
