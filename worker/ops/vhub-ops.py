#!/usr/bin/env python3
"""Laptop commands replacing Django admin for vHub daily work.

Talks to protected POST /_ops/action with X-Ops-Key (OPS_KEY secret); 404 when empty/wrong.
Usage: python3 worker/ops/vhub-ops.py [--url URL] [--key-file FILE] <command> [args...]
"""
import argparse, json, os, sys, urllib.error, urllib.request

def call(url, key, op, body=None):
    payload = {"op": op, **(body or {})}
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url.rstrip("/") + "/_ops/action", data=data, method="POST", headers={"user-agent": "vhub-ops/1"})  # Cloudflare refuses Python's own name (403, error 1010)
    req.add_header("x-ops-key", key)
    req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try: return json.loads(raw)
        except Exception: raise SystemExit(f"ops failed: HTTP {e.code} {raw[:300]}")
    except Exception as e:
        raise SystemExit(f"ops failed: {e}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("VHUB_URL", "https://hub.crowder.cloud"))
    ap.add_argument("--key-file", default=os.environ.get("VHUB_OPS_KEY_FILE", ""))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list-users")
    p = sub.add_parser("list-households")
    p = sub.add_parser("list-members"); p.add_argument("household_id", type=int)
    p = sub.add_parser("list-devices"); p.add_argument("household_id", type=int, nargs="?", default=0)
    p = sub.add_parser("list-invites"); p.add_argument("household_id", type=int, nargs="?", default=0)
    p = sub.add_parser("link-account"); p.add_argument("user_id", type=int); p.add_argument("sub"); p.add_argument("--issuer", default="")
    p = sub.add_parser("unlink-account"); p.add_argument("user_id", type=int); p.add_argument("--issuer", default="")
    p = sub.add_parser("revoke-device"); p.add_argument("device_id", type=int)
    p = sub.add_parser("revoke-invite"); p.add_argument("invite_id", type=int)
    p = sub.add_parser("check-photos")  # is every photo's file in vUpload, after a restore
    args = ap.parse_args()
    key = os.environ.get("VHUB_OPS_KEY", "")
    if not key and args.key_file:
        key = open(os.path.expanduser(args.key_file)).read().strip()
    if not key:
        raise SystemExit("VHUB_OPS_KEY or --key-file is required")
    cmd = args.cmd
    body = {}
    if cmd in ("list-members", "list-devices", "list-invites"): body["household_id"] = args.household_id
    elif cmd in ("link-account", "unlink-account"):
        body["user_id"] = args.user_id
        if cmd == "link-account": body["sub"] = args.sub
        if getattr(args, "issuer", ""): body["issuer"] = args.issuer
    elif cmd == "revoke-device": body["device_id"] = args.device_id
    elif cmd == "revoke-invite": body["invite_id"] = args.invite_id
    out = call(args.url, key, cmd.replace("_", "-"), body)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if not out.get("ok"): sys.exit(1)

if __name__ == "__main__":
    main()
