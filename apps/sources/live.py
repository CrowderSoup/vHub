"""The live source: chores from vTodo's REST API.

vTodo authenticates with `Authorization: Token <key>` (a Settings → API
token; ideally an agent's, so the hub's changes show as the hub's) and picks
the workspace from X-Workspace-Id.
"""

from __future__ import annotations

import datetime as dt
import logging

import requests
from django.core.cache import cache

from . import Chore, SourceError, fetch_all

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

    def _call(self, method, path, household, **kwargs):
        if not household.vtodo_workspace_id:
            raise SourceError(f"{household} has no vTodo workspace")
        return self._request(method, path, household.vtodo_workspace_id, **kwargs)

    def _request(self, method, path, workspace_id=None, **kwargs):
        headers = {"X-Workspace-Id": str(workspace_id)} if workspace_id else {}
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
        # Statuses hardly ever change; looking them up costs a round trip per page.
        key = f"vtodo-done:{household.vtodo_workspace_id}"
        slug = cache.get(key)
        if slug is None:
            statuses = self._results(self._call("GET", "statuses/", household))
            slug = next((s["slug"] for s in statuses if s["is_done"]), "done")
            cache.set(key, slug, 60 * 60)
        return slug

    def _tasks(self, household) -> list[dict]:
        """Every task in the chore projects (all of them, or the workspace's
        tasks if none are picked), the projects fetched at the same time."""

        def project_tasks(project):
            params = {"project": project} if project is not None else {}
            return self._results(self._call("GET", "tasks/", household, params=params))

        return [t for batch in fetch_all(project_tasks, household.vtodo_chore_project_ids or [None]) for t in batch]

    def chores(self, household, today: dt.date) -> list[Chore]:
        done_slug = self.done_status(household)
        tz = household.tz
        out = []
        for t in self._tasks(household):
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

    # What the Hub settings page offers to choose from.

    def workspaces(self) -> list[dict]:
        """The workspaces vHub's vTodo token can see: [{id, name}]."""
        return [{"id": w["id"], "name": w["name"]} for w in self._results(self._request("GET", "workspaces/"))]

    def projects(self, workspace_id: int) -> list[dict]:
        """A workspace's projects that aren't archived: [{id, name, color}]."""
        return [
            {"id": p["id"], "name": p["name"], "color": p.get("color") or ""}
            for p in self._results(self._request("GET", "projects/", workspace_id))
            if not p.get("is_archived")
        ]

    def assignees(self, workspace_id: int) -> list[dict]:
        """People in a workspace a task can be assigned to: [{id, name}]."""
        return [
            {"id": a["id"], "name": a["name"]}
            for a in self._results(self._request("GET", "assignees/", workspace_id))
            if a.get("kind", "person") != "agent"
        ]

    def upcoming_chores(self, household, today: dt.date, until: dt.date) -> list[Chore]:
        """Open chores due after today up to and including `until` (the
        Week screen). Only each task's next due date: vTodo makes the copy
        after that when this one is done."""
        done_slug = self.done_status(household)
        out = []
        for t in self._tasks(household):
            if t.get("is_archived") or t["status"] == done_slug or not t.get("due_date"):
                continue
            due = dt.date.fromisoformat(t["due_date"])
            if today < due <= until:
                out.append(
                    Chore(
                        id=t["id"], title=t["title"], assignee_id=t.get("assignee"), due_date=due,
                        status=t["status"], done=False, recurrence_days=t.get("recurrence_days"),
                        recurrence_from=t.get("recurrence_from") or "",
                    )
                )
        return sorted(out, key=lambda c: (c.due_date, c.id))

    def complete_chore(self, household, task_id: int) -> None:
        self._call("PATCH", f"tasks/{task_id}/", household, json={"status": self.done_status(household)})
        log.info("vTodo: task %s done", task_id)
