"""Hub settings (admins): where chores come from in vTodo, who's who, which
vJournal lists show and in what order, and where the weather is for.

The choices come from vTodo and vJournal through apps.sources, as vHub's own
tokens see them, so a workspace or list vHub can't see isn't offered.
"""

from __future__ import annotations

import logging
import re

import requests
from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render

from apps.sources import SourceError, get_source

from .access import admin_required, household_required
from .models import HouseholdList, HouseholdMember

log = logging.getLogger(__name__)

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
# Member colours to pick from (readable white-on-colour, distinct on the hub).
PALETTE = ["#0F766E", "#C3722C", "#7C5CC4", "#D0507A", "#2F6FB5", "#5E8C31", "#B8892B", "#8A5A44", "#4B5563"]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _catalog(source, workspace_id):
    """What vTodo offers for a workspace, or an error message."""
    try:
        workspaces = source.workspaces()
        projects = source.projects(workspace_id) if workspace_id else []
        people = source.assignees(workspace_id) if workspace_id else []
        return workspaces, projects, people, ""
    except (SourceError, AttributeError) as exc:
        log.warning("vTodo catalog unavailable: %s", exc)
        return [], [], [], "Couldn't reach vTodo just now, so its workspaces and projects aren't listed."


@household_required
@admin_required
def hub_settings(request):
    hh = request.household
    source = get_source()

    if request.method == "POST":
        op = request.POST.get("op")
        handler = OPS.get(op)
        if handler is not None:
            return handler(request, hh, source)
        return redirect("hub-settings")

    # ?workspace= previews another workspace's projects before saving.
    workspace_id = _int(request.GET.get("workspace")) or hh.vtodo_workspace_id
    workspaces, projects, people, vtodo_error = _catalog(source, workspace_id)
    chosen = set(hh.vtodo_chore_project_ids or []) if workspace_id == hh.vtodo_workspace_id else set()
    for p in projects:
        p["checked"] = p["id"] in chosen

    rows = {str(r.vjournal_list_id): r for r in hh.lists.all()}
    lists_error = ""
    try:
        index = source.list_index(hh)
    except SourceError as exc:
        log.warning("vJournal list index unavailable: %s", exc)
        index, lists_error = [], "Couldn't reach vJournal just now, so only the lists already on the hub are shown."
    lists = []
    for e in index:
        row = rows.get(e["id"])
        lists.append(
            {
                "id": e["id"],
                "title": e["title"],
                "owner": e["owner"],
                "shown": bool(row and not row.is_hidden),
                "name": row.title_override if row else "",
                "order": row.sort_order if row else 99,
            }
        )
    seen = {e["id"] for e in index}
    for key, row in rows.items():
        if key not in seen:
            lists.append({"id": key, "title": row.title_override or "A list vHub can't open", "owner": "",
                          "shown": not row.is_hidden, "name": row.title_override, "order": row.sort_order,
                          "missing": True})
    lists.sort(key=lambda x: (not x["shown"], x["order"], x["title"].casefold()))

    places = request.session.pop("place_results", None)
    return render(
        request,
        "households/settings.html",
        {
            "household": hh,
            "workspaces": workspaces,
            "workspace_id": workspace_id,
            "workspace_changed": workspace_id != hh.vtodo_workspace_id,
            "projects": projects,
            "people": people,
            "vtodo_error": vtodo_error,
            "members": list(hh.members.select_related("user")),
            "roles": HouseholdMember.Role.choices,
            "palette": PALETTE,
            "lists": lists,
            "lists_error": lists_error,
            "places": places,
        },
    )


def _save_chores(request, hh, source):
    workspace_id = _int(request.POST.get("workspace"))
    projects = sorted({p for p in (_int(v) for v in request.POST.getlist("projects")) if p})
    if not workspace_id:
        messages.error(request, "Pick a vTodo workspace.")
        return redirect("hub-settings")
    if not projects:
        messages.error(request, "Pick at least one project, or every task in the workspace would show as a chore.")
        return redirect(f"/household/settings/?workspace={workspace_id}#chores")
    try:
        offered_ws = {w["id"] for w in source.workspaces()}
        offered_projects = {p["id"] for p in source.projects(workspace_id)}
    except SourceError as exc:
        log.warning("vTodo catalog unavailable: %s", exc)
        messages.error(request, "Couldn't reach vTodo to check that. Try again.")
        return redirect("hub-settings")
    if workspace_id not in offered_ws or not set(projects) <= offered_projects:
        messages.error(request, "vHub can't see that workspace or project in vTodo.")
        return redirect("hub-settings")
    moved = workspace_id != hh.vtodo_workspace_id
    hh.vtodo_workspace_id = workspace_id
    hh.vtodo_chore_project_ids = projects
    hh.save(update_fields=["vtodo_workspace_id", "vtodo_chore_project_ids"])
    note = " Check who's who under People: vTodo people differ between workspaces." if moved else ""
    messages.success(request, f"Saved. The hub shows chores from {len(projects)} project{'s' if len(projects) != 1 else ''}.{note}")
    return redirect("hub-settings")


def _clean_member_fields(request, prefix=""):
    name = " ".join(request.POST.get(f"{prefix}name", "").split())[:40]
    color = request.POST.get(f"{prefix}color", "")
    assignee = _int(request.POST.get(f"{prefix}assignee"))
    return name, (color if HEX.match(color) else None), assignee


def _save_people(request, hh, source):
    members = {str(m.pk): m for m in hh.members.all()}
    with transaction.atomic():
        for order, pk in enumerate(request.POST.getlist("member")):
            m = members.get(pk)
            if m is None:
                continue
            name, color, assignee = _clean_member_fields(request, f"m{pk}-")
            if name:
                m.display_name = name
            if color:
                m.color = color.upper()
            m.vtodo_assignee_id = assignee
            m.sort_order = order
            m.save(update_fields=["display_name", "color", "vtodo_assignee_id", "sort_order"])
    messages.success(request, "People saved.")
    return redirect("/household/settings/#people")


def _add_member(request, hh, source):
    name, color, assignee = _clean_member_fields(request)
    role = request.POST.get("role")
    if not name:
        messages.error(request, "Give them a name.")
        return redirect("/household/settings/#people")
    if role not in HouseholdMember.Role.values:
        role = HouseholdMember.Role.KID
    last = hh.members.order_by("-sort_order").first()
    HouseholdMember.objects.create(
        household=hh, display_name=name, role=role, color=(color or PALETTE[hh.members.count() % len(PALETTE)]).upper(),
        vtodo_assignee_id=assignee, sort_order=(last.sort_order + 1) if last else 0,
    )
    hint = " Invite them from the Household page so they can sign in." if role != HouseholdMember.Role.KID else ""
    messages.success(request, f"Added {name}.{hint}")
    return redirect("/household/settings/#people")


def _remove_member(request, hh, source):
    m = hh.members.filter(pk=_int(request.POST.get("member"))).first()
    if m is None:
        return redirect("/household/settings/#people")
    if m.user_id == request.user.pk:
        messages.error(request, "You can't remove yourself.")
    elif m.role == HouseholdMember.Role.ADMIN and not hh.members.filter(role="admin").exclude(pk=m.pk).exists():
        messages.error(request, "The household needs another admin first.")
    else:
        m.delete()
        messages.success(request, f"Removed {m.display_name}. Their chores show on Everyone now.")
    return redirect("/household/settings/#people")


def _save_lists(request, hh, source):
    try:
        offered = {e["id"] for e in source.list_index(hh)}
    except SourceError:
        offered = None  # Can't check: keep only lists already configured.
    existing = {str(r.vjournal_list_id): r for r in hh.lists.all()}
    shown = set(request.POST.getlist("shown"))
    with transaction.atomic():
        for order, list_id in enumerate(request.POST.getlist("list")):
            if list_id not in existing and (offered is None or list_id not in offered):
                continue
            name = " ".join(request.POST.get(f"l{list_id}-name", "").split())[:80]
            row = existing.get(list_id)
            if row is None:
                if list_id not in shown:
                    continue  # Not on the hub before, still not: nothing to keep.
                row = HouseholdList(household=hh, vjournal_list_id=list_id)
            row.title_override = name
            row.is_hidden = list_id not in shown
            row.sort_order = order
            row.save()
    messages.success(request, "Lists saved.")
    return redirect("/household/settings/#lists")


def _find_place(request, hh, source):
    from apps.hub.weather import find_places

    query = request.POST.get("place", "")
    try:
        found = find_places(query)
    except requests.RequestException as exc:
        log.warning("geocoding failed: %s", exc)
        messages.error(request, "Couldn't look that up just now. Try again.")
        return redirect("/household/settings/#weather")
    if not found:
        messages.error(request, f"No town called “{query.strip()}” found.")
    request.session["place_results"] = found
    return redirect("/household/settings/#weather")


def _set_place(request, hh, source):
    try:
        lat = float(request.POST["latitude"])
        lon = float(request.POST["longitude"])
    except (KeyError, ValueError):
        return redirect("/household/settings/#weather")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return redirect("/household/settings/#weather")
    hh.latitude, hh.longitude = lat, lon
    hh.place_name = request.POST.get("label", "")[:120]
    hh.save(update_fields=["latitude", "longitude", "place_name"])
    messages.success(request, f"Weather is for {hh.place_name or 'there'} now.")
    return redirect("/household/settings/#weather")


def _save_weather(request, hh, source):
    if request.POST.get("clear"):
        hh.latitude = hh.longitude = None
        hh.place_name = ""
        hh.save(update_fields=["latitude", "longitude", "place_name"])
        messages.success(request, "Weather is off.")
    else:
        hh.fahrenheit = request.POST.get("unit") != "C"
        hh.save(update_fields=["fahrenheit"])
        messages.success(request, f"Temperatures in °{'F' if hh.fahrenheit else 'C'}.")
    return redirect("/household/settings/#weather")


OPS = {
    "save_chores": _save_chores,
    "save_people": _save_people,
    "add_member": _add_member,
    "remove_member": _remove_member,
    "save_lists": _save_lists,
    "find_place": _find_place,
    "set_place": _set_place,
    "save_weather": _save_weather,
}
