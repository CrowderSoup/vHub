"""The live source: chores from vTodo's REST API, lists from the fixture.

vTodo authenticates with `Authorization: Token <key>` (a Settings → API
token; ideally an agent's, so the hub's changes show as the hub's) and picks
the workspace from X-Workspace-Id.
"""

from __future__ import annotations

import datetime as dt
import logging

import requests

from . import Chore, SourceError
from .fixture import FixtureSource

log = logging.getLogger(__name__)


class LiveSource:
    def __init__(self, base_url: str, token: str, timeout: float = 5):
        if not token:
            raise SourceError("HUB_SOURCE is live but VTODO_API_TOKEN is empty")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Token {token}"
        self.session.headers["Accept"] = "application/json"
        self._lists = FixtureSource.shared()
        self._done_slug = None

    def _call(self, method, path, household, **kwargs):
        if not household.vtodo_workspace_id:
            raise SourceError(f"{household} has no vTodo workspace")
        headers = {"X-Workspace-Id": str(household.vtodo_workspace_id)}
        try:
            resp = self.session.request(
                method, f"{self.base_url}/api/v1/{path}", headers=headers, timeout=self.timeout, **kwargs
            )
        except requests.RequestException as exc:
            raise SourceError(f"vTodo unreachable: {exc}") from exc
        if resp.status_code >= 400:
            raise SourceError(f"vTodo {method} {path}: {resp.status_code} {resp.text[:200]}")
        return resp.json() if resp.content else None

    def _results(self, data):
        # The API isn't paginated today; accept a page envelope if it ever is.
        return data["results"] if isinstance(data, dict) and "results" in data else data

    def done_status(self, household) -> str:
        if self._done_slug is None:
            statuses = self._results(self._call("GET", "statuses/", household))
            self._done_slug = next((s["slug"] for s in statuses if s["is_done"]), "done")
        return self._done_slug

    def chores(self, household, today: dt.date) -> list[Chore]:
        done_slug = self.done_status(household)
        tz = household.tz
        projects = household.vtodo_chore_project_ids or [None]
        out = []
        for project in projects:
            params = {"project": project} if project is not None else {}
            for t in self._results(self._call("GET", "tasks/", household, params=params)):
                if t.get("is_archived"):
                    continue
                due = dt.date.fromisoformat(t["due_date"]) if t.get("due_date") else None
                is_done = t["status"] == done_slug
                if is_done:
                    completed = t.get("completed_at")
                    if not completed:
                        continue
                    completed_at = dt.datetime.fromisoformat(completed.replace("Z", "+00:00"))
                    if completed_at.astimezone(tz).date() != today:
                        continue
                elif due is None or due > today:
                    continue
                out.append(
                    Chore(
                        id=t["id"],
                        title=t["title"],
                        assignee_id=t.get("assignee"),
                        due_date=due,
                        status=t["status"],
                        done=is_done,
                        recurrence_days=t.get("recurrence_days"),
                        recurrence_from=t.get("recurrence_from") or "",
                    )
                )
        return sorted(out, key=lambda c: (c.done, c.due_date or today, c.id))

    def complete_chore(self, household, task_id: int) -> None:
        self._call("PATCH", f"tasks/{task_id}/", household, json={"status": self.done_status(household)})
        log.info("vTodo: task %s done", task_id)

    def lists(self, household, list_ids=None):
        return self._lists.lists(household, list_ids)

    def add_to_list(self, household, list_id, text):
        return self._lists.add_to_list(household, list_id, text)
