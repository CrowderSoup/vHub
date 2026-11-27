from unittest import mock

import pytest
from django.urls import reverse

from apps.households.models import HouseholdList, HouseholdMember
from apps.hub import weather as weather_mod

GROCERY = "aaaaaaaa-0000-4000-8000-000000000001"
COSTCO = "aaaaaaaa-0000-4000-8000-000000000002"
URL = "/household/settings/"


def test_only_admins_see_hub_settings(client, household, django_user_model):
    user = django_user_model.objects.create_user("avery")
    HouseholdMember.objects.create(household=household, user=user, display_name="Avery", role="member")
    client.force_login(user)
    assert client.get(URL).status_code == 404


def test_settings_page_shows_vtodo_and_vjournal_choices(signed_in):
    page = signed_in.get(URL).content.decode()
    assert '<option value="4" selected>CPU</option>' in page
    assert 'name="projects" value="1" checked' in page
    assert ">CrowderSoup</option>" in page  # a vTodo person to map to
    assert "Grocery List" in page and "Costco" in page


def test_saving_chore_projects(signed_in, household):
    resp = signed_in.post(URL, {"op": "save_chores", "workspace": 4, "projects": [1]})
    assert resp.status_code == 302
    household.refresh_from_db()
    assert (household.vtodo_workspace_id, household.vtodo_chore_project_ids) == (4, [1])


@pytest.mark.parametrize(
    "data",
    [
        {"workspace": 4},  # no projects would mean every task
        {"workspace": 4, "projects": [77]},  # not a project vHub can see
        {"workspace": 99, "projects": [1]},  # not a workspace vHub can see
    ],
)
def test_bad_chore_settings_are_refused(signed_in, household, data):
    signed_in.post(URL, {"op": "save_chores", **data})
    household.refresh_from_db()
    assert (household.vtodo_workspace_id, household.vtodo_chore_project_ids) == (4, [1])


def test_saving_people_renames_recolours_remaps_and_reorders(signed_in, household):
    aaron, eloise, rosa = household.members.all()
    signed_in.post(
        URL,
        {
            "op": "save_people",
            "member": [rosa.pk, aaron.pk, eloise.pk],
            f"m{rosa.pk}-name": "Rosa Jean",
            f"m{rosa.pk}-color": "#2f6fb5",
            f"m{rosa.pk}-assignee": "3",
            f"m{aaron.pk}-name": "Aaron",
            f"m{aaron.pk}-color": "not a colour",
            f"m{aaron.pk}-assignee": "1",
            f"m{eloise.pk}-name": "Eloise",
            f"m{eloise.pk}-assignee": "",
        },
    )
    rosa.refresh_from_db()
    aaron.refresh_from_db()
    eloise.refresh_from_db()
    assert (rosa.display_name, rosa.color, rosa.vtodo_assignee_id, rosa.sort_order) == ("Rosa Jean", "#2F6FB5", 3, 0)
    assert aaron.color == "#0F766E" and aaron.sort_order == 1
    assert eloise.vtodo_assignee_id is None


def test_adding_and_removing_someone(signed_in, household, adult):
    signed_in.post(URL, {"op": "add_member", "name": "Grandma", "role": "kid"})
    grandma = household.members.get(display_name="Grandma")
    assert grandma.role == "kid" and grandma.sort_order == 4
    signed_in.post(URL, {"op": "remove_member", "member": grandma.pk})
    assert not household.members.filter(display_name="Grandma").exists()
    # Not yourself.
    me = household.members.get(user=adult)
    signed_in.post(URL, {"op": "remove_member", "member": me.pk})
    assert household.members.filter(pk=me.pk).exists()


def test_lists_order_names_and_hiding(signed_in, household):
    signed_in.post(
        URL,
        {"op": "save_lists", "list": [COSTCO, GROCERY], "shown": [COSTCO, GROCERY], f"l{GROCERY}-name": "Grocery"},
    )
    rows = list(household.lists.all())
    assert [(str(r.vjournal_list_id), r.title_override, r.is_hidden) for r in rows] == [
        (COSTCO, "", False),
        (GROCERY, "Grocery", False),
    ]
    home = signed_in.get(reverse("hub:home")).content.decode()
    assert home.index("Costco") < home.index("Grocery")

    # Hiding every list leaves none on the hub (not all of them).
    signed_in.post(URL, {"op": "save_lists", "list": [COSTCO, GROCERY]})
    assert household.lists.filter(is_hidden=False).count() == 0
    assert 'class="list-card"' not in signed_in.get(reverse("hub:home")).content.decode()


def test_lists_vhub_cant_open_arent_added(signed_in, household):
    other = "11111111-1111-1111-1111-111111111111"
    signed_in.post(URL, {"op": "save_lists", "list": [other], "shown": [other]})
    assert not HouseholdList.objects.exists()


def _response(json):
    resp = mock.Mock()
    resp.json.return_value = json
    resp.raise_for_status.return_value = None
    return resp


def test_finding_and_setting_the_weather_place(signed_in, household):
    found = {"results": [{"name": "Denver", "admin1": "Colorado", "country_code": "US",
                          "latitude": 39.74, "longitude": -104.99, "timezone": "America/Denver"}]}
    with mock.patch.object(weather_mod.requests, "get", return_value=_response(found)):
        signed_in.post(URL, {"op": "find_place", "place": "Denver"})
    page = signed_in.get(URL).content.decode()
    assert "Denver, Colorado, US" in page
    signed_in.post(URL, {"op": "set_place", "latitude": "39.74", "longitude": "-104.99", "label": "Denver, Colorado, US"})
    household.refresh_from_db()
    assert (household.latitude, household.longitude, household.place_name) == (39.74, -104.99, "Denver, Colorado, US")


FORECAST = {
    "current": {"temperature_2m": 41.4, "weather_code": 2, "is_day": 1},
    "daily": {"temperature_2m_max": [48.6], "temperature_2m_min": [22.1], "weather_code": [2]},
}


def test_weather_shows_in_the_hub_bar_and_is_cached(signed_in, household):
    household.latitude, household.longitude = 39.74, -104.99
    household.save()
    with mock.patch.object(weather_mod.requests, "get", return_value=_response(FORECAST)) as get:
        page = signed_in.get(reverse("hub:home")).content.decode()
        signed_in.get(reverse("hub:home"))
    assert get.call_count == 1
    assert get.call_args.kwargs["params"]["temperature_unit"] == "fahrenheit"
    assert "41°" in page and "H 49° L 22°" in page and "Partly cloudy" in page


def test_weather_failure_doesnt_break_the_hub(signed_in, household):
    household.latitude, household.longitude = 39.74, -104.99
    household.save()
    with mock.patch.object(weather_mod.requests, "get", side_effect=weather_mod.requests.ConnectionError("down")) as get:
        assert signed_in.get(reverse("hub:home")).status_code == 200
        signed_in.get(reverse("hub:home"))
    assert get.call_count == 1  # the failure is remembered for a while
    assert "hub-weather" not in signed_in.get(reverse("hub:home")).content.decode()


def test_no_place_no_weather(signed_in):
    with mock.patch.object(weather_mod.requests, "get") as get:
        page = signed_in.get(reverse("hub:home")).content.decode()
    get.assert_not_called()
    assert "hub-weather" not in page


def test_root_sends_people_to_photos_and_screens_to_the_hub(client, signed_in):
    assert signed_in.get("/")["Location"] == reverse("photos:manage")
    signed_in.logout()
    assert client.get("/")["Location"] == reverse("hub:home")
    assert client.get("/", HTTP_USER_AGENT="Mozilla vHubShell/0.2")["Location"] == reverse("hub:home")


def test_pages_link_the_web_manifest(signed_in):
    page = signed_in.get(reverse("photos:manage")).content.decode()
    assert "manifest.webmanifest" in page and "apple-touch-icon" in page


def test_weather_shows_on_the_idle_screen_apart_from_the_date(signed_in, household):
    # Its own element: idle.js rewrites the date line every 10 s, which used to wipe it.
    household.latitude, household.longitude = 39.74, -104.99
    household.save()
    with mock.patch.object(weather_mod.requests, "get", return_value=_response(FORECAST)):
        page = signed_in.get(reverse("hub:idle")).content.decode()
    weather = page.split('class="idle-weather"', 1)[1]
    assert "41°" in weather and "H 49° L 22°" in weather
    date_line = page.split("data-date>", 1)[1].split("</div>", 1)[0]
    assert "°" not in date_line


def test_clear_nights_show_the_moon_at_its_phase():
    import datetime as dt

    def at(day):
        return dt.datetime.fromisoformat(f"{day}T12:00+00:00")

    # Full 2026-11-24, last quarter 12-01, new 12-09, first quarter 12-17.
    assert weather_mod.moon_phase(at("2026-11-24")) == "🌕"
    assert weather_mod.moon_phase(at("2026-12-01")) == "🌗"
    assert weather_mod.moon_phase(at("2026-12-09")) == "🌑"
    assert weather_mod.moon_phase(at("2026-12-17")) == "🌓"
    # South of the equator the lit side is on the other side.
    assert weather_mod.moon_phase(at("2026-12-01"), latitude=-33.9) == "🌓"
    with mock.patch.object(weather_mod, "moon_phase", return_value="🌒"):
        assert weather_mod.describe(0, is_day=False) == ("🌒", "Clear")
        assert weather_mod.describe(2, is_day=False) == ("🌒", "Partly cloudy")
        assert weather_mod.describe(0, is_day=True) == ("☀️", "Clear")
        assert weather_mod.describe(3, is_day=False) == ("☁️", "Cloudy")
