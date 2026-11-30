"""Lists from vJournal's lists API (vJournal docs/LISTS-API.md).

vHub authenticates as a vJournal agent ("vHub", made on vJournal's Agents
page) with VJOURNAL_API_TOKEN. The agent sees and edits the lists its person
can; vHub only ever reads, adds and unchecks.
"""

from __future__ import annotations

import logging

import requests

from . import HubList, ListItem, SourceError, fetch_all, normalize

log = logging.getLogger(__name__)


class VJournalLists:
    def __init__(self, base_url: str, token: str, timeout: float = 5):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.session.headers["Accept"] = "application/json"

    def _call(self, method, path, **kwargs):
        try:
            resp = self.session.request(method, f"{self.base_url}/api/v1/{path}", timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise SourceError(f"vJournal unreachable: {exc}") from exc
        if resp.status_code >= 400:
            try:
                err = resp.json()["error"]
            except (ValueError, KeyError, TypeError):
                err = {"code": "error", "message": resp.text[:200]}
            raise SourceError(f"vJournal {method} {path}: {resp.status_code} {err.get('code')}: {err.get('message')}", )
        return resp.json()

    @staticmethod
    def _hub_list(data) -> HubList:
        return HubList(
            data["id"], data["title"], [ListItem(i["id"], i["text"], bool(i["checked"])) for i in data["items"]]
        )

    def get(self, list_id: str) -> tuple[HubList, int]:
        data = self._call("GET", f"lists/{list_id}")
        return self._hub_list(data), data["revision"]

    def list_index(self, household) -> list[dict]:
        """Every list the agent can open, without items: [{id, title, owner}]."""
        out = []
        for e in self._call("GET", "lists")["lists"]:
            name = e["path"].rsplit("/", 1)[-1]
            out.append({"id": e["id"], "title": name.removesuffix(".list"), "owner": e.get("owner", "")})
        return out

    def lists(self, household, list_ids=None) -> list[HubList]:
        if list_ids is None:
            list_ids = [e["id"] for e in self._call("GET", "lists")["lists"]]

        def one(list_id):
            try:
                return self.get(str(list_id))[0]
            except SourceError as exc:
                # One list gone or unshared shouldn't blank the others.
                log.warning("list %s unavailable: %s", list_id, exc)
                return None

        return [lst for lst in fetch_all(one, list_ids) if lst is not None]

    def add_to_list(self, household, list_id: str, text: str) -> ListItem:
        """Unchecks a checked item with the same text, leaves an open one be,
        or adds a new one. Never checks off or removes anything."""
        text = " ".join(text.split())
        if not text:
            raise SourceError("empty item")
        for attempt in (1, 2):
            lst, revision = self.get(list_id)
            key = normalize(text)
            match = next((i for i in lst.items if normalize(i.text) == key), None)
            if match is not None and not match.checked:
                return match
            op = {"op": "uncheck", "id": match.id} if match else {"op": "add", "text": text}
            try:
                data = self._call("POST", f"lists/{list_id}/ops", json={"ops": [op], "base_revision": revision})
            except SourceError as exc:
                # Someone edited the list between the read and the write: look again.
                if attempt == 1 and " 409 " in str(exc):
                    continue
                raise
            new_id = match.id if match else data["results"][0].get("id")
            item = next((i for i in self._hub_list(data).items if i.id == new_id), None)
            return item or ListItem(new_id or "", text, False)
        raise SourceError("the list kept changing; try again")
