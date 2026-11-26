import datetime as dt
import json

import pytest

from apps.households.models import Household
from apps.sources import SourceError
from apps.sources.live import LiveSource


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.content = json.dumps(body).encode() if body is not None else b""
        self.text = self.content.decode()

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.headers = {}

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        self.calls.append((method, url, headers, params, json))
        path = url.split("/api/v1/", 1)[1]
        return self.routes[(method, path)]


def household():
    return Household(name="CPU", timezone="America/Denver", vtodo_workspace_id=4, vtodo_chore_project_ids=[1])


def task(id, status="todo", due="2026-11-25", completed_at=None, archived=False, assignee=None):
    return {
        "id": id, "title": f"T{id}", "status": status, "due_date": due, "completed_at": completed_at,
        "is_archived": archived, "assignee": assignee, "recurrence_days": 7, "recurrence_from": "completion",
    }


STATUSES = FakeResponse(200, [{"slug": "todo", "is_done": False}, {"slug": "done", "is_done": True}])


def make_source(tasks):
    src = LiveSource("https://vtodo.example", "tok")
    src.session = FakeSession({("GET", "statuses/"): STATUSES, ("GET", "tasks/"): FakeResponse(200, tasks),
                               ("PATCH", "tasks/7/"): FakeResponse(200, {})})
    return src


def test_needs_a_token():
    with pytest.raises(SourceError):
        LiveSource("https://vtodo.example", "")


def test_filters_to_today_in_the_household_timezone():
    src = make_source([
        task(1),                                    # due today
        task(2, due="2026-11-20"),                  # overdue: still shown
        task(3, due="2026-11-26"),                  # tomorrow: not yet
        task(4, due=None),                          # no date: not a chore for today
        task(5, archived=True),
        # Done at 23:30 Denver on the 25th = 06:30Z on the 26th: today.
        task(6, status="done", completed_at="2026-11-26T06:30:00Z"),
        task(7, status="done", completed_at="2026-11-24T18:00:00Z"),  # done yesterday
    ])
    chores = src.chores(household(), dt.date(2026, 11, 25))
    assert [c.id for c in chores] == [2, 1, 6]
    assert chores[-1].done
    method, url, headers, params, _ = src.session.calls[-1]
    assert headers == {"X-Workspace-Id": "4"}
    assert params == {"project": 1}


def test_complete_sends_done_status():
    src = make_source([])
    src.complete_chore(household(), 7)
    assert src.session.calls[-1][0] == "PATCH"
    assert src.session.calls[-1][4] == {"status": "done"}


def test_errors_become_source_errors():
    src = make_source([])
    src.session.routes[("GET", "tasks/")] = FakeResponse(403, {"detail": "nope"})
    with pytest.raises(SourceError, match="403"):
        src.chores(household(), dt.date(2026, 11, 25))


def test_needs_a_workspace():
    src = make_source([])
    with pytest.raises(SourceError, match="no vTodo workspace"):
        src.chores(Household(name="x"), dt.date(2026, 11, 25))


def test_upcoming_chores_are_open_and_due_after_today_within_range():
    src = LiveSource("https://vtodo.example", "tok")
    tasks = [
        task(1, due="2026-11-25"),  # today: not upcoming
        task(2, due="2026-11-27"),
        task(3, due="2026-11-29", status="done"),
        task(4, due="2026-11-28", archived=True),
        task(5, due="2026-12-05"),  # past the range
        task(6, due=None),
    ]
    src.session = FakeSession({("GET", "statuses/"): STATUSES, ("GET", "tasks/"): FakeResponse(200, tasks)})
    got = src.upcoming_chores(household(), dt.date(2026, 11, 25), dt.date(2026, 11, 29))
    assert [(c.id, c.due_date) for c in got] == [(2, dt.date(2026, 11, 27))]


def test_catalog_uses_the_asked_workspace_and_skips_archived_and_agents():
    src = LiveSource("https://vtodo.example", "tok")
    src.session = FakeSession({
        ("GET", "workspaces/"): FakeResponse(200, [{"id": 4, "name": "CPU", "kind": "shared"}]),
        ("GET", "projects/"): FakeResponse(200, [{"id": 1, "name": "Chores", "color": "#123456", "is_archived": False},
                                                 {"id": 2, "name": "Old", "is_archived": True}]),
        ("GET", "assignees/"): FakeResponse(200, [{"id": 1, "name": "Aaron", "kind": "person"},
                                                  {"id": 9, "name": "vHub", "kind": "agent"}]),
    })
    assert src.workspaces() == [{"id": 4, "name": "CPU"}]
    assert [p["name"] for p in src.projects(7)] == ["Chores"]
    assert src.session.calls[-1][2] == {"X-Workspace-Id": "7"}
    assert src.assignees(7) == [{"id": 1, "name": "Aaron"}]
