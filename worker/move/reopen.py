#!/usr/bin/env python3
"""Reopen the new vHub after an explicit close, in one atomic batch (clear status and drop exactly
the _vhub_closed_* guard triggers). Existing triggers and tables are untouched; initial open still
move/open.py (which verifies). Idempotent, also after a lost answer. Requires the loader token."""
import argparse, json, sys, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Caller, token_from

def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--url", required=True)
    ap.add_argument("--resolve", default="")
    ap.add_argument("--token-file", default=os.environ.get("LOADER_TOKEN_FILE", ""))
    ap.add_argument("--run", default="")
    args = ap.parse_args()
    token = token_from(args)
    if not token: raise SystemExit("a loader token is required (--token-file or LOADER_TOKEN)")
    c = Caller(args.url, args.resolve)
    st, data, text = c.json("GET", "/_load/status", headers={"x-loader-token": token})
    if st != 200 or not isinstance(data, dict) or data.get("service") != "vhub-worker":
        raise SystemExit(f"refusing: not the new vHub Worker (HTTP {st}: {text[:160]!r})")
    if data.get("status") == "open":
        print("reopened: already open"); return
    body = {"run": args.run} if args.run else {}
    st, out, text = c.json("POST", "/_load/reopen", headers={"x-loader-token": token}, body=body)
    if st != 200 or not isinstance(out, dict) or not out.get("ok") or out.get("status") != "open":
        raise SystemExit(f"reopen refused: HTTP {st}: {text[:300]}")
    st2, stdata, _ = c.json("GET", "/_load/status", headers={"x-loader-token": token})
    st3, page, _ = c.json("GET", "/hub/")
    print(f"reopened: status={out.get('status')} open={stdata.get('open') if isinstance(stdata, dict) else '?'} page_http={st3}")
    if st2 != 200 or not isinstance(stdata, dict) or stdata.get("status") != "open" or stdata.get("open") is not True or st3 == 503:
        raise SystemExit("reopen did not take effect")

if __name__ == "__main__":
    main()
