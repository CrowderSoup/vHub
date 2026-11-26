import datetime as dt
from unittest import mock

from django.urls import reverse

from apps.calendars.models import CalendarSource
from apps.hub.state import week_for
from apps.sources.fixture import FixtureSource

WED = dt.date(2026, 11, 25)
ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:a
DTSTART;VALUE=DATE:20261126
DTEND;VALUE=DATE:20261127
SUMMARY:Thanksgiving
END:VEVENT
BEGIN:VEVENT
UID:b
DTSTART:20261124T160000Z
DTEND:20261124T170000Z
SUMMARY:Dentist
END:VEVENT
BEGIN:VEVENT
UID:c
DTSTART:20261201T010000Z
DTEND:20261201T020000Z
SUMMARY:Piano
END:VEVENT
END:VCALENDAR
"""


def _week(household, offset=0):
    CalendarSource.objects.create(household=household, name="Family", url="https://example.com/a.ics")
    now = dt.datetime(2026, 11, 25, 12, tzinfo=household.tz)
    with mock.patch("apps.calendars.agenda.fetch_url", return_value=ICS):
        return week_for(household, FixtureSource.load(today=WED), WED, offset, now=now)


def test_week_runs_monday_to_sunday_with_events_on_their_days(household, adult):
    w = _week(household)
    assert [d.date for d in w.days] == [dt.date(2026, 11, 23) + dt.timedelta(days=i) for i in range(7)]
    by_day = {d.date.strftime("%a"): d for d in w.days}
    assert [e.title for e in by_day["Thu"].events] == ["Thanksgiving"]
    assert [e.title for e in by_day["Tue"].events] == ["Dentist"] and by_day["Tue"].is_past
    assert by_day["Wed"].is_today
    # Piano is Monday evening Denver time (01:00 UTC Tuesday): next week's peek.
    assert [(d, e.title) for d, e in w.peek] == [(dt.date(2026, 11, 30), "Piano")]


def test_chores_land_on_their_due_day_and_overdue_on_today(household, adult):
    w = _week(household)
    by_day = {d.date.strftime("%a"): d for d in w.days}
    today_titles = [wc.chore.title for wc in by_day["Wed"].chores]
    assert "Sweep the porch (quick)" in today_titles  # overdue
    assert "Put laundry away" not in today_titles  # done today
    sat = [wc for wc in by_day["Sat"].chores]
    assert [(wc.chore.title, wc.name) for wc in sat] == [("Take out recycling", "Eloise")]
    assert by_day["Mon"].chores == [] and by_day["Tue"].chores == []


def test_next_week_has_no_overdue_chores(household, adult):
    w = _week(household, offset=1)
    assert w.days[0].date == dt.date(2026, 11, 30)
    all_chores = [wc.chore.title for d in w.days for wc in d.chores]
    assert "Sweep the porch (quick)" not in all_chores
    assert all_chores == ["Vacuum the car"]  # due in 5 days: Monday Nov 30


def test_a_full_day_shows_six_rows_and_counts_the_rest(household, adult):
    day = next(d for d in _week(household).days if d.is_today)
    shown = len(day.shown_events) + len(day.shown_chores)
    assert shown == min(6, len(day.events) + len(day.chores))
    assert day.more == len(day.events) + len(day.chores) - shown


def test_week_page_and_home_link(signed_in):
    page = signed_in.get(reverse("hub:week")).content.decode()
    assert "This week" in page and "Today" in page
    assert "Next week" in signed_in.get(reverse("hub:week") + "?w=1").content.decode()
    assert signed_in.get(reverse("hub:week") + "?w=junk").status_code == 200
    assert reverse("hub:week") in signed_in.get(reverse("hub:home")).content.decode()


def test_peek_folds_repeats_into_day_ranges():
    from apps.calendars.agenda import Event
    from apps.hub.state import peek_rows

    tz = dt.timezone.utc
    mon = dt.date(2026, 11, 30)

    def ev(title, day, all_day=True):
        start = dt.datetime.combine(mon + dt.timedelta(days=day), dt.time(9), tz)
        return (start.date(), Event(title, start, start, all_day, "#000", ""))

    peek = [ev("Kids", d) for d in range(5)] + [ev("Piano", 0, False), ev("Piano", 2, False), ev("Dentist", 3, False)]
    assert [(r.days, r.event.title) for r in peek_rows(peek)] == [
        ("Mon–Fri", "Kids"), ("Mon, Wed", "Piano"), ("Thu", "Dentist"),
    ]
