"""Where the hub's chores and lists come from.

`get_source()` returns the configured source (settings.HUB_SOURCE):

- "fixture": apps/sources/fixtures/cpu.json, with writes kept in memory and
  logged. For development, tests, and until a household is wired up.
- "live": chores from vTodo's API (VTODO_API_TOKEN). Lists still come from the
  fixture: vJournal has no API vHub can write lists through yet (its list
  edits go through MCP or a browser session).

Views only use the dataclasses and the Source methods below.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from django.conf import settings


@dataclass
class Chore:
    id: int
    title: str
    assignee_id: int | None
    due_date: dt.date | None
    status: str
    done: bool
    recurrence_days: int | None = None
    recurrence_from: str = ""

    def subtitle(self, today: dt.date) -> str:
        """Daily / Weekly / Every N days, then when it was due."""
        parts = []
        if self.recurrence_days == 1:
            parts.append("Daily")
        elif self.recurrence_days == 7:
            parts.append("Weekly")
        elif self.recurrence_days:
            parts.append(f"Every {self.recurrence_days} days")
        if self.due_date and not self.done:
            late = (today - self.due_date).days
            if late == 1:
                parts.append("since yesterday")
            elif late > 1:
                parts.append(f"since {self.due_date:%A}")
        return " · ".join(parts)


@dataclass
class ListItem:
    id: str
    text: str
    checked: bool


@dataclass
class HubList:
    id: str
    title: str
    items: list[ListItem] = field(default_factory=list)

    @property
    def open_items(self):
        return [i for i in self.items if not i.checked]

    @property
    def checked_items(self):
        return [i for i in self.items if i.checked]


class SourceError(Exception):
    """vTodo or vJournal couldn't be read or written."""


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def get_source():
    from .fixture import FixtureSource
    from .live import LiveSource

    if settings.HUB_SOURCE == "live":
        return LiveSource(settings.VTODO_API_URL, settings.VTODO_API_TOKEN)
    return FixtureSource.shared()
