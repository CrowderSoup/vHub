"""The fixture source: cpu.json, with writes kept in this process's memory.

Each uvicorn worker has its own copy, so in development run one worker.
Every write is logged, which is how Phase 0 shows what it would send.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import threading
from pathlib import Path

from . import Chore, HubList, ListItem, SourceError, normalize

log = logging.getLogger(__name__)

FIXTURE = Path(__file__).parent / "fixtures" / "cpu.json"


class FixtureSource:
    _shared = None
    _shared_lock = threading.Lock()

    def __init__(self, data: dict, today: dt.date | None = None):
        self._lock = threading.Lock()
        self._today = today or dt.date.today()
        self._statuses = data["statuses"]
        self._workspace_id = data.get("workspace_id", 4)
        self._assignees = data.get("assignees", [])
        self._tasks = {}
        for raw in data["tasks"]:
            task = dict(raw)
            # Due dates are relative to the day asked about (chores(today)), not
            # to the server's date: under TIME_ZONE=UTC the process date runs
            # ahead of the household's in the evening.
            task["due_offset"] = task.get("due_offset", 0)
            self._tasks[task["id"]] = task
        self._lists = {
            raw["id"]: HubList(raw["id"], raw["title"], [ListItem(**item) for item in raw["items"]])
            for raw in data["lists"]
        }

    @classmethod
    def load(cls, today=None):
        return cls(json.loads(FIXTURE.read_text()), today=today)

    @classmethod
    def shared(cls):
        with cls._shared_lock:
            if cls._shared is None:
                cls._shared = cls.load()
            return cls._shared

    @classmethod
    def reset(cls):
        with cls._shared_lock:
            cls._shared = None

    # Chores

    def _done_slugs(self):
        return {s["slug"] for s in self._statuses if s["is_done"]}

    def done_status(self, household) -> str:
        return next(s["slug"] for s in self._statuses if s["is_done"])

    def chores(self, household, today: dt.date) -> list[Chore]:
        projects = set(household.vtodo_chore_project_ids or [])
        done = self._done_slugs()
        out = []
        with self._lock:
            for t in self._tasks.values():
                t["due_date"] = today + dt.timedelta(days=t["due_offset"])
                if projects and t["project"] not in projects:
                    continue
                is_done = t["status"] in done
                if is_done and not t.get("completed_today"):
                    continue
                if not is_done and (t["due_date"] is None or t["due_date"] > today):
                    continue
                out.append(
                    Chore(
                        id=t["id"],
                        title=t["title"],
                        assignee_id=t["assignee"],
                        due_date=t["due_date"],
                        status=t["status"],
                        done=is_done,
                        recurrence_days=t.get("recurrence_days"),
                        recurrence_from=t.get("recurrence_from", ""),
                    )
                )
        return sorted(out, key=lambda c: (c.done, c.due_date or today, c.id))

    def upcoming_chores(self, household, today: dt.date, until: dt.date) -> list[Chore]:
        projects = set(household.vtodo_chore_project_ids or [])
        done = self._done_slugs()
        out = []
        with self._lock:
            for t in self._tasks.values():
                if projects and t["project"] not in projects or t["status"] in done:
                    continue
                due = today + dt.timedelta(days=t["due_offset"])
                if today < due <= until:
                    out.append(
                        Chore(
                            id=t["id"], title=t["title"], assignee_id=t["assignee"], due_date=due, status=t["status"],
                            done=False, recurrence_days=t.get("recurrence_days"), recurrence_from=t.get("recurrence_from", ""),
                        )
                    )
        return sorted(out, key=lambda c: (c.due_date, c.id))

    def complete_chore(self, household, task_id: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise SourceError(f"no task {task_id}")
            log.info("fixture: vTodo PATCH task %s status=%s", task_id, self.done_status(household))
            task["status"] = self.done_status(household)
            task["completed_today"] = True

    # What the Hub settings page offers (vTodo's workspaces, projects,
    # people; vJournal's lists).

    def workspaces(self) -> list[dict]:
        return [{"id": self._workspace_id, "name": "CPU"}]

    def projects(self, workspace_id: int) -> list[dict]:
        if workspace_id != self._workspace_id:
            return []
        ids = sorted({t["project"] for t in self._tasks.values() if t.get("project")})
        names = {1: "Chores"}
        return [{"id": i, "name": names.get(i, f"Project {i}"), "color": ""} for i in ids]

    def assignees(self, workspace_id: int) -> list[dict]:
        return [dict(a) for a in self._assignees] if workspace_id == self._workspace_id else []

    def list_index(self, household) -> list[dict]:
        with self._lock:
            return [{"id": lst.id, "title": lst.title, "owner": ""} for lst in self._lists.values()]

    # Lists

    def lists(self, household, list_ids=None) -> list[HubList]:
        with self._lock:
            if list_ids is None:
                return [self._copy(lst) for lst in self._lists.values()]
            return [self._copy(self._lists[str(i)]) for i in list_ids if str(i) in self._lists]

    def add_to_list(self, household, list_id: str, text: str) -> ListItem:
        """Unchecks a checked item with the same text, or adds a new one.
        Never checks off or removes anything."""
        text = " ".join(text.split())
        if not text:
            raise SourceError("empty item")
        with self._lock:
            lst = self._lists.get(str(list_id))
            if lst is None:
                raise SourceError(f"no list {list_id}")
            key = normalize(text)
            for item in lst.items:
                if normalize(item.text) == key:
                    if item.checked:
                        log.info("fixture: vJournal uncheck_item list=%s item=%s", list_id, item.id)
                        item.checked = False
                    return ListItem(item.id, item.text, item.checked)
            item = ListItem(secrets.token_hex(3), text, False)
            log.info("fixture: vJournal add_items list=%s text=%r", list_id, text)
            lst.items.append(item)
            return ListItem(item.id, item.text, item.checked)

    @staticmethod
    def _copy(lst: HubList) -> HubList:
        return HubList(lst.id, lst.title, [ListItem(i.id, i.text, i.checked) for i in lst.items])
