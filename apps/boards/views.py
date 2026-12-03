"""The Board screen and the calls static/hub/board.js makes.

Writes are form posts (csrfmiddlewaretoken plus fields) rather than JSON
bodies, so a send that's still waiting when the page goes away can go with
navigator.sendBeacon, which can't set headers. Only vHub's own database is
involved: nothing here reaches vTodo or vJournal.
"""

import json
import uuid

from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from apps.households.access import hub_access

from .models import COLORS, HEIGHT, MAX_POINTS, WIDTH, WIDTHS, Board, BoardFull

# The swatches, in the order board.html shows them.
COLOR_NAMES = {"ink": "Ink", "teal": "Teal", "success": "Green", "marigold": "Yellow", "copper": "Orange", "danger": "Red"}
FULL = "The board is full. Clear it or rub some out to keep drawing."


def _board(request):
    return Board.for_household(request.household)


def _ids(request):
    ids = []
    for raw in (request.POST.get("ids") or "").split(","):
        try:
            ids.append(uuid.UUID(raw.strip()))
        except ValueError:
            continue
    if not ids or len(ids) > 500:
        raise Http404()
    return ids


def _parse_stroke(raw):
    """(client_id, points, color, width) from board.js, or None if it's not a stroke."""
    try:
        data = json.loads(raw or "")
        client_id = uuid.UUID(str(data["id"]))
        points = data["p"]
        color, width = data.get("c", "ink"), data.get("w", "pen")
    except (ValueError, KeyError, TypeError):
        return None
    if color not in COLORS or width not in WIDTHS:
        return None
    if not isinstance(points, list) or not 2 <= len(points) <= MAX_POINTS * 2 or len(points) % 2:
        return None
    clean = []
    for i, v in enumerate(points):
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return None
        limit = WIDTH if i % 2 == 0 else HEIGHT
        clean.append(max(0, min(limit, round(v))))
    return client_id, clean, color, width


@hub_access
def board(request):
    from apps.hub.views import _hub_context

    b = _board(request)
    strokes = [s.as_json() for s in b.visible_strokes()]
    return render(
        request,
        "hub/board.html",
        _hub_context(
            request,
            board=b,
            colors=[(c, COLOR_NAMES[c]) for c in COLORS],
            board_data={"revision": b.revision, "strokes": strokes, "restorable": bool(b.last_cleared())},
            screen="board",
        ),
    )


@require_POST
@hub_access
def add_stroke(request):
    parsed = _parse_stroke(request.POST.get("stroke"))
    if parsed is None:
        return HttpResponse("Not a stroke.", status=400)
    client_id, points, color, width = parsed
    try:
        stroke = _board(request).add_stroke(
            client_id, points, color, width, member=request.membership, device=request.device
        )
    except BoardFull:
        return HttpResponse(FULL, status=409)
    # Its revision: board.js clears up to the newest stroke it has shown.
    return JsonResponse({"rev": stroke.rev})


@require_POST
@hub_access
def delete_strokes(request):
    _board(request).delete_strokes(_ids(request))
    return HttpResponse(status=204)


@require_POST
@hub_access
def restore_strokes(request):
    try:
        _board(request).restore_strokes(_ids(request))
    except BoardFull:
        return HttpResponse(FULL, status=409)
    return HttpResponse(status=204)


@require_POST
@hub_access
def clear(request):
    """Sent once the Clear's Undo window has run out (static/hub/hub.js)."""
    try:
        upto = int(request.GET.get("upto") or request.POST.get("upto"))
    except (TypeError, ValueError):
        return HttpResponse("Which revision?", status=400)
    _board(request).clear(upto)
    return HttpResponse(status=204)


@require_POST
@hub_access
def restore_cleared(request):
    try:
        _board(request).restore_cleared()
    except BoardFull:
        return HttpResponse(FULL, status=409)
    return HttpResponse(status=204)


@require_GET
@hub_access
def changes(request):
    """What changed since revision `since`: strokes added (or brought back)
    and the ids of strokes taken off. 204 if nothing did."""
    b = _board(request)
    try:
        since = int(request.GET.get("since", 0))
    except ValueError:
        since = 0
    if since == b.revision:
        return HttpResponse(status=204)
    full = since > b.revision  # the board was reset under us: send the lot
    if full:
        since = 0
    added = [s.as_json() for s in b.strokes.filter(rev__gt=since, deleted_rev__isnull=True).order_by("rev", "id")]
    deleted = [str(i) for i in b.strokes.filter(deleted_rev__gt=since).values_list("client_id", flat=True)]
    return JsonResponse(
        {
            "revision": b.revision,
            "added": added,
            "deleted": deleted,
            "full": full,
            "restorable": bool(b.last_cleared()),
        }
    )
