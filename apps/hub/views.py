import logging

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from apps.households.access import hub_access
from apps.photos.models import SlideshowConfig, SlideshowPhoto
from apps.sources import SourceError, get_source

from .state import EVERYONE, chores_for, forget_reads, tiles_for, today_for, visible_lists

log = logging.getLogger(__name__)


def _theme(household, config):
    """("light" or "dark", the light spans as JSON for hub.js)."""
    import json

    from django.utils import timezone

    from .daylight import is_dark, light_spans

    now = timezone.now()
    spans = light_spans(household, now, config.night_start, config.night_end)
    as_ms = [[int(a.timestamp() * 1000), int(b.timestamp() * 1000)] for a, b in spans]
    return ("dark" if is_dark(spans, now) else "light"), json.dumps(as_ms)


def _hub_context(request, config=None, **extra):
    from .weather import weather_for

    config = config or SlideshowConfig.for_household(request.household)
    theme, light = _theme(request.household, config)
    return {
        "household": request.household,
        "theme": theme,
        "light_spans": light,
        "weather": weather_for(request.household),
        "config": config,
        "idle_after": int(request.GET.get("idle", 0)) or config.idle_after_seconds,
        "undo_seconds": settings.CHORE_UNDO_SECONDS,
        **extra,
    }


def _chores(request, fresh=False):
    """Today's chores, or [] and an error message if vTodo didn't answer."""
    today = today_for(request.household)
    try:
        return today, chores_for(request.household, get_source(), today, fresh), ""
    except SourceError as exc:
        log.warning("chores unavailable: %s", exc)
        return today, [], "Couldn't reach vTodo. Chores will be back shortly."


@hub_access
def home(request):
    source = get_source()
    today, chores, error = _chores(request)
    try:
        lists = visible_lists(request.household, source)
    except SourceError as exc:
        log.warning("lists unavailable: %s", exc)
        lists = []
    tiles = tiles_for(request.household, chores)
    from apps.boards.models import Board
    from apps.calendars.agenda import agenda_for

    board = Board.for_household(request.household)
    return render(
        request,
        "hub/home.html",
        _hub_context(
            request, today=today, tiles=tiles, lists=lists, agenda=agenda_for(request.household),
            board=board, board_strokes=list(board.visible_strokes()), error=error, screen="home",
        ),
    )


@hub_access
def week(request):
    from .state import week_for

    try:
        offset = max(0, min(4, int(request.GET.get("w", 0))))
    except ValueError:
        offset = 0
    today = today_for(request.household)
    w = week_for(request.household, get_source(), today, offset)
    return render(request, "hub/week.html", _hub_context(request, week=w, today=today, screen="week"))


@hub_access
def day(request, member_id=None):
    today, chores, error = _chores(request)
    tiles = tiles_for(request.household, chores)
    key = str(member_id) if member_id is not None else EVERYONE
    tile = next((t for t in tiles if t.key == key), None)
    if tile is None:
        member = request.household.members.filter(pk=member_id).first() if member_id else None
        if member is None and key != EVERYONE:
            raise Http404()
        # A person (or Everyone) with nothing due today.
        from .state import Tile

        tile = (
            Tile(str(member.pk), member.display_name, member.initial, member.color, [], member)
            if member
            else Tile(EVERYONE, "Everyone", "★", "#6E7A86", [])
        )
    return render(
        request,
        "hub/day.html",
        _hub_context(request, today=today, tile=tile, error=error, screen="day"),
    )


@require_POST
@hub_access
def complete_chore(request, task_id):
    """Called when a tap's Undo window has run out, so it's final: the
    hub never reopens a chore (a recurring one has spawned its next copy)."""
    today, chores, _ = _chores(request)
    if not any(c.id == task_id for c in chores):
        # Maybe new since the hub last looked.
        today, chores, _ = _chores(request, fresh=True)
    if not any(c.id == task_id for c in chores):
        # Not one of this household's chores for today (or already gone).
        raise Http404()
    try:
        get_source().complete_chore(request.household, task_id)
    except SourceError as exc:
        log.error("couldn't complete chore %s: %s", task_id, exc)
        return HttpResponse("vTodo didn't take it. Try again.", status=502)
    finally:
        forget_reads(request.household)
    return HttpResponse(status=204)


def _find_list(request, list_id, fresh=False):
    source = get_source()
    lists = visible_lists(request.household, source, fresh)
    current = next((lst for lst in lists if lst.id == str(list_id)), None)
    if current is None:
        raise Http404()
    return source, lists, current


@hub_access
def list_detail(request, list_id):
    try:
        _, lists, current = _find_list(request, list_id)
    except SourceError as exc:
        log.warning("lists unavailable: %s", exc)
        raise Http404() from exc
    return render(
        request,
        "hub/list.html",
        _hub_context(request, lists=lists, current=current, screen="list"),
    )


@require_POST
@hub_access
def add_item(request, list_id):
    source, lists, current = _find_list(request, list_id)
    text = (request.POST.get("text") or "").strip()[:200]
    error = ""
    if text:
        try:
            source.add_to_list(request.household, current.id, text)
        except SourceError as exc:
            log.error("couldn't add to list %s: %s", list_id, exc)
            error = "That didn't save. Try again."
        forget_reads(request.household)
        _, lists, current = _find_list(request, list_id, fresh=True)
    return render(request, "hub/_list_body.html", {"current": current, "error": error})


def _fresh_board(household):
    """The board's strokes, for a slide on the idle screen, if someone drew
    on it in the last day (a note left for the family); otherwise []."""
    import datetime as dt

    from django.utils import timezone

    from apps.boards.models import Board

    board = Board.objects.filter(household=household).first()
    if board is None or board.updated_at < timezone.now() - dt.timedelta(days=1):
        return []
    return list(board.visible_strokes())


@hub_access
def idle(request):
    config = SlideshowConfig.for_household(request.household)
    photos = list(
        SlideshowPhoto.objects.filter(household=request.household, is_hidden=False).order_by("-created_at")
    )
    today, chores, _ = _chores(request)
    next_up = next((c for c in chores if not c.done), None)
    return render(
        request,
        "hub/idle.html",
        # One SlideshowConfig for the page: _hub_context uses this one too.
        _hub_context(
            request,
            config=config,
            photos=photos,
            night=config.is_night(request.household),
            next_up=next_up,
            open_count=sum(1 for c in chores if not c.done),
            board_strokes=_fresh_board(request.household),
            screen="idle",
        ),
    )


@hub_access
def weather(request):
    from .weather import weather_for

    return render(request, "hub/_weather.html", {"weather": weather_for(request.household)})
