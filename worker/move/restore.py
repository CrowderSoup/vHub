#!/usr/bin/env python3
"""vHub back from the backup alone, into a new, empty D1 and bucket. The form, the runbook and what it checks are in
vSuite-blood/common/backup/README.md, "Restoring an app to Cloudflare"; what is vHub's own is in port/RESTORE.md.

    python3 worker/move/restore.py --backup FOLDER --target d1=ID,bucket=NAME [--identity KEY]

(restore_local.py is something else: it only checks an export, by loading it into a SQLite file on this computer.)
"""
import os, sys

WORKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(WORKER)), "vSuite-blood/common/backup"))
import restore


class VHub(restore.App):
    name, worker, env = "vhub", WORKER, {"VHUB_DEV": "1"}
    marker = "vhub_move_state"

    def rows(self, tables):
        rows = {t: r for t, r in tables.items() if t != "sequences"}
        # The nightly job only runs in an open app. Anything else isn't an export to open an app with.
        if [r["status"] for r in rows[self.marker]] != ["open"]: raise restore.RestoreError("the export isn't of an open vHub")
        return rows

    def sequences(self, tables):
        return {s["name"].removesuffix("_id_seq"): s["last_value"] - (0 if s["is_called"] else 1) for s in tables["sequences"]}

    def objects(self, tables):
        # vHub's bucket only has its exports. The photos are vUpload's: port/RESTORE.md, "check-photos".
        return {}


if __name__ == "__main__": sys.exit(restore.main(VHub()))
