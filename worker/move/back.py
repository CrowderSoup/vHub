#!/usr/bin/env python3
"""Bring changes made in the new vHub D1 since opening back to the old Django Postgres.

Starts by closing the new app (503, scheduled jobs and live alarms off). Dry run by default;
--apply writes ONE Postgres transaction, raises sequences, verifies afterwards. Never overwrites
or deletes an old row that also changed on the old side (conflict refuses). Lists what cannot go
back: new Antigen-only accounts cannot sign in on old Django (Pocket ID only), and images uploaded
to the new vUpload after opening are not in old vUpload; old sessions are untouched.
"""
import argparse, datetime as dt, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from spec import TABLE_SPECS, MOVE_ORDER, AUTO_TABLES, normalize, canonical_row, row_hash
from common import Caller, token_from

try:
    import psycopg
except ImportError:
    psycopg = None


def die(msg):
    print("back: " + str(msg), file=sys.stderr)
    raise SystemExit(1)


def d1_get_all(caller, token, kind, table=None, limit=500):
    out = []
    offset = 0
    while True:
        body = {"kind": kind, "offset": offset, "limit": limit}
        if table is not None: body["table"] = table
        st, data, text = caller.json("POST", "/_load/back_page", headers={"x-loader-token": token}, body=body)
        if st != 200 or not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("rows", data.get("sequences")), list):
            die(f"bad back_page {kind}/{table}: HTTP {st} {text[:300]}")
        if kind == "sequences":
            return data["sequences"]
        rows = data.get("rows")
        out.extend(rows)
        if data.get("done") is True or len(rows) == 0:
            return out
        offset += len(rows)


def d1_snapshot(caller, token):
    current = {}
    for t in MOVE_ORDER:
        cols = TABLE_SPECS[t]["columns"]
        pkcol = TABLE_SPECS[t]["pk"]
        pki = cols.index(pkcol)
        m = {}
        for item in d1_get_all(caller, token, "rows", t):
            vals = json.loads(item["row"])
            if not isinstance(vals, list) or len(vals) != len(cols):
                die(f"D1 row shape bad for {t} {item.get('pk')}")
            # The same form as the old rows and the opening hashes: the app writes JSON as "[1, 2]".
            vals = [normalize(TABLE_SPECS[t]["types"][cols[i]], v) for i, v in enumerate(vals)]
            pk = str(vals[pki])
            m[pk] = {"vals": vals, "hash": row_hash(canonical_row(vals))}
        current[t] = m
    expected = {}
    for item in d1_get_all(caller, token, "expected"):
        t = item.get("table_name")
        if t not in TABLE_SPECS: continue
        expected.setdefault(t, {})[str(item.get("pk_text"))] = item.get("hash")
    seq_rows = d1_get_all(caller, token, "sequences")
    d1seq = {r["name"]: int(r["seq"]) for r in seq_rows if isinstance(r, dict) and "name" in r}
    return current, expected, d1seq


def pg_snapshot(pg):
    current = {}
    with pg.cursor() as cur:
        cur.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='public' ORDER BY table_name, ordinal_position")
        lay = {}
        for tname, cname in cur.fetchall(): lay.setdefault(tname, []).append(cname)
        for t in MOVE_ORDER:
            spec = TABLE_SPECS[t]; cols = spec["columns"]; pk = spec["pk"]; pki = cols.index(pk)
            if set(lay.get(t, [])) != set(cols):
                die(f"old Postgres table {t} columns differ: {lay.get(t)}")
            sel = ", ".join('"' + c.replace('"', '""') + '"' for c in cols)
            cur.execute(f'SELECT {sel} FROM "{t}" ORDER BY "{pk}"')
            m = {}
            for raw in cur.fetchall():
                vals = [normalize(spec["types"][cols[i]], raw[i]) for i in range(len(cols))]
                pkv = str(vals[pki])
                m[pkv] = {"vals": vals, "hash": row_hash(canonical_row(vals))}
            current[t] = m
        seqs = {}
        for t in AUTO_TABLES:
            cur.execute("SELECT pg_get_serial_sequence(%s, 'id')", (t,))
            row = cur.fetchone()
            if not row or not row[0]:
                die(f"old Postgres has no sequence for {t}")
            seqname = row[0]
            cur.execute(f'SELECT last_value, is_called FROM "{seqname}"' if "." not in seqname else f"SELECT last_value, is_called FROM {seqname}")
            lv, called = cur.fetchone()
            floor = int(lv) if called else int(lv) - 1
            seqs[t] = {"name": seqname, "floor": floor, "last_value": int(lv), "is_called": bool(called)}
    return current, seqs


def pk_sort_key(pk):
    return (0, int(pk)) if str(pk).lstrip("-").isdigit() else (1, str(pk))


def plan_changes(d1, expected, old):
    plans = {t: {"insert": [], "update": [], "delete": []} for t in MOVE_ORDER}
    conflicts = []
    preserved_old = []
    for t in MOVE_ORDER:
        B = expected.get(t, {})
        D = d1.get(t, {})
        O = old.get(t, {})
        for pk in sorted(set(B) | set(D) | set(O), key=pk_sort_key):
            b = B.get(pk); d = D.get(pk); o = O.get(pk)
            dh = d["hash"] if d else None
            oh = o["hash"] if o else None
            dchanged = dh != b
            ochanged = oh != b
            if not dchanged:
                if ochanged: preserved_old.append((t, pk))
                continue
            if ochanged:
                if dh == oh:  # both sides reached the same content
                    continue
                if d is None and o is None:
                    continue
                conflicts.append({"table": t, "pk": pk, "new_side": "deleted" if d is None else "changed/added",
                                  "old_side": "deleted" if o is None else "changed/added"})
                continue
            if d is None:
                plans[t]["delete"].append(pk)
            elif o is None:
                plans[t]["insert"].append(pk)
            else:
                plans[t]["update"].append(pk)
    return plans, conflicts, preserved_old


def sql_parts(spec, values, include_pk=True):
    cols = spec["columns"]; types = spec["types"]
    if not include_pk:
        pk = spec["pk"]; keep = [i for i, c in enumerate(cols) if c != pk]
    else:
        keep = list(range(len(cols)))
    parts = []; params = []
    for i in keep:
        c = cols[i]; typ = types[c]; v = values[i]
        if v is None:
            parts.append("%s"); params.append(None); continue
        if typ == "bool": params.append(bool(v)); parts.append("%s")
        elif typ == "int": params.append(int(v)); parts.append("%s")
        elif typ == "real": params.append(float(v)); parts.append("%s")
        elif typ == "json": params.append(str(v)); parts.append("%s::jsonb")
        elif typ == "ts": params.append(str(v)); parts.append("%s::timestamptz")
        elif typ == "uuid": params.append(str(v)); parts.append("%s::uuid")
        elif typ == "time": params.append(str(v)); parts.append("%s::time")
        else: params.append(str(v)); parts.append("%s")
    return cols, keep, parts, params


def execute_plan(pg, d1, plans, d1seq, oldseq):
    raised = {}
    with pg.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL DEFERRED")
        def insert_or_update(t, pk, is_insert):
            spec = TABLE_SPECS[t]; vals = d1[t][pk]["vals"]; cols = spec["columns"]; pkcol = spec["pk"]
            cols_q = [f'"{c}"' for c in cols]
            cols_sql, keep, parts, params = sql_parts(spec, vals, include_pk=True)
            if is_insert:
                cur.execute(f'INSERT INTO "{t}" ({", ".join(cols_q)}) VALUES ({", ".join(parts)})', params)
            else:
                pk_i = cols.index(pkcol); pkv = vals[pk_i]
                cols_sql, keep, parts, params = sql_parts(spec, vals, include_pk=False)
                sets = ", ".join(f'"{cols[i]}" = {parts[j]}' for j, i in enumerate(keep))
                pk_typ = spec["types"][pkcol]
                cast = "::bigint" if pk_typ == "int" else ""
                cur.execute(f'UPDATE "{t}" SET {sets} WHERE "{pkcol}" = %s{cast}', params + [int(pk) if pk_typ == "int" else pk])
        # Deletes first: a member removed and invited again has a new row with the same person, and
        # one_membership_per_user allows only one of the two at a time.
        for t in reversed(MOVE_ORDER):
            spec = TABLE_SPECS[t]; pkcol = spec["pk"]; pk_typ = spec["types"][pkcol]
            cast = "::bigint" if pk_typ == "int" else ""
            for pk in plans[t]["delete"]:
                cur.execute(f'DELETE FROM "{t}" WHERE "{pkcol}" = %s{cast}', [int(pk) if pk_typ == "int" else pk])
        for t in MOVE_ORDER:
            for pk in plans[t]["insert"]: insert_or_update(t, pk, True)
            for pk in plans[t]["update"]: insert_or_update(t, pk, False)
        # Raise old sequences to at least the D1 sqlite_sequence floor and every row id present.
        for t in AUTO_TABLES:
            seq = oldseq[t]["name"]; old_floor = oldseq[t]["floor"]
            cur.execute(f'SELECT COALESCE(MAX(id), 0) FROM "{t}"')
            maxid = int(cur.fetchone()[0])
            target = max(old_floor, int(d1seq.get(t, 0)), maxid)
            if target > old_floor:
                cur.execute(f"SELECT setval('{seq}'::regclass, %s, true)", [target])
                raised[t] = {"from": old_floor, "to": target}
    return raised


def describe_cannot_go_back(d1, expected):
    def added(table):
        B = expected.get(table, {}); D = d1.get(table, {})
        return [(pk, D[pk]["vals"]) for pk in sorted(set(D) - set(B), key=pk_sort_key)]
    spec_u = TABLE_SPECS["users_user"]; cols_u = spec_u["columns"]
    new_users = []
    for pk, vals in added("users_user"):
        i = {c: vals[j] for j, c in enumerate(cols_u)}
        new_users.append({"id": int(i["id"]), "username": i["username"], "email": i["email"]})
    spec_d = TABLE_SPECS["devices_hubdevice"]; cols_d = spec_d["columns"]
    new_devices = []
    for pk, vals in added("devices_hubdevice"):
        i = {c: vals[j] for j, c in enumerate(cols_d)}
        new_devices.append({"id": int(i["id"]), "household_id": int(i["household_id"]), "name": i["name"]})
    spec_p = TABLE_SPECS["photos_slideshowphoto"]; cols_p = spec_p["columns"]
    new_photos = []
    for pk, vals in added("photos_slideshowphoto"):
        i = {c: vals[j] for j, c in enumerate(cols_p)}
        new_photos.append({"id": int(i["id"]), "household_id": int(i["household_id"]), "file_id": i["file_id"]})
    spec_s = TABLE_SPECS["socialaccount_socialaccount"]; cols_s = spec_s["columns"]
    new_links = []
    for pk, vals in added("socialaccount_socialaccount"):
        i = {c: vals[j] for j, c in enumerate(cols_s)}
        if i["provider"] != "pocketid" and i["provider"] != "google":
            new_links.append({"id": int(i["id"]), "provider": i["provider"], "user_id": int(i["user_id"])})
    can = {
        "new_antigen_only_accounts": [u for u in new_users if u["id"] not in {x["user_id"] for x in []}],
        "new_devices_paired_after_opening": new_devices,
        "new_photos_after_opening": new_photos,
        "new_antigen_links_not_used_by_old_django": new_links,
        "not_copied_runtime_tables": ["django_session (Website sessions don't move)", "devices_pairingrequest", "src_cache_*", "pair_failures", "move metadata"],
    }
    return can


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--url", required=True)
    ap.add_argument("--resolve", default="")
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    ap.add_argument("--token-file", default=os.environ.get("LOADER_TOKEN_FILE", ""))
    ap.add_argument("--apply", action="store_true", help="write to old Postgres in one transaction (default dry run)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.apply and args.dry_run: die("use --apply or --dry-run, not both")
    token = token_from(args)
    if not token: die("loader token required (--token-file or LOADER_TOKEN)")
    if not args.database_url: die("DATABASE_URL/--database-url for the old Postgres is required")
    if psycopg is None: die("psycopg is required (run with vHub's .venv Python)")
    caller = Caller(args.url, args.resolve)
    st, data, text = caller.json("GET", "/_load/status", headers={"x-loader-token": token})
    if st != 200 or not isinstance(data, dict) or data.get("service") != "vhub-worker":
        die(f"not the new vHub Worker (HTTP {st}: {text[:160]!r})")
    if data.get("status") == "open":
        stc, outc, textc = caller.json("POST", "/_load/close", headers={"x-loader-token": token}, body={})
        if stc != 200 or not isinstance(outc, dict) or not outc.get("ok"):
            die(f"could not close new app before back: HTTP {stc} {textc[:300]}")
        print("closed new app: normal requests 503, jobs and live alarms off")
        st, data, _ = caller.json("GET", "/_load/status", headers={"x-loader-token": token})
    if not (st == 200 and isinstance(data, dict) and data.get("status") == "closed"):
        die(f"new app must be open or closed to go back (status {data.get('status') if isinstance(data, dict) else '?'}); refusing")
    d1, expected, d1seq = d1_snapshot(caller, token)
    if not expected:
        # Without it a row deleted here looks like one the old side added, and would come back.
        die("this app has no record of what was moved into it (it came back from a backup); going back to the old server isn't possible any more")
    pg = psycopg.connect(args.database_url, autocommit=True)
    try:
        old, oldseq = pg_snapshot(pg)
        plans, conflicts, preserved = plan_changes(d1, expected, old)
        counts = {k: sum(len(plans[t][k]) for t in MOVE_ORDER) for k in ("insert", "update", "delete")}
        can = describe_cannot_go_back(d1, expected)
        print(f"back plan: add {counts['insert']} rows, update {counts['update']}, delete {counts['delete']}; conflicts {len(conflicts)}; old-side changes preserved {len(preserved)}")
        for t in MOVE_ORDER:
            for k in ("insert", "update", "delete"):
                if plans[t][k]:
                    print(f"PLAN {k} {t} {','.join(plans[t][k][:20])}{' ...' if len(plans[t][k]) > 20 else ''}")
        if conflicts:
            for c in conflicts: print(f"CONFLICT {c['table']} {c['pk']}: new side {c['new_side']}, old side {c['old_side']} changed since opening", file=sys.stderr)
            print("back: refusing; no old rows overwritten", file=sys.stderr)
            raise SystemExit(2)
        print("CANNOT GO BACK (listed):")
        print("  new Antigen-only accounts copied as rows but cannot sign in on old Django (Pocket ID only): " + json.dumps(can["new_antigen_only_accounts"], ensure_ascii=False))
        print("  devices paired after opening copied and work on old Django: " + json.dumps(can["new_devices_paired_after_opening"], ensure_ascii=False))
        print("  photos added after opening copied as metadata; their image bytes are only in new vUpload: " + json.dumps(can["new_photos_after_opening"], ensure_ascii=False))
        print("  new Antigen links are copied as rows but old Django does not use them for sign-in: " + json.dumps(can["new_antigen_links_not_used_by_old_django"], ensure_ascii=False))
        print("  not copied runtime tables: " + ", ".join(can["not_copied_runtime_tables"]))
        if not args.apply:
            print("back dry run: no old Postgres changes made")
            return
        raised = {}
        with pg.transaction():
            raised = execute_plan(pg, d1, plans, d1seq, oldseq)
        # Verify afterwards: old rows equal expected old-before with only new-side changes applied;
        # sequences raised; never overwrote old-side changed/added rows.
        old_after, seq_after = pg_snapshot(pg)
        problems = []
        for t in MOVE_ORDER:
            exp = dict(old[t])
            for pk in plans[t]["delete"]: exp.pop(pk, None)
            for pk in plans[t]["insert"] + plans[t]["update"]: exp[pk] = d1[t][pk]
            if set(old_after[t]) != set(exp):
                problems.append(f"{t}: row ids differ after back (missing={sorted(set(exp)-set(old_after[t]))[:5]}, extra={sorted(set(old_after[t])-set(exp))[:5]})")
            for pk, e in exp.items():
                got = old_after[t].get(pk)
                if not got or got["hash"] != e["hash"]:
                    problems.append(f"{t} {pk}: content differs after back")
        for t in AUTO_TABLES:
            fl = seq_after[t]["floor"]
            if fl < int(d1seq.get(t, 0)) or fl < max([0] + [int(pk) for pk in old_after[t] if str(pk).lstrip("-").isdigit()]):
                problems.append(f"{t}: sequence floor {fl} is lower than migrated/new ids or D1 seq {d1seq.get(t)}")
        if problems:
            for p in problems[:20]: print("VERIFY FAILED " + p, file=sys.stderr)
            raise SystemExit(1)
        print(f"back applied and verified: old Postgres now has {sum(len(old_after[t]) for t in MOVE_ORDER)} moved-table rows; sequences raised {json.dumps(raised, ensure_ascii=False)}")
    finally:
        pg.close()

if __name__ == "__main__":
    main()
