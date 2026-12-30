"""Table definitions and canonical row helpers shared by the vHub move and nightly tools."""
import datetime as dt
import hashlib
import json
import re
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations"


def spec(columns, types, pk="id", auto=False):
    return {"columns": columns, "types": types, "pk": pk, "auto": auto}


TABLE_SPECS = {
    "users_user": spec(
        ["id", "password", "last_login", "is_superuser", "username", "first_name", "last_name", "email", "is_staff", "is_active", "date_joined"],
        dict(id="int", password="text", last_login="ts", is_superuser="bool", username="text", first_name="text", last_name="text", email="text", is_staff="bool", is_active="bool", date_joined="ts"),
        auto=True,
    ),
    "socialaccount_socialaccount": spec(
        ["id", "provider", "uid", "last_login", "date_joined", "extra_data", "user_id"],
        dict(id="int", provider="text", uid="text", last_login="ts", date_joined="ts", extra_data="json", user_id="int"),
        auto=True,
    ),
    "account_emailaddress": spec(
        ["id", "email", "verified", "primary", "user_id"],
        dict(id="int", email="text", verified="bool", primary="bool", user_id="int"),
        auto=True,
    ),
    "households_household": spec(
        ["id", "name", "slug", "timezone", "vtodo_workspace_id", "vtodo_chore_project_ids", "created_at", "fahrenheit", "latitude", "longitude", "place_name"],
        dict(id="int", name="text", slug="text", timezone="text", vtodo_workspace_id="int", vtodo_chore_project_ids="json", created_at="ts", fahrenheit="bool", latitude="real", longitude="real", place_name="text"),
        auto=True,
    ),
    "households_householdmember": spec(
        ["id", "household_id", "user_id", "display_name", "color", "role", "vtodo_assignee_id", "sort_order"],
        dict(id="int", household_id="int", user_id="int", display_name="text", color="text", role="text", vtodo_assignee_id="int", sort_order="int"),
        auto=True,
    ),
    "households_householdlist": spec(
        ["id", "household_id", "vjournal_list_id", "title_override", "sort_order", "is_hidden"],
        dict(id="int", household_id="int", vjournal_list_id="uuid", title_override="text", sort_order="int", is_hidden="bool"),
        auto=True,
    ),
    "households_householdinvite": spec(
        ["id", "household_id", "member_id", "display_name", "email", "role", "token", "invited_by_id", "created_at", "expires_at", "emailed_at", "accepted_at", "accepted_by_id"],
        dict(id="int", household_id="int", member_id="int", display_name="text", email="text", role="text", token="text", invited_by_id="int", created_at="ts", expires_at="ts", emailed_at="ts", accepted_at="ts", accepted_by_id="int"),
        auto=True,
    ),
    "photos_slideshowconfig": spec(
        ["household_id", "idle_after_seconds", "photo_interval_seconds", "night_start", "night_end"],
        dict(household_id="int", idle_after_seconds="int", photo_interval_seconds="int", night_start="time", night_end="time"),
        pk="household_id", auto=False,
    ),
    "photos_slideshowphoto": spec(
        ["id", "household_id", "uploaded_by_id", "file_id", "width", "height", "size", "is_hidden", "created_at"],
        dict(id="int", household_id="int", uploaded_by_id="int", file_id="text", width="int", height="int", size="int", is_hidden="bool", created_at="ts"),
        auto=True,
    ),
    "devices_hubdevice": spec(
        ["id", "household_id", "name", "token_hash", "approved_by_id", "approved_at", "last_seen_at", "revoked_at"],
        dict(id="int", household_id="int", name="text", token_hash="text", approved_by_id="int", approved_at="ts", last_seen_at="ts", revoked_at="ts"),
        auto=True,
    ),
    "boards_board": spec(
        ["id", "household_id", "title", "revision", "updated_at", "sort_order"],
        dict(id="int", household_id="int", title="text", revision="int", updated_at="ts", sort_order="int"),
        auto=True,
    ),
    "boards_stroke": spec(
        ["id", "board_id", "client_id", "points", "color", "width", "rev", "deleted_rev", "deleted_at", "clear_batch", "created_at", "member_id", "device_id"],
        dict(id="int", board_id="int", client_id="uuid", points="json", color="text", width="text", rev="int", deleted_rev="int", deleted_at="ts", clear_batch="uuid", created_at="ts", member_id="int", device_id="int"),
        auto=True,
    ),
    "calendars_calendarsource": spec(
        ["id", "household_id", "name", "url", "member_id", "created_at"],
        dict(id="int", household_id="int", name="text", url="text", member_id="int", created_at="ts"),
        auto=True,
    ),
}

MOVE_ORDER = [
    "users_user", "socialaccount_socialaccount", "account_emailaddress",
    "households_household", "households_householdmember", "households_householdlist",
    "households_householdinvite", "photos_slideshowconfig", "photos_slideshowphoto",
    "devices_hubdevice", "boards_board", "boards_stroke", "calendars_calendarsource",
]
AUTO_TABLES = [name for name, s in TABLE_SPECS.items() if s["auto"]]

BACKUP_ORDER = MOVE_ORDER + [
    "django_session", "devices_pairingrequest", "pair_failures",
    "src_cache_entries", "src_cache_generations", "src_fixture_task_overrides",
    "src_fixture_item_checked", "src_fixture_added_items",
    "vhub_move_state", "vhub_move_account_map",
]
BACKUP_SPECS = dict(TABLE_SPECS)
BACKUP_SPECS.update({
    "django_session": spec(["session_key", "session_data", "expire_date"], dict(session_key="text", session_data="text", expire_date="ts"), pk="session_key"),
    "devices_pairingrequest": spec(
        ["id", "device_code_hash", "user_code", "status", "pending_token", "device_id", "created_at", "expires_at"],
        dict(id="int", device_code_hash="text", user_code="text", status="text", pending_token="text", device_id="int", created_at="ts", expires_at="ts"), auto=True,
    ),
    "pair_failures": spec(["user_id", "failures", "expires_at"], dict(user_id="int", failures="int", expires_at="ts"), pk="user_id"),
    "src_cache_entries": spec(
        ["key", "value", "present", "fresh_until", "keep_until", "failed_until", "refresh_until", "refresh_token", "expires_at", "updated_at"],
        dict(key="text", value="text", present="int", fresh_until="int", keep_until="int", failed_until="int", refresh_until="int", refresh_token="text", expires_at="int", updated_at="int"), pk="key",
    ),
    "src_cache_generations": spec(["household_id", "generation"], dict(household_id="int", generation="int"), pk="household_id"),
    "src_fixture_task_overrides": spec(["household_id", "task_id", "status", "completed_today"], dict(household_id="int", task_id="int", status="text", completed_today="int"), pk="household_id"),
    "src_fixture_item_checked": spec(["household_id", "list_id", "item_id", "checked"], dict(household_id="int", list_id="text", item_id="text", checked="int"), pk="household_id"),
    "src_fixture_added_items": spec(["household_id", "list_id", "item_id", "text", "sort_order"], dict(household_id="int", list_id="text", item_id="text", text="text", sort_order="int"), pk="household_id"),
    "vhub_move_state": spec(
        ["id", "status", "run", "manifest_hash", "tables_json", "detail", "updated_at"],
        dict(id="int", status="text", run="text", manifest_hash="text", tables_json="text", detail="text", updated_at="text"), pk="id",
    ),
    "vhub_move_account_map": spec(
        ["account_id", "kind", "issuer", "sub", "updated_at"],
        dict(account_id="int", kind="text", issuer="text", sub="text", updated_at="text"), pk="account_id",
    ),
})

TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)?$")


def iso_utc(v):
    if isinstance(v, dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=dt.timezone.utc)
        else:
            v = v.astimezone(dt.timezone.utc)
        base = v.strftime("%Y-%m-%dT%H:%M:%S")
        if v.microsecond:
            base += ".%06d" % v.microsecond
        return base + "+00:00"
    if isinstance(v, str):
        s = v.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        if not TS_RE.match(s):
            return s
        try:
            parsed = dt.datetime.fromisoformat(s)
        except ValueError:
            return s
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        else:
            parsed = parsed.astimezone(dt.timezone.utc)
        base = parsed.strftime("%Y-%m-%dT%H:%M:%S")
        if parsed.microsecond:
            base += ".%06d" % parsed.microsecond
        return base + "+00:00"
    return v


def normalize(kind, v):
    if v is None:
        return None
    if kind == "int":
        return int(v)
    if kind == "bool":
        if isinstance(v, str):
            return 1 if v.strip().lower() in ("1", "t", "true", "y", "yes") else 0
        return 1 if v else 0
    if kind == "real":
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                return v
        return float(v)
    if kind == "ts":
        return iso_utc(v)
    if kind == "time":
        if isinstance(v, dt.time):
            return v.isoformat()
        return str(v)
    if kind == "uuid":
        if isinstance(v, uuid.UUID):
            return str(v).lower()
        if isinstance(v, (bytes, bytearray)) and len(v) == 16:
            return str(uuid.UUID(bytes=bytes(v))).lower()
        s = str(v).lower()
        if re.fullmatch(r"[0-9a-f]{32}", s):
            return f"{s[0:8]}-{s[8:12]}-{s[12:16]}-{s[16:20]}-{s[20:32]}"
        try:
            return str(uuid.UUID(s)).lower()
        except ValueError:
            return s
    if kind == "json":
        val = v
        if isinstance(v, str):
            try:
                val = json.loads(v)
            except Exception:
                return v
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return str(v)


def canonical_row(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def row_hash(canonical):
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def pk_text(v):
    if v is None:
        return ""
    return str(v)


def check_mapping_file(mapping_path, issuer_default="https://id.crowder.cloud"):
    data = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    issuer_top = issuer_default
    entries = []
    if isinstance(data, dict) and "accounts" in data:
        issuer_top = data.get("issuer") or issuer_top
        entries = list(data.get("accounts") or [])
    elif isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, dict):
                e = dict(v)
                e.setdefault("account_id", int(k) if str(k).isdigit() else k)
                entries.append(e)
            elif v is None or v is True or str(v).lower() in ("", "none", "null", "unlinked", "no_link"):
                entries.append({"account_id": int(k) if str(k).isdigit() else k, "unlinked": True})
            else:
                entries.append({"account_id": int(k) if str(k).isdigit() else k, "sub": str(v)})
    else:
        raise ValueError("mapping file must be JSON object or array")
    rows = []
    seen = set()
    seen_subs = set()
    for idx, e in enumerate(entries):
        if not isinstance(e, dict):
            raise ValueError(f"mapping entry {idx} is not an object")
        aid = e.get("account_id", e.get("id", e.get("user_id")))
        if aid is None or not str(aid).lstrip("-").isdigit() or int(aid) <= 0:
            raise ValueError(f"mapping entry {idx}: account_id must be a positive integer")
        aid = int(aid)
        if aid in seen:
            raise ValueError(f"mapping entry {idx}: account {aid} appears twice")
        seen.add(aid)
        unlinked = bool(e.get("unlinked") or e.get("no_link") or e.get("no-link") or e.get("link") is False)
        sub = e.get("sub", e.get("antigen_sub", e.get("uid", "")))
        if unlinked and sub:
            raise ValueError(f"mapping entry {idx}: account {aid} is both linked and unlinked")
        if unlinked or not str(sub or "").strip():
            if not unlinked:
                raise ValueError(f"mapping entry {idx}: account {aid} has no sub (use unlinked: true to leave it unlinked)")
            rows.append({"account_id": aid, "kind": "unlinked", "issuer": "", "sub": ""})
        else:
            iss = e.get("issuer") or issuer_top
            sub_s = str(sub).strip()
            key = (iss, sub_s)
            if key in seen_subs:
                raise ValueError(f"mapping entry {idx}: duplicate issuer/sub {key}")
            seen_subs.add(key)
            rows.append({"account_id": aid, "kind": "linked", "issuer": iss, "sub": sub_s})
    rows.sort(key=lambda r: r["account_id"])
    return rows


def mapping_rows(mapping_path, issuer_default="https://id.crowder.cloud"):
    rows = check_mapping_file(mapping_path, issuer_default)
    return [[r["account_id"], r["kind"], r["issuer"], r["sub"]] for r in rows], [row_hash(canonical_row([r["account_id"], r["kind"], r["issuer"], r["sub"]])) for r in rows]
