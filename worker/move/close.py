#!/usr/bin/env python3
"""Close the new vHub app for rollback: 503 for normal requests, scheduled jobs and live alarms off.
Requires the loader token (file or LOADER_TOKEN) and the new Worker's identity marker."""
import argparse, json, sys, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Caller, token_from

def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--url", required=True)
    ap.add_argument("--resolve", default="")
    ap.add_argument("--token-file", default=os.environ.get("LOADER_TOKEN_FILE", ""))
    args = ap.parse_args()
    token = token_from(args)
    if not token: raise SystemExit("a loader token is required (--token-file or LOADER_TOKEN)")
    c = Caller(args.url, args.resolve)
    st, data, text = c.json("GET", "/_load/status", headers={"x-loader-token": token})
    if st != 200 or not isinstance(data, dict) or data.get("service") != "vhub-worker":
        raise SystemExit(f"refusing: not the new vHub Worker (HTTP {st}: {text[:160]!r})")
    if data.get("status") == "closed":
        # Still call close to repair any missing guard trigger; harmless and idempotent.
        c.json("POST", "/_load/close", headers={"x-loader-token": token}, body={})
        print("closed: already closed"); return
    st, out, text = c.json("POST", "/_load/close", headers={"x-loader-token": token}, body={})
    if st != 200 or not isinstance(out, dict) or not out.get("ok"):
        raise SystemExit(f"close refused: HTTP {st}: {text[:300]}")
    st2, stdata, _ = c.json("GET", "/_load/status", headers={"x-loader-token": token})
    st3, page, _ = c.json("GET", "/hub/")
    print(f"closed: status={out.get('status')} open={stdata.get('open') if isinstance(stdata, dict) else '?'} page_http={st3}")
    if st2 != 200 or not isinstance(stdata, dict) or stdata.get("status") != "closed" or stdata.get("open") is not False or st3 != 503:
        raise SystemExit("close did not take effect")

if __name__ == "__main__":
    main()
