#!/usr/bin/env python3
"""The nightly export, now: for right after opening, so that nobody has to wait for 03:00 UTC with the backup and the names.
Asks the app for it (its minute timer makes it, with the same program as every night), waits until it is published, and then
checks what is in the bucket with vSuite-blood/common/backup/check_export.py. Only when that passes it ends with 0.

    export R2_ENDPOINT=... R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=...     # may read the app's bucket
    python3 worker/move/export_now.py --url https://ADDRESS [--resolve HOST:443:IP] --token-file FILE --bucket NAME

The app's answers never hold data; the export is read from the bucket, into memory only."""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "vSuite-blood/common/backup")]
from check_export import ExportError, check_export_files
from s3 import ReadOnlyS3, S3Error
from common import Caller, token_from

APP, PATH, KEY_HEADER, KEY_NAME = "vhub", "/_load/export_now", "x-loader-token", "LOADER_TOKEN"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    p.add_argument("--url", required=True); p.add_argument("--resolve", default=""); p.add_argument("--bucket", required=True)
    p.add_argument("--token-file", default="", help=f"or {KEY_NAME} in the environment")
    p.add_argument("--wait", type=int, default=20, help="minutes")
    a = p.parse_args(); key = token_from(a, KEY_NAME); caller = Caller(a.url, a.resolve)
    if not key: raise SystemExit(f"--token-file or {KEY_NAME} is needed")
    missing = [n for n in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY") if not os.environ.get(n)]
    if missing: raise SystemExit("missing in the environment: " + ", ".join(missing))
    s3 = ReadOnlyS3(os.environ["R2_ENDPOINT"], os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"], os.environ.get("R2_REGION", "auto"))
    until = time.time() + a.wait * 60

    def call(action):
        status, said, text = caller.json("POST", PATH, headers={KEY_HEADER: key}, body={"action": action})
        return status, said if isinstance(said, dict) else {}, text[:300]

    def read(name):
        got = s3.get(a.bucket, name)
        if got is None: raise S3Error(f"{a.bucket}/{name} is gone")
        return got["bytes"]

    def published():
        if not any(o["key"] == "exports/latest.json" for o in s3.list_all(a.bucket, "exports/latest.json")): return None
        return json.loads(read("exports/latest.json")).get("run")

    before = published()  # also: the key for the bucket works
    while True:
        status, said, text = call("ask")
        if status == 202: break
        if status != 409 or "running" not in text: raise SystemExit(f"{APP} refuses: HTTP {status} {text}")
        if time.time() > until: raise SystemExit("another export keeps running")
        print("an export is running already; asking again after it", flush=True); time.sleep(10)
    print("asked; it starts within a minute", flush=True)
    while True:
        time.sleep(3)
        status, said, text = call("state")  # one lost answer is no reason to stop
        if status == 200 and said.get("state") == "failed": raise SystemExit(f"the export failed: {said.get('error')}")
        if status == 200 and said.get("state") == "done": break
        if status in (403, 404): raise SystemExit(f"{APP} refuses: HTTP {status} {text}")
        if time.time() > until: raise SystemExit(f"not finished after {a.wait} minutes: HTTP {status} {text}")
    run = published()
    if run is None or run == before: raise SystemExit(f"the app says it is done, but the newest export in {a.bucket} is still {before}")
    files = {o["key"]: read(o["key"]) for o in s3.list_all(a.bucket, f"exports/{run}/")}
    files["exports/latest.json"] = read("exports/latest.json")
    info = check_export_files(files, "exports/", APP, run)
    print(f"export ok: {APP} run={info['run']} tables={info['tables']} rows={info['rows']} files={info['files']}")


if __name__ == "__main__":
    try: main()
    except (ExportError, S3Error) as e: sys.exit(f"export_now: {e}")
