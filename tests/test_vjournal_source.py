import json

import pytest

from apps.sources import SourceError
from apps.sources.vjournal import VJournalLists

LIST_ID = "aaaaaaaa-0000-4000-8000-000000000002"


class Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeVJournal:
    """Just enough of vJournal's lists API."""

    def __init__(self, items, conflicts=0):
        self.items = items
        self.revision = 5
        self.conflicts = conflicts
        self.posts = []
        self.headers = {}

    def state(self):
        return {"id": LIST_ID, "title": "Costco", "revision": self.revision, "items": [dict(i) for i in self.items]}

    def request(self, method, url, timeout=None, json=None):
        if method == "GET":
            return Resp(200, self.state())
        self.posts.append(json)
        if self.conflicts:
            self.conflicts -= 1
            self.revision += 1
            return Resp(409, {"error": {"code": "conflict", "message": "behind", "revision": self.revision}})
        assert json["base_revision"] == self.revision
        results = []
        for op in json["ops"]:
            if op["op"] == "add":
                self.items.append({"id": "new1", "text": op["text"], "checked": False})
                results.append({"id": "new1"})
            elif op["op"] == "uncheck":
                next(i for i in self.items if i["id"] == op["id"])["checked"] = False
                results.append({})
        self.revision += 1
        return Resp(200, {**self.state(), "changed": True, "results": results})


def client(items, conflicts=0):
    c = VJournalLists("https://vjournal.example", "vjt_x")
    c.session = FakeVJournal(items, conflicts)
    return c


def test_reads_lists():
    c = client([{"id": "a", "text": "Paper towels", "checked": False}, {"id": "b", "text": "Coffee", "checked": True}])
    [lst] = c.lists(None, [LIST_ID])
    assert lst.title == "Costco"
    assert [i.text for i in lst.open_items] == ["Paper towels"]
    assert [i.text for i in lst.checked_items] == ["Coffee"]


def test_readding_a_checked_item_unchecks_it():
    c = client([{"id": "b", "text": "Coffee", "checked": True}])
    item = c.add_to_list(None, LIST_ID, " coffee ")
    assert c.session.posts == [{"ops": [{"op": "uncheck", "id": "b"}], "base_revision": 5}]
    assert (item.id, item.checked) == ("b", False)


def test_new_items_are_added_and_open_ones_left_alone():
    c = client([{"id": "a", "text": "Paper towels", "checked": False}])
    assert c.add_to_list(None, LIST_ID, "paper  towels").id == "a"
    assert c.session.posts == []
    item = c.add_to_list(None, LIST_ID, "Chicken thighs")
    assert c.session.posts[-1]["ops"] == [{"op": "add", "text": "Chicken thighs"}]
    assert item.id == "new1"


def test_retries_once_on_conflict():
    c = client([], conflicts=1)
    c.add_to_list(None, LIST_ID, "Milk")
    assert len(c.session.posts) == 2
    c = client([], conflicts=2)
    with pytest.raises(SourceError, match="409"):
        c.add_to_list(None, LIST_ID, "Milk")


def test_one_missing_list_doesnt_blank_the_rest(monkeypatch):
    c = client([{"id": "a", "text": "x", "checked": False}])
    real = c.session.request

    def request(method, url, **kw):
        if "missing" in url:
            return Resp(404, {"error": {"code": "not_found", "message": "no such list"}})
        return real(method, url, **kw)

    c.session.request = request
    assert [lst.id for lst in c.lists(None, ["missing", LIST_ID])] == [LIST_ID]
