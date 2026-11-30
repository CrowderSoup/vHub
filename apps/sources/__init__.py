"""Where the hub's chores and lists come from.

`get_source()` returns the configured source (settings.HUB_SOURCE):

- "fixture": apps/sources/fixtures/cpu.json, with writes kept in memory and
  logged. For development, tests, and until a household is wired up.
- "live": chores from vTodo's API (VTODO_API_TOKEN).

Lists come from vJournal's lists API whenever VJOURNAL_API_TOKEN is set (a
vJournal agent's token), in either mode; without it, from the fixture.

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


def fetch_all(fn, items) -> list:
    """fn(item) for each item, at the same time: each is a round trip to
    another server, so three lists take as long as the slowest, not the sum."""
    items = list(items)
    if len(items) <= 1:
        return [fn(i) for i in items]
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        return list(pool.map(fn, items))


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


class _Combined:
    """Chores from one source, lists from another."""

    def __init__(self, chores, lists):
        self._chores = chores
        self._lists = lists

    def done_status(self, household):
        return self._chores.done_status(household)

    def chores(self, household, today):
        return self._chores.chores(household, today)

    def complete_chore(self, household, task_id):
        return self._chores.complete_chore(household, task_id)

    def upcoming_chores(self, household, today, until):
        return self._chores.upcoming_chores(household, today, until)

    def lists(self, household, list_ids=None):
        return self._lists.lists(household, list_ids)

    def list_index(self, household):
        return self._lists.list_index(household)

    # vTodo's catalog, for the Hub settings page.
    def workspaces(self):
        return self._chores.workspaces()

    def projects(self, workspace_id):
        return self._chores.projects(workspace_id)

    def assignees(self, workspace_id):
        return self._chores.assignees(workspace_id)

    def add_to_list(self, household, list_id, text):
        return self._lists.add_to_list(household, list_id, text)


# One client per upstream for the life of the process, so its requests.Session
# keeps connections (and TLS) open between page loads instead of opening new
# ones every time. Keyed by the settings, so a test's override gets its own.
_clients: dict[tuple, object] = {}


def _client(kind, url, token):
    key = (kind, url, token)
    client = _clients.get(key)
    if client is None:
        from .live import LiveSource
        from .vjournal import VJournalLists

        client = _clients[key] = (LiveSource if kind == "vtodo" else VJournalLists)(url, token)
    return client


def get_source():
    from .fixture import FixtureSource

    fixture = FixtureSource.shared()
    chores = (
        _client("vtodo", settings.VTODO_API_URL, settings.VTODO_API_TOKEN) if settings.HUB_SOURCE == "live" else fixture
    )
    lists = (
        _client("vjournal", settings.VJOURNAL_API_URL, settings.VJOURNAL_API_TOKEN)
        if settings.VJOURNAL_API_TOKEN
        else fixture
    )
    return _Combined(chores, lists)
