#!/usr/bin/env python3
"""Fetch and verify vHub's latest nightly export from the R2 bucket with the home server's
read-only backup settings. The Worker cron writes the export in vSuite common/backup/FORMAT.md
layout; this writes the local export root for move/restore.py.

Credentials come only from the environment (BACKUP_S3_ENDPOINT, BACKUP_S3_ACCESS_KEY_ID,
BACKUP_S3_SECRET_ACCESS_KEY, optional BACKUP_S3_REGION / BACKUP_S3_CA_FILE), never arguments.
The home server normally uses vSuite-blood/common/backup/backup.py; this helper uses that same
read-only client and fetch_verified_export code path.
"""
import argparse, os, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMMON = HERE.parents[2] / "vSuite-blood" / "common" / "backup"
sys.path.insert(0, str(COMMON))
try:
    import backup as common_backup
    import check_export
except ImportError as e:
    raise SystemExit(f"cannot import vSuite common backup tools from {COMMON}: {e}")


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False, description="Fetch and verify vHub's latest verified R2 nightly export")
    ap.add_argument("--out", required=True, help="local export root to write (contains exports/latest.json ...)")
    ap.add_argument("--bucket", default=os.environ.get("VHUB_BUCKET", "vhub-files"))
    ap.add_argument("--prefix", default="exports/")
    ap.add_argument("--endpoint", default=os.environ.get("BACKUP_S3_ENDPOINT", ""))
    ap.add_argument("--region", default=os.environ.get("BACKUP_S3_REGION", "auto"))
    ap.add_argument("--access-key-id", default=os.environ.get("BACKUP_S3_ACCESS_KEY_ID", ""))
    ap.add_argument("--secret-access-key", default=os.environ.get("BACKUP_S3_SECRET_ACCESS_KEY", ""))
    ap.add_argument("--ca-file", default=os.environ.get("BACKUP_S3_CA_FILE", ""))
    args = ap.parse_args()
    if not args.prefix.endswith("/"):
        args.prefix += "/"
    if not args.endpoint or not args.access_key_id or not args.secret_access_key:
        raise SystemExit("R2 read-only settings missing (BACKUP_S3_ENDPOINT / BACKUP_S3_ACCESS_KEY_ID / BACKUP_S3_SECRET_ACCESS_KEY)")
    try:
        s3 = common_backup.ReadOnlyS3(args.endpoint, args.access_key_id, args.secret_access_key, args.region, ca_file=args.ca_file or None)
        app = {"name": "vhub", "bucket": args.bucket, "export_prefix": args.prefix, "object_prefixes": [], "enabled": True}
        fetched = common_backup.fetch_verified_export(s3, app, args.prefix)
    except Exception as e:
        raise SystemExit(f"nightly export fetch failed: {e}")
    out = Path(args.out).resolve()
    for key, meta in fetched["files"].items():
        if not check_export.safe_key(key, args.prefix):
            raise SystemExit(f"nightly export refused unsafe key {key!r}")
        dest = out / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
        tmp.write_bytes(meta["bytes"])
        os.replace(tmp, dest)
    try:
        info = check_export.check_export_dir(out, args.prefix, "vhub")
    except Exception as e:
        raise SystemExit(f"nightly export check failed: {e}")
    if info["run"] != fetched["run"]:
        raise SystemExit("nightly export latest run changed while fetching")
    print(f"nightly export: run={info['run']} tables={info['tables']} rows={info['rows']} files={info['files']} -> {out}")


if __name__ == "__main__":
    main()
