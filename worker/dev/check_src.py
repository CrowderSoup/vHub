"""S2 checks: fake vTodo/vJournal upstreams over HTTP, exact headers/params/errors, bounded
concurrency, 409 retry-once, read/TTL/stale caches and single-flight leases, fixture mode."""
import glob, http.client, json, os, re, sqlite3, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(ROOT)), "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client

PORT = int(os.environ.get("VHUB_SRC_PORT", "8810"))
IPORT = int(os.environ.get("VHUB_SRC_IDP_PORT", "8811"))
FPORT = int(os.environ.get("VHUB_SRC_FAKE_PORT", "8812"))
PORT2 = int(os.environ.get("VHUB_SRC_PORT2", "8813"))
NOW = 1795586400  # 2026-11-25T06:00:00Z (11pm Nov 24 Denver? actually 2026-11-25 06:00Z = Nov 24 23:00 MST)
TODAY = "2026-11-25"
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1200])

class State:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.active = 0; self.max_active = 0
        self.delay_tasks = 0.0; self.abort_tasks = False
        self.fail_tasks = None  # (status, body)
        self.reset_data()

    def reset_data(self):
        self.statuses = [{"slug": "later", "is_done": False}, {"slug": "finished", "is_done": True}]
        self.tasks = {
            1: [
                {"id": 1, "title": "Question one", "status": "open", "due_date": "2026-11-25", "is_archived": False, "assignee": 2, "recurrence_days": 1, "recurrence_from": "due_date"},
                {"id": 2, "title": "Overdue", "status": "open", "due_date": "2026-11-20", "is_archived": False, "assignee": None, "recurrence_days": 7, "recurrence_from": "completion"},
                {"id": 3, "title": "Tomorrow", "status": "open", "due_date": "2026-11-26", "is_archived": False},
                {"id": 4, "title": "No date", "status": "open", "due_date": None, "is_archived": False},
                {"id": 5, "title": "Archived", "status": "open", "due_date": "2026-11-25", "is_archived": True},
                # 06:30Z on Nov 26 is 23:30 Nov 25 in Denver: today for the household.
                {"id": 6, "title": "Done today", "status": "finished", "due_date": "2026-11-25", "completed_at": "2026-11-26T06:30:00Z", "is_archived": False},
                {"id": 7, "title": "Done yesterday", "status": "finished", "due_date": "2026-11-25", "completed_at": "2026-11-24T18:00:00Z", "is_archived": False},
            ],
            2: [],
        }
        self.envelopes = {2}  # project whose tasks answer {"results": [...]}
        self.workspaces = [{"id": 4, "name": "CPU", "kind": "shared"}, {"id": 8, "name": "Other"}]
        self.projects = [{"id": 1, "name": "Chores", "color": "#123456", "is_archived": False}, {"id": 2, "name": "Old", "color": None, "is_archived": True}]
        self.assignees = [{"id": 1, "name": "Aaron", "kind": "person"}, {"id": 9, "name": "vHub", "kind": "agent"}, {"id": 2, "name": "Bea"}]
        self.lists = {
            "aaaaaaaa-0000-4000-8000-000000000001": {"id": "aaaaaaaa-0000-4000-8000-000000000001", "title": "Grocery List", "revision": 5, "items": [
                {"id": "g1", "text": "Milk", "checked": False}, {"id": "g2", "text": "Bananas", "checked": False},
                {"id": "g3", "text": "Eggs", "checked": True}, {"id": "g4", "text": "Coffee", "checked": True}]},
            "aaaaaaaa-0000-4000-8000-000000000002": {"id": "aaaaaaaa-0000-4000-8000-000000000002", "title": "Costco", "revision": 2, "items": [
                {"id": "c1", "text": "Paper towels", "checked": False}]},
        }
        self.list_index = [
            {"id": "aaaaaaaa-0000-4000-8000-000000000001", "path": "/Home/Grocery List.list", "owner": "Sam"},
            {"id": "aaaaaaaa-0000-4000-8000-000000000002", "path": "Costco.list"},
        ]
        self.conflicts = {}
        self.fail_lists_index = None  # (status, body)
        self.new_item_n = 0

STATE = State()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def record(self, method, body=""):
        u = urllib.parse.urlsplit(self.path)
        entry = {"method": method, "path": u.path, "query": u.query, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}
        with STATE.lock: STATE.calls.append(entry)
        return entry
    def answer(self, status, body="", ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        if ctype: self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        try: self.wfile.write(data)
        except Exception: pass
    def do_GET(self):
        e = self.record("GET")
        path = e["path"]
        if path == "/api/v1/statuses/":
            return self.answer(200, json.dumps(STATE.statuses))
        if path == "/api/v1/tasks/":
            if STATE.abort_tasks:
                self.close_connection = True
                try: self.connection.close()
                except Exception: pass
                return
            if STATE.fail_tasks is not None:
                st, body = STATE.fail_tasks
                return self.answer(st, body, "text/plain")
            with STATE.lock:
                STATE.active += 1
                STATE.max_active = max(STATE.max_active, STATE.active)
            try:
                q = urllib.parse.parse_qs(e["query"]); proj = int(q["project"][0]) if "project" in q else 1
                data = json.loads(json.dumps(STATE.tasks.get(proj, [])))
                if proj in STATE.envelopes: resp = {"results": data}
                else: resp = data
                snapshot = json.dumps(resp)
                if STATE.delay_tasks: time.sleep(STATE.delay_tasks)
                return self.answer(200, snapshot)
            finally:
                with STATE.lock: STATE.active -= 1
        if path == "/api/v1/workspaces/":
            return self.answer(200, json.dumps(STATE.workspaces))
        if path == "/api/v1/projects/":
            return self.answer(200, json.dumps({"results": STATE.projects}))
        if path == "/api/v1/assignees/":
            return self.answer(200, json.dumps(STATE.assignees))
        if path == "/api/v1/lists":
            if STATE.fail_lists_index is not None:
                st, body = STATE.fail_lists_index
                return self.answer(st, body, "text/plain")
            return self.answer(200, json.dumps({"lists": STATE.list_index}))
        m = re.fullmatch(r"/api/v1/lists/([^/]+)", path)
        if m:
            lid = m.group(1)
            if lid not in STATE.lists:
                return self.answer(404, json.dumps({"error": {"code": "not_found", "message": "no such list"}}))
            return self.answer(200, json.dumps(STATE.lists[lid]))
        self.answer(404, "{}")
    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        e = self.record("POST", body)
        m = re.fullmatch(r"/api/v1/lists/([^/]+)/ops", e["path"])
        if m:
            lid = m.group(1)
            if lid not in STATE.lists:
                return self.answer(404, json.dumps({"error": {"code": "not_found", "message": "no such list"}}))
            if STATE.conflicts.get(lid, 0) > 0:
                STATE.conflicts[lid] -= 1
                lst = STATE.lists[lid]; lst["revision"] += 1
                return self.answer(409, json.dumps({"error": {"code": "conflict", "message": "behind", "revision": lst["revision"]}}))
            payload = json.loads(body)
            lst = STATE.lists[lid]
            if "base_revision" in payload: assert payload["base_revision"] == lst["revision"], (payload, lst)
            results = []
            for op in payload.get("ops", []):
                if op["op"] == "add":
                    STATE.new_item_n += 1
                    iid = "new%d" % STATE.new_item_n
                    lst["items"].append({"id": iid, "text": op["text"], "checked": False})
                    results.append({"id": iid})
                elif op["op"] == "uncheck":
                    next(i for i in lst["items"] if i["id"] == op["id"])["checked"] = False
                    results.append({})
            lst["revision"] += 1
            return self.answer(200, json.dumps({**lst, "results": results}))
        self.answer(404, "{}")
    def do_PATCH(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        e = self.record("PATCH", body)
        m = re.fullmatch(r"/api/v1/tasks/(\d+)/", e["path"])
        if m:
            tid = int(m.group(1))
            payload = json.loads(body or "{}")
            for tasks in STATE.tasks.values():
                for t in tasks:
                    if t.get("id") == tid:
                        t["status"] = payload.get("status", t.get("status"))
                        t["completed_at"] = "2026-11-25T12:00:00Z"
            return self.answer(200, "")
        self.answer(404, "{}")

class FakeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def rows(server, sql, params=()):
    files = [f for f in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally: c.close()
def exe(server, sql, params=()):
    files = [f for f in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20)
    try: c.execute(sql, params); c.commit()
    finally: c.close()
def cookie_of(client, name):
    for (h, p, k), v in client.jar.items():
        if k == name: return v
    return None
def login(server, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={"content-type": "application/x-www-form-urlencoded", "origin": server.main, "x-csrftoken": tok})
    if r.status != 302: return r
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10)
    c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)
def form_post(client, path, fields, csrf):
    body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": csrf})
    return client.post(path, body=body, headers={"content-type": "application/x-www-form-urlencoded", "origin": client.s.main,
        "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
def clear_calls(): STATE.calls.clear()

def seed_for(projects):
    return f"""
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'Home', 'home', 'America/Denver', 4, '{projects}', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES
 (1, 1, 60, 'Ada Admin', '#0F766E', 'admin', 0);
"""

fake = FakeServer(("127.0.0.1", FPORT), Handler)
threading.Thread(target=fake.serve_forever, daemon=True).start()
idp = Provider(IPORT, client="vhub", secret="dev-secret")
worker = worker2 = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed_for("[1,2]"),
                    vtodo_url=f"http://127.0.0.1:{FPORT}", vtodo_token="tok_vtodo",
                    vjournal_url=f"http://127.0.0.1:{FPORT}", vjournal_token="tok_vjournal", hub_source="live")
    admin = Client(worker)
    ok("live mode: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    csrf = cookie_of(admin, "csrftoken")
    def get(path): return admin.get(path)
    def jget(path):
        r = get(path)
        try: return r, r.json
        except Exception: return r, {"_raw": r.body}

    # --- vTodo chores, headers, concurrency, statuses cache ------------------------------
    STATE.reset_data(); STATE.delay_tasks = 0.2; STATE.max_active = 0
    clear_calls()
    t0 = time.time()
    r, data = jget(f"/_dev/src/chores?today={TODAY}&now={NOW}")
    elapsed = time.time() - t0
    chores = data.get("chores", [])
    ok("live chores are filtered, timezone-converted, sorted, and use first is_done status slug",
       r.status == 200 and [c["id"] for c in chores] == [2, 1, 6],
       (r.status, chores))
    if len(chores) == 3:
        byid = {c["id"]: c for c in chores}
        ok("chore fields, null assignee, done flag, recurrence, subtitle",
           byid[1]["title"] == "Question one" and byid[1]["assignee_id"] == 2 and byid[1]["due_date"] == "2026-11-25"
           and byid[1]["done"] is False and byid[1]["subtitle"] == "Daily"
           and byid[2]["assignee_id"] is None and byid[2]["subtitle"] == "Weekly · since Friday"
           and byid[6]["done"] is True and byid[6]["status"] == "finished" and byid[6]["title"] == "Done today", chores)
    calls = list(STATE.calls)
    status_calls = [c for c in calls if c["path"] == "/api/v1/statuses/"]
    task_calls = [c for c in calls if c["path"] == "/api/v1/tasks/"]
    ok("vTodo statuses request: Token auth, Accept JSON, no workspace header",
       len(status_calls) == 1 and status_calls[0]["headers"].get("authorization") == "Token tok_vtodo"
       and status_calls[0]["headers"].get("accept") == "application/json" and "x-workspace-id" not in status_calls[0]["headers"], status_calls)
    ok("vTodo tasks requests: one per project, ?project=, X-Workspace-Id, auth",
       len(task_calls) == 2 and sorted(c["query"] for c in task_calls) == ["project=1", "project=2"]
       and all(c["headers"].get("x-workspace-id") == "4" and c["headers"].get("authorization") == "Token tok_vtodo"
               and c["headers"].get("accept") == "application/json" for c in task_calls), task_calls)
    ok("two project task calls run concurrently (bounded pool, max 6)",
       STATE.max_active == 2 and elapsed < 0.9, (STATE.max_active, elapsed))
    STATE.delay_tasks = 0.0
    # done status cached 1 h; tasks still read fresh
    clear_calls()
    r, data2 = jget(f"/_dev/src/chores?today={TODAY}&now={NOW + 10}")
    ok("done status cached for an hour, tasks asked again",
       r.status == 200 and len([c for c in STATE.calls if c["path"] == "/api/v1/statuses/"]) == 0
       and len([c for c in STATE.calls if c["path"] == "/api/v1/tasks/"]) == 2, STATE.calls)
    clear_calls()
    r, _ = jget(f"/_dev/src/chores?today={TODAY}&now={NOW + 3601}")
    ok("done status cache expires after an hour", r.status == 200 and len([c for c in STATE.calls if c["path"] == "/api/v1/statuses/"]) == 1)
    NOW2 = NOW + 3601

    # --- bounded concurrency with 8 projects ---------------------------------------------
    STATE.reset_data()
    tasks8 = {p: [{"id": 100 + p, "title": "P%d" % p, "status": "open", "due_date": TODAY, "is_archived": False}] for p in range(1, 9)}
    STATE.tasks = tasks8; STATE.envelopes = set()
    exe(worker, "UPDATE households_household SET vtodo_chore_project_ids = ? WHERE id = 1", (json.dumps(list(range(1, 9))),))
    STATE.delay_tasks = 0.25; STATE.max_active = 0; clear_calls()
    t0 = time.time()
    r, data = jget(f"/_dev/src/chores?today={TODAY}&now={NOW2}")
    elapsed = time.time() - t0
    ids = [c["id"] for c in data.get("chores", [])]
    ok("8 project fetches stay bounded at 6 concurrent (two waves) and keep order",
       r.status == 200 and len(ids) == 8 and STATE.max_active <= 6 and STATE.max_active >= 4
       and elapsed >= 0.45 and elapsed < 1.6, (STATE.max_active, elapsed, ids))
    STATE.delay_tasks = 0.0
    exe(worker, "UPDATE households_household SET vtodo_chore_project_ids = ? WHERE id = 1", ('[1,2]',))
    STATE.reset_data()
    clear_calls()
    # refresh done status cache for new state? old cache has "finished" slug same; okay.

    # --- upstream errors and timeout -----------------------------------------------------
    STATE.fail_tasks = (403, "x" * 250)
    clear_calls()
    r, data = jget(f"/_dev/src/chores?today={TODAY}&now={NOW2 + 10}")
    ok("vTodo >=400 becomes SourceError with method/path/status/body first 200",
       r.status == 502 and data.get("error") == "vTodo GET tasks/: 403 " + "x" * 200, (r.status, data))
    STATE.fail_tasks = None
    STATE.abort_tasks = True
    r, data = jget(f"/_dev/src/chores?today={TODAY}&now={NOW2 + 20}")
    ok("vTodo connection failure becomes a SourceError (not a 500 page)",
       r.status == 502 and data.get("error", "").startswith("vTodo "), (r.status, data))
    STATE.abort_tasks = False
    STATE.delay_tasks = 6.0; clear_calls(); t0 = time.time()
    r, data = jget(f"/_dev/src/chores?today={TODAY}&now={NOW2 + 30}")
    elapsed = time.time() - t0
    ok("vTodo request times out at about 5 s",
       r.status == 502 and data.get("error", "").startswith("vTodo unreachable:") and 4.5 <= elapsed < 8.0, (r.status, data, elapsed))
    STATE.delay_tasks = 0.0

    # --- upcoming, catalog, complete -----------------------------------------------------
    STATE.reset_data()
    STATE.tasks[1] += [
        {"id": 11, "title": "Due 27", "status": "open", "due_date": "2026-11-27", "is_archived": False},
        {"id": 12, "title": "Due 28 archive", "status": "open", "due_date": "2026-11-28", "is_archived": True},
        {"id": 13, "title": "Done upcoming", "status": "finished", "due_date": "2026-11-28", "completed_at": "2026-11-24T18:00:00Z"},
        {"id": 14, "title": "Due 29", "status": "open", "due_date": "2026-11-29", "is_archived": False},
        {"id": 15, "title": "Due 30", "status": "open", "due_date": "2026-11-30", "is_archived": False},
    ]
    clear_calls()
    r, data = jget(f"/_dev/src/upcoming?today={TODAY}&until=2026-11-29&now={NOW2 + 40}")
    ok("upcoming chores: open, due after today through until, sorted by due then id",
       r.status == 200 and [(c["id"], c["due_date"]) for c in data.get("chores", [])] == [(3, "2026-11-26"), (11, "2026-11-27"), (14, "2026-11-29")], data)

    clear_calls()
    r, data = jget(f"/_dev/src/workspaces?now={NOW}")
    ok("workspaces catalog matches Django fields and headers",
       r.status == 200 and data.get("workspaces") == [{"id": 4, "name": "CPU"}, {"id": 8, "name": "Other"}]
       and len(STATE.calls) == 1 and STATE.calls[0]["headers"].get("authorization") == "Token tok_vtodo"
       and "x-workspace-id" not in STATE.calls[0]["headers"], (r.status, data, STATE.calls))
    clear_calls()
    r, data = jget(f"/_dev/src/projects?ws=4&now={NOW}")
    ok("projects skips archived, null color becomes empty, X-Workspace-Id set",
       r.status == 200 and data.get("projects") == [{"id": 1, "name": "Chores", "color": "#123456"}]
       and STATE.calls[0]["headers"].get("x-workspace-id") == "4", (r.status, data, STATE.calls))
    clear_calls()
    r, data = jget(f"/_dev/src/assignees?ws=4&now={NOW}")
    ok("assignees skips agents and defaults missing kind to person",
       r.status == 200 and data.get("assignees") == [{"id": 1, "name": "Aaron"}, {"id": 2, "name": "Bea"}]
       and STATE.calls[0]["headers"].get("x-workspace-id") == "4", (r.status, data, STATE.calls))
    clear_calls()
    r = form_post(admin, "/_dev/src/complete", {"task_id": "1"}, csrf)
    patch = [c for c in STATE.calls if c["method"] == "PATCH"]
    ok("complete chore PATCHes tasks/<id>/ with done status, auth and workspace",
       r.status == 200 and r.json.get("ok") is True and len(patch) == 1
       and patch[0]["path"] == "/api/v1/tasks/1/" and json.loads(patch[0]["body"]) == {"status": "finished"}
       and patch[0]["headers"].get("authorization") == "Token tok_vtodo"
       and patch[0]["headers"].get("x-workspace-id") == "4"
       and patch[0]["headers"].get("content-type", "").startswith("application/json"), (r, patch))

    # --- vJournal client -----------------------------------------------------------------
    STATE.reset_data(); clear_calls()
    r, data = jget(f"/_dev/src/list_index?now={NOW}")
    ok("vJournal list index maps path to title/owner with Bearer auth and Accept JSON",
       r.status == 200 and data.get("lists") == [
           {"id": "aaaaaaaa-0000-4000-8000-000000000001", "title": "Grocery List", "owner": "Sam"},
           {"id": "aaaaaaaa-0000-4000-8000-000000000002", "title": "Costco", "owner": ""}]
       and len(STATE.calls) == 1 and STATE.calls[0]["path"] == "/api/v1/lists"
       and STATE.calls[0]["headers"].get("authorization") == "Bearer tok_vjournal"
       and STATE.calls[0]["headers"].get("accept") == "application/json" and STATE.calls[0]["query"] == "",
       (r.status, data, STATE.calls))
    clear_calls()
    L1, L2 = "aaaaaaaa-0000-4000-8000-000000000001", "aaaaaaaa-0000-4000-8000-000000000002"
    r, data = jget(f"/_dev/src/lists?ids={L2},missing,{L1}&now={NOW}")
    ok("lists by ids preserves order, skips failing list, items checked bool",
       r.status == 200 and [l["id"] for l in data.get("lists", [])] == [L2, L1]
       and [i["text"] for i in data["lists"][1]["items"]] == ["Milk", "Bananas", "Eggs", "Coffee"]
       and data["lists"][1]["items"][2]["checked"] is True, (r.status, data))
    ok("missing list 404 was requested but omitted", len(STATE.calls) == 3, STATE.calls)
    clear_calls()
    r, data = jget(f"/_dev/src/lists?now={NOW}")
    ok("lists without ids fetches index then each list, keeping index order",
       r.status == 200 and [l["id"] for l in data.get("lists", [])] == [L1, L2]
       and STATE.calls[0]["path"] == "/api/v1/lists"
       and sorted(c["path"] for c in STATE.calls[1:]) == sorted([f"/api/v1/lists/{L1}", f"/api/v1/lists/{L2}"]),
       (r.status, data, STATE.calls))

    # add new item: normalized whitespace, add op, returns item from response
    clear_calls()
    r = form_post(admin, f"/_dev/src/add?list={L1}&now={NOW}", {"text": "  Milk   bread "}, csrf)
    posts = [c for c in STATE.calls if c["method"] == "POST"]
    ok("add new item normalizes whitespace and POSTs add op with base_revision",
       r.status == 200 and r.json["item"]["text"] == "Milk bread" and r.json["item"]["checked"] is False
       and len(posts) == 1 and json.loads(posts[0]["body"]) == {"ops": [{"op": "add", "text": "Milk bread"}], "base_revision": 5}
       and posts[0]["headers"].get("authorization") == "Bearer tok_vjournal"
       and posts[0]["headers"].get("content-type", "").startswith("application/json")
       and "Milk bread" in [i["text"] for i in STATE.lists[L1]["items"]], (r, posts))
    # uncheck a checked item matched case-insensitively
    clear_calls()
    r = form_post(admin, f"/_dev/src/add?list={L1}&now={NOW}", {"text": "  coffee  "}, csrf)
    posts = [c for c in STATE.calls if c["method"] == "POST"]
    ok("matching checked item is unchecked via uncheck op",
       r.status == 200 and r.json["item"]["id"] == "g4" and r.json["item"]["checked"] is False
       and len(posts) == 1 and json.loads(posts[0]["body"])["ops"] == [{"op": "uncheck", "id": "g4"}], (r, posts))
    # open matching item -> no POST
    clear_calls()
    r = form_post(admin, f"/_dev/src/add?list={L1}&now={NOW}", {"text": "bananas"}, csrf)
    ok("matching open item is returned without POST",
       r.status == 200 and r.json["item"] == {"id": "g2", "text": "Bananas", "checked": False}
       and not any(c["method"] == "POST" for c in STATE.calls), (r, STATE.calls))
    # 409 retry once, fresh GET and new base_revision
    STATE.lists[L1]["revision"] = 5
    STATE.conflicts[L1] = 1; clear_calls()
    r = form_post(admin, f"/_dev/src/add?list={L1}&now={NOW}", {"text": "Apples"}, csrf)
    gets = [c for c in STATE.calls if c["method"] == "GET" and c["path"] == f"/api/v1/lists/{L1}"]
    posts = [c for c in STATE.calls if c["method"] == "POST"]
    ok("409 retries once from a fresh GET with the new revision",
       r.status == 200 and r.json["item"]["text"] == "Apples" and len(gets) == 2 and len(posts) == 2
       and json.loads(posts[0]["body"])["base_revision"] == 5 and json.loads(posts[1]["body"])["base_revision"] == 6,
       (r, len(gets), len(posts), [p["body"] for p in posts]))
    # second 409 raises
    STATE.conflicts[L1] = 2; clear_calls()
    r = form_post(admin, f"/_dev/src/add?list={L1}&now={NOW}", {"text": "Pears"}, csrf)
    posts = [c for c in STATE.calls if c["method"] == "POST"]
    ok("second 409 is raised as SourceError containing 409",
       r.status == 502 and "vJournal POST lists/" in r.json.get("error", "") and " 409 conflict: behind" in r.json.get("error", "")
       and len(posts) == 2, (r.status, r.body, len(posts)))
    # error envelope with code/message and malformed fallback
    STATE.fail_lists_index = (422, json.dumps({"error": {"code": "unreadable", "message": "Bad feed"}})); clear_calls()
    r, data = jget(f"/_dev/src/list_index?now={NOW}")
    ok("vJournal error envelope becomes exact SourceError text",
       r.status == 502 and data.get("error") == "vJournal GET lists: 422 unreadable: Bad feed", (r.status, data))
    STATE.fail_lists_index = (500, "plain text error " + "z" * 250); clear_calls()
    r, data = jget(f"/_dev/src/list_index?now={NOW}")
    expected = "vJournal GET lists: 500 error: " + ("plain text error " + "z" * 250)[:200]
    ok("malformed vJournal error body falls back to error + first 200 chars",
       r.status == 502 and data.get("error") == expected, (r.status, data))
    STATE.fail_lists_index = None

    # --- read cache, TTL cache, stale/backoff, refresh lease -----------------------------
    STATE.reset_data(); clear_calls()
    r, data = jget(f"/_dev/src/read_put?name=demo&value=hello&now={NOW}")
    r1, d1 = jget(f"/_dev/src/read_get?name=demo&now={NOW + 29}")
    r2, d2 = jget(f"/_dev/src/read_get?name=demo&now={NOW + 30}")
    r3, d3 = jget(f"/_dev/src/read_get?name=demo&fresh=1&now={NOW + 1}")
    ok("read cache TTL is 30 s and fresh bypasses it",
       d1.get("value") == "hello" and d2.get("value") is None and d3.get("value") is None, (d1, d2, d3))
    r, data = jget(f"/_dev/src/forget?now={NOW + 2}")
    gen_before = data.get("generation", 0)
    r, data = jget(f"/_dev/src/read_get?name=demo&now={NOW + 2}")
    ok("forget_reads bumps generation and hides old entries", gen_before == 1 and data.get("value") is None, (gen_before, data))
    jget(f"/_dev/src/read_put?name=demo&value=v2&now={NOW + 2}")
    r, data = jget(f"/_dev/src/read_get?name=demo&now={NOW + 2}")
    ok("new generation stores the fresh value", data.get("value") == "v2", data)

    # cached_chores uses the same read cache
    jget(f"/_dev/src/forget?now={NOW}")
    # clear done-status cache for clean count? not needed
    clear_calls()
    r, c1 = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW}")
    n_after_first = len([c for c in STATE.calls if c["path"] == "/api/v1/tasks/"])
    r, c2 = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 10}")
    n_after_second = len([c for c in STATE.calls if c["path"] == "/api/v1/tasks/"])
    ok("cached read reuses fetched chores for 30 s",
       c1.get("cached") is False and c2.get("cached") is True and n_after_first == 2 and n_after_second == 2, (c1.get("cached"), c2.get("cached"), n_after_first, n_after_second))
    r, c3 = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 40}")
    ok("cached read refetches after 30 s", c3.get("cached") is False and len([c for c in STATE.calls if c["path"] == "/api/v1/tasks/"]) == 4, c3.get("cached"))
    jget(f"/_dev/src/forget?now={NOW + 49}")
    STATE.fail_tasks = (500, "down"); clear_calls()
    r, err = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 50}")
    STATE.fail_tasks = None
    r2, c4 = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 51}")
    ok("a failed read is not cached; the next page tries again and succeeds",
       r.status == 502 and c4.get("cached") is False and r2.status == 200, (r.status, err, c4.get("cached")))
    clear_calls()
    jget(f"/_dev/src/forget?now={NOW + 52}")
    r, c5 = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 52}")
    ok("forget_reads invalidates cached chores immediately", c5.get("cached") is False and len([c for c in STATE.calls if c["path"] == "/api/v1/tasks/"]) == 2, c5.get("cached"))

    # read-cache race: a slow read started before a write must not store under the new generation
    STATE.reset_data(); STATE.delay_tasks = 0.6; clear_calls()
    jget(f"/_dev/src/forget?now={NOW + 100}")
    results = []
    racer = Client(worker); racer.jar = dict(admin.jar)
    def slow_read():
        results.append(racer.get(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 100}"))
    th = threading.Thread(target=slow_read); th.start()
    time.sleep(0.18)
    # The write lands while the read overlaps it: check off a chore and forget reads.
    cr = form_post(admin, "/_dev/src/complete", {"task_id": "1"}, csrf)
    fr = jget(f"/_dev/src/forget?now={NOW + 101}")[0]
    th.join(10)
    STATE.delay_tasks = 0.0
    old_resp = results[0].json if results else {}
    old_task = next((c for c in old_resp.get("chores", []) if c["id"] == 1), None)
    r, new_resp = jget(f"/_dev/src/cached_chores?today={TODAY}&now={NOW + 102}")
    new_task = next((c for c in new_resp.get("chores", []) if c["id"] == 1), None)
    ok("slow read overlapping a write cannot put its old answer under the new generation",
       cr.status == 200 and fr.status == 200 and old_resp.get("cached") is False and old_task and old_task["done"] is False
       and new_resp.get("cached") is False and new_resp.get("generation", 0) > old_resp.get("generation", 0)
       and new_task and new_task["done"] is True,
       (old_resp.get("cached"), new_resp.get("cached"), old_resp.get("generation"), new_resp.get("generation"), old_task, new_task, cr.status, fr.status))
    STATE.reset_data()

    # generic TTL cache
    jget(f"/_dev/src/cache_set?key=small&value=v&expires={NOW + 100}&now={NOW}")
    a = jget(f"/_dev/src/cache_get?key=small&now={NOW + 99}")[1].get("value")
    b = jget(f"/_dev/src/cache_get?key=small&now={NOW + 100}")[1].get("value")
    jget(f"/_dev/src/cache_delete?key=small")
    c = jget(f"/_dev/src/cache_get?key=small&now={NOW}")[1].get("value")
    ok("generic TTL cache expires exactly at expires_at and deletes", a == "v" and b is None and c is None, (a, b, c))

    # stale-while-revalidate entry and failure backoff
    jget(f"/_dev/src/stale_put?key=feed&present=1&value=old&fresh_until={NOW + 100}&keep_until={NOW + 2000}&failed_until=0&expires_at={NOW + 2000}&now={NOW}")
    e1 = jget(f"/_dev/src/stale_get?key=feed&now={NOW + 50}")[1].get("entry")
    e2 = jget(f"/_dev/src/stale_get?key=feed&now={NOW + 2100}")[1].get("entry")
    ok("stale entry carries value/fresh/keep; gone after hard expiry",
       e1 and e1["present"] is True and e1["value"] == "old" and e1["fresh_until"] == NOW + 100 and e1["keep_until"] == NOW + 2000 and e2 is None, (e1, e2))
    jget(f"/_dev/src/stale_failure?key=feed&fail_until={NOW + 220}&now={NOW + 150}")
    e3 = jget(f"/_dev/src/stale_get?key=feed&now={NOW + 160}")[1].get("entry")
    ok("failed refresh keeps old value until original keep_until and backs off",
       e3 and e3["present"] is True and e3["value"] == "old" and e3["fresh_until"] == NOW + 220
       and e3["failed_until"] == NOW + 220 and e3["keep_until"] == NOW + 2000 and e3["expires_at"] == NOW + 2000, e3)
    jget(f"/_dev/src/stale_failure?key=nofeed&fail_until={NOW + 220}&now={NOW + 150}")
    ne = jget(f"/_dev/src/stale_get?key=nofeed&now={NOW + 160}")[1].get("entry")
    ok("failure with no old value stores no value and expires after fail window",
       ne and ne["present"] is False and ne["fresh_until"] == NOW + 220 and ne["expires_at"] == NOW + 220, ne)

    # single-flight refresh lease with tokens
    jget(f"/_dev/src/cache_delete?key=lease")
    a1 = jget(f"/_dev/src/refresh_claim?key=lease&now={NOW}&lease=30")[1]
    a2 = jget(f"/_dev/src/refresh_claim?key=lease&now={NOW + 5}&lease=30")[1]
    held = jget(f"/_dev/src/refresh_claimed?key=lease&now={NOW + 5}")[1].get("claimed")
    a3 = jget(f"/_dev/src/refresh_claim?key=lease&now={NOW + 31}&lease=30")[1]
    t1, t2 = a1.get("token"), a3.get("token")
    ok("refresh lease is single-flight, expires, and gives each claim a new token",
       a1.get("claimed") is True and a2.get("claimed") is False and a2.get("token") is None and held is True
       and a3.get("claimed") is True and isinstance(t1, str) and isinstance(t2, str) and t1 != t2,
       (a1, a2, held, a3))
    # old token cannot release or write over the new lease/answer
    rel_old = jget(f"/_dev/src/refresh_release?key=lease&token={t1}&now={NOW + 32}")[1].get("released")
    still = jget(f"/_dev/src/refresh_claimed?key=lease&now={NOW + 32}")[1].get("claimed")
    put_old = jget(f"/_dev/src/stale_put_owned?key=lease&token={t1}&present=1&value=old&fresh_until={NOW + 100}&keep_until={NOW + 200}&expires_at={NOW + 200}&now={NOW + 32}")[1].get("stored")
    no_old = jget(f"/_dev/src/stale_get?key=lease&now={NOW + 32}")[1].get("entry")
    put_new = jget(f"/_dev/src/stale_put_owned?key=lease&token={t2}&present=1&value=new&fresh_until={NOW + 100}&keep_until={NOW + 200}&expires_at={NOW + 200}&now={NOW + 33}")[1].get("stored")
    got_new = jget(f"/_dev/src/stale_get?key=lease&now={NOW + 33}")[1].get("entry")
    fail_old = jget(f"/_dev/src/stale_failure_owned?key=lease&token={t1}&fail_until={NOW + 150}&now={NOW + 34}")[1].get("stored")
    got_after = jget(f"/_dev/src/stale_get?key=lease&now={NOW + 34}")[1].get("entry")
    ok("expired lease token cannot release, write, or fail over a newer claim's answer",
       rel_old is False and still is True and put_old is False and no_old is None and put_new is True
       and got_new and got_new.get("value") == "new" and fail_old is False and got_after
       and got_after.get("value") == "new" and got_after.get("present") is True and got_after.get("failed_until") == 0,
       (rel_old, still, put_old, no_old, put_new, got_new, fail_old, got_after))
    # current token failure keeps old value; release with current token works
    t3 = jget(f"/_dev/src/refresh_claim?key=lease&now={NOW + 40}&lease=30")[1].get("token")
    fail_new = jget(f"/_dev/src/stale_failure_owned?key=lease&token={t3}&fail_until={NOW + 160}&now={NOW + 40}")[1].get("stored")
    backed = jget(f"/_dev/src/stale_get?key=lease&now={NOW + 41}")[1].get("entry")
    t4 = jget(f"/_dev/src/refresh_claim?key=lease&now={NOW + 42}&lease=30")[1].get("token")
    rel_new = jget(f"/_dev/src/refresh_release?key=lease&token={t4}&now={NOW + 42}")[1].get("released")
    after_rel = jget(f"/_dev/src/refresh_claimed?key=lease&now={NOW + 42}")[1].get("claimed")
    ok("current token failure backs off keeping old value; own token releases",
       fail_new is True and backed and backed.get("value") == "new" and backed.get("failed_until") == NOW + 160
       and rel_new is True and after_rel is False, (fail_new, backed, t4, rel_new, after_rel))
    # cache prune removes expired rows
    pr = jget(f"/_dev/src/cache_prune?now={NOW + 5000}")[1].get("pruned", 0)
    e4 = jget(f"/_dev/src/stale_get?key=feed&now={NOW + 5000}")[1].get("entry")
    ok("cache_prune removes expired cache rows", pr >= 1 and e4 is None, (pr, e4))

    worker.stop(); worker = None
    ok("live worker stopped before starting fixture worker", True)

    # --- fixture mode: embedded cpu.json with D1-persisted writes -------------------------
    STATE.reset_data()
    worker2 = Server(port=PORT2, issuer=idp.issuer, seed_sql=seed_for("[1]"), hub_source="fixture")
    fadmin = Client(worker2)
    ok("fixture mode: admin signs in", login(worker2, fadmin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    fcsrf = cookie_of(fadmin, "csrftoken")
    def fget(path):
        r = fadmin.get(path)
        try: return r, r.json
        except Exception: return r, {"_raw": r.body}
    r, data = fget(f"/_dev/src/chores?today={TODAY}&now={NOW}")
    ids = [c["id"] for c in data.get("chores", [])]
    ok("fixture chores filter by project/today, include completed_today, sort and subtitle",
       r.status == 200 and ids == [453, 490, 523, 534, 9001, 9002, 9003, 9004, 9006, 9005]
       and data["chores"][0]["subtitle"].startswith("Weekly · since Monday")
       and data["chores"][0]["title"] == "Dust the shelves"
       and data["chores"][-1]["done"] is True and data["chores"][-1]["id"] == 9005, (ids, data.get("chores", [])[:1]))
    r, data = fget(f"/_dev/src/upcoming?today={TODAY}&until=2026-11-29&now={NOW}")
    ok("fixture upcoming chores are open, due after today through until",
       r.status == 200 and [(c["id"], c["due_date"]) for c in data.get("chores", [])] == [(491, "2026-11-26"), (9007, "2026-11-28")], data)
    r, data = fget(f"/_dev/src/workspaces?now={NOW}")
    ok("fixture workspaces is CPU id 4", data.get("workspaces") == [{"id": 4, "name": "CPU"}], data)
    r, data = fget(f"/_dev/src/projects?ws=4&now={NOW}")
    ok("fixture projects has Chores id 1", data.get("projects") == [{"id": 1, "name": "Chores", "color": ""}], data)
    r, data = fget(f"/_dev/src/assignees?ws=4&now={NOW}")
    ok("fixture assignees copies cpu.json people",
       [a["name"] for a in data.get("assignees", [])] == ["CrowderSoup", "Avery Jones", "Eloise Jones", "Rosa Jones"], data)

    # fixture complete persists in D1 across requests
    r = form_post(fadmin, "/_dev/src/complete", {"task_id": "9001"}, fcsrf)
    ok("fixture complete chore succeeds", r.status == 200 and r.json.get("ok") is True, r)
    r, data = fget(f"/_dev/src/chores?today={TODAY}&now={NOW}")
    c9001 = next((c for c in data.get("chores", []) if c["id"] == 9001), None)
    ids = [c["id"] for c in data.get("chores", [])]
    ok("fixture completion persists and moves chore to done group",
       c9001 is not None and c9001["done"] is True and ids[-2:] == [9001, 9005], (c9001, ids))
    r, err = fget(f"/_dev/src/chores?today={TODAY}&now={NOW}")
    r = form_post(fadmin, "/_dev/src/complete", {"task_id": "99999"}, fcsrf)
    ok("fixture unknown task is a SourceError", r.status == 502 and "no task 99999" in r.json.get("error", ""), (r.status, r.body))

    # fixture lists: index, read, add/uncheck persisted in D1
    r, data = fget(f"/_dev/src/list_index?now={NOW}")
    ok("fixture list index copies both lists",
       [x["title"] for x in data.get("lists", [])] == ["Grocery List", "Costco"], data)
    G1 = "aaaaaaaa-0000-4000-8000-000000000001"
    r, data = fget(f"/_dev/src/lists?ids={G1}&now={NOW}")
    ok("fixture list items keep checked states",
       r.status == 200 and [(i["id"], i["text"], i["checked"]) for i in data["lists"][0]["items"]] == [
           ("g1", "Milk", False), ("g2", "Bananas", False), ("g3", "Tortillas", False), ("g4", "Eggs", True),
           ("g5", "Shredded cheese", True), ("g6", "Apples", True), ("g7", "Bread", True)], data)
    r = form_post(fadmin, f"/_dev/src/add?list={G1}&now={NOW}", {"text": " milk "}, fcsrf)
    ok("fixture add matching open item returns it unchanged", r.status == 200 and r.json["item"] == {"id": "g1", "text": "Milk", "checked": False}, r)
    r = form_post(fadmin, f"/_dev/src/add?list={G1}&now={NOW}", {"text": "  apples "}, fcsrf)
    ok("fixture add matching checked item unchecks it", r.status == 200 and r.json["item"] == {"id": "g6", "text": "Apples", "checked": False}, r)
    r = form_post(fadmin, f"/_dev/src/add?list={G1}&now={NOW}", {"text": "  Butter   sticks "}, fcsrf)
    bid = r.json.get("item", {}).get("id", "") if r.status == 200 else ""
    ok("fixture add new item normalizes text and returns a 6-hex id",
       r.status == 200 and r.json["item"]["text"] == "Butter sticks" and r.json["item"]["checked"] is False and re.fullmatch(r"[0-9a-f]{6}", bid) is not None, r)
    r = form_post(fadmin, f"/_dev/src/add?list={G1}&now={NOW}", {"text": "butter sticks"}, fcsrf)
    ok("fixture added item persists and matches again without duplicate", r.status == 200 and r.json["item"]["id"] == bid, r)
    r, data = fget(f"/_dev/src/lists?ids={G1}&now={NOW}")
    items = data["lists"][0]["items"]
    ok("fixture list presents persisted uncheck and appended item once",
       next(i for i in items if i["id"] == "g6")["checked"] is False
       and [i for i in items if i["text"] == "Butter sticks"] == [{"id": bid, "text": "Butter sticks", "checked": False}], items)
finally:
    if worker: worker.stop()
    if worker2: worker2.stop()
    try: fake.shutdown(); fake.server_close()
    except Exception: pass
    idp.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S2 SOURCE CHECKS PASSED")
