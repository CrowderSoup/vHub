#!/usr/bin/env python3
"""Give up a load that was started but never opened, so that load.py can load a newer export under
a new --run. Refused once the app has been opened, also after it was closed again; there is no
force option. The next load.py empties the half-loaded tables first. Requires the loader token."""
import argparse, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Caller, token_from

def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--url", required=True)
    ap.add_argument("--resolve", default="")
    ap.add_argument("--token-file", default=os.environ.get("LOADER_TOKEN_FILE", ""))
    ap.add_argument("--run", required=True, help="the started run to give up")
    args = ap.parse_args()
    token = token_from(args)
    if not token: raise SystemExit("a loader token is required (--token-file or LOADER_TOKEN)")
    c = Caller(args.url, args.resolve)
    st, data, text = c.json("GET", "/_load/status", headers={"x-loader-token": token})
    if st != 200 or not isinstance(data, dict) or data.get("service") != "vhub-worker":
        raise SystemExit(f"refusing: not the new vHub Worker (HTTP {st}: {text[:160]!r})")
    st, out, text = c.json("POST", "/_load/reset", headers={"x-loader-token": token}, body={"run": args.run})
    if st != 200 or not isinstance(out, dict) or out.get("ok") is not True or out.get("status") != "failed":
        raise SystemExit(f"reset refused: HTTP {st}: {text[:300]}")
    print(f"reset: run {args.run} given up; the app stays closed until a new run is loaded and opened")

if __name__ == "__main__":
    main()
