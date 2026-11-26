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
