"""What the hub screens show, worked out from a source and a household."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from django.utils import timezone

from apps.households.models import Household, HouseholdMember
from apps.sources import Chore, HubList


@dataclass
class Tile:
    """One person (or Everyone) and today's chores."""

    key: str
    name: str
    initial: str
    color: str
    chores: list[Chore] = field(default_factory=list)
    member: HouseholdMember | None = None

    @property
    def done_count(self):
        return sum(1 for c in self.chores if c.done)

    @property
    def total(self):
        return len(self.chores)

    @property
    def all_done(self):
        return self.total > 0 and self.done_count == self.total

    @property
    def next_chore(self):
        return next((c for c in self.chores if not c.done), None)

    @property
    def percent(self):
        return round(100 * self.done_count / self.total) if self.total else 0


EVERYONE = "everyone"


def today_for(household: Household) -> dt.date:
    return timezone.now().astimezone(household.tz).date()


def tiles_for(household: Household, chores: list[Chore]) -> list[Tile]:
    """A tile per member, in their order, then Everyone for chores nobody in
    the household has (unassigned, or assigned to someone outside it)."""
    members = list(household.members.all())
    tiles = []
    claimed = set()
    for m in members:
        mine = [c for c in chores if m.vtodo_assignee_id and c.assignee_id == m.vtodo_assignee_id]
        claimed.update(c.id for c in mine)
        tiles.append(Tile(str(m.pk), m.display_name, m.initial, m.color, mine, m))
    rest = [c for c in chores if c.id not in claimed]
    if rest:
        tiles.append(Tile(EVERYONE, "Everyone", "★", "#6E7A86", rest))
    return tiles


def visible_lists(household: Household, source) -> list[HubList]:
    if not household.lists.exists():
        # Nothing configured yet: show whatever the source has.
        return source.lists(household)
    rows = list(household.lists.filter(is_hidden=False))
    if not rows:
        return []
    lists = {lst.id: lst for lst in source.lists(household, [str(r.vjournal_list_id) for r in rows])}
    out = []
    for row in rows:
        lst = lists.get(str(row.vjournal_list_id))
        if lst is not None:
            if row.title_override:
                lst.title = row.title_override
            out.append(lst)
    return out


@dataclass
class WeekChore:
    chore: Chore
    name: str
    initial: str
    color: str


@dataclass
class WeekDay:
    date: dt.date
    events: list
    chores: list[WeekChore]
    is_today: bool
    is_past: bool

    MAX_ROWS = 6  # what fits in a cell on the kitchen screen

    @property
    def shown_events(self):
        return self.events[: self.MAX_ROWS]

    @property
    def shown_chores(self):
        return self.chores[: max(0, self.MAX_ROWS - len(self.shown_events))]

    @property
    def more(self):
        return len(self.events) + len(self.chores) - len(self.shown_events) - len(self.shown_chores)


@dataclass
class PeekRow:
    days: str  # "Mon", "Mon, Wed" or "Mon–Fri"
    event: object


def _days_label(dates: list[dt.date]) -> str:
    """Weekday names; three or more days in a row become a range."""
    dates = sorted(set(dates))
    if len(dates) >= 3 and (dates[-1] - dates[0]).days == len(dates) - 1:
        return f"{dates[0]:%a}–{dates[-1]:%a}"
    return ", ".join(f"{d:%a}" for d in dates)


def peek_rows(peek) -> list[PeekRow]:
    """The week after's events with repeats (same title) folded into one row."""
    order, dates, first = [], {}, {}
    for date, e in peek:
        key = (e.title, e.all_day, None if e.all_day else e.start.time())
        if key not in dates:
            order.append(key)
            dates[key], first[key] = [], e
        dates[key].append(date)
    return [PeekRow(_days_label(dates[k]), first[k]) for k in order]


@dataclass
class Week:
    monday: dt.date
    offset: int
    days: list[WeekDay]
    peek: list  # (date, Event) for the week after, all-day first
    has_calendars: bool
    calendar_errors: int
    chores_error: str = ""

    PEEK_ROWS = 5

    @property
    def peek_shown(self):
        return peek_rows(self.peek)[: self.PEEK_ROWS]

    @property
    def peek_more(self):
        return max(0, len(peek_rows(self.peek)) - self.PEEK_ROWS)


def week_for(household: Household, source, today: dt.date, offset: int = 0, now=None) -> Week:
    """Mon-Sun of this week (offset 0) or a later one, each day's events and
    the chores due that day (overdue ones on today), plus the week after's
    events for the peek cell."""
    from apps.calendars.agenda import agenda_for
    from apps.sources import SourceError

    monday = today - dt.timedelta(days=today.weekday()) + dt.timedelta(weeks=offset)
    sunday = monday + dt.timedelta(days=6)
    agenda = agenda_for(household, now=now, days=14, start_date=monday)

    members = {m.vtodo_assignee_id: m for m in household.members.all() if m.vtodo_assignee_id}

    def tag(chore):
        m = members.get(chore.assignee_id)
        if m is None:
            return WeekChore(chore, "Everyone", "★", "#6E7A86")
        return WeekChore(chore, m.display_name, m.initial, m.color)

    by_date: dict[dt.date, list[WeekChore]] = {}
    chores_error = ""
    if sunday >= today:
        try:
            if monday <= today:
                for c in source.chores(household, today):
                    if not c.done:
                        by_date.setdefault(today, []).append(tag(c))
            for c in source.upcoming_chores(household, today, sunday):
                if c.due_date >= monday:
                    by_date.setdefault(c.due_date, []).append(tag(c))
        except SourceError:
            chores_error = "Couldn't reach vTodo, so chores aren't shown."

    days = [
        WeekDay(d.date, d.events, by_date.get(d.date, []), d.is_today, d.is_past)
        for d in agenda.days[:7]
    ]
    peek = [(d.date, e) for d in agenda.days[7:] for e in d.events]
    return Week(monday, offset, days, peek, agenda.has_sources, agenda.errors, chores_error)
