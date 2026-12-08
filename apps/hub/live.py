"""Live updates: an event stream (SSE) that says when the hub changed.

A household's hub has a fingerprint: today's chores and their states, the
lists' items, the visible photos, the calendar (as cached, apps/calendars/agenda.py) and the board's revision. It's worked out at most
every FINGERPRINT_TTL seconds per household (cached, so every open screen
shares one look at vTodo and vJournal), and each stream sends `changed` when
it moves. The page then refreshes itself; it never gets the data this way.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time

from asgiref.sync import sync_to_async
from django.core.cache import cache
from django.db import close_old_connections
from django.http import StreamingHttpResponse

from apps.households.access import hub_access
from apps.photos.models import SlideshowPhoto
from apps.sources import SourceError, get_source

from .state import chores_for, today_for, visible_lists

log = logging.getLogger(__name__)

FINGERPRINT_TTL = 10
CHECK_SECONDS = 10
STREAM_SECONDS = 30 * 60  # then the browser reconnects (EventSource does it itself)


def compute_fingerprint(household) -> str:
    from apps.calendars.agenda import agenda_for

    parts = []
    source = get_source()
    try:
        # Fresh, and left in the read cache for the pages (apps/hub/state.py).
        chores = chores_for(household, source, today_for(household), fresh=True)
        parts.append(sorted((c.id, c.status, c.done, c.assignee_id) for c in chores))
    except SourceError:
        parts.append("chores?")
    try:
        parts.append([(lst.id, [(i.id, i.text, i.checked) for i in lst.items]) for lst in visible_lists(household, source, fresh=True)])
    except SourceError:
        parts.append("lists?")
    parts.append(list(SlideshowPhoto.objects.filter(household=household, is_hidden=False).values_list("pk", flat=True)))
    from apps.boards.models import Board

    parts.append(list(Board.objects.filter(household=household).values_list("pk", "revision")))
    # Only what's already cached and parsed: parsing every feed every
    # CHECK_SECONDS was a fifth of vHub's CPU. A stale feed is refreshed in
    # the background, and the stream sees its events on a later check.
    agenda = agenda_for(household, cached_only=True)
    parts.append([(d.date, [(e.title, e.start, e.end) for e in d.events]) for d in agenda.days])
    return hashlib.sha256(repr(parts).encode()).hexdigest()


_fp_locks: dict[int, threading.Lock] = {}
_fp_locks_guard = threading.Lock()


def _household_lock(household_id: int) -> threading.Lock:
    with _fp_locks_guard:
        lock = _fp_locks.get(household_id)
        if lock is None:
            lock = _fp_locks[household_id] = threading.Lock()
        return lock


def fingerprint(household) -> str:
    key = f"hub-fp:{household.pk}"
    value = cache.get(key)
    if value is not None:
        return value
    with _household_lock(household.pk):
        value = cache.get(key)
        if value is None:
            try:
                value = compute_fingerprint(household)
            finally:
                close_old_connections()
            cache.set(key, value, FINGERPRINT_TTL)
    return value


@hub_access
def events(request):
    household = request.household
    # Return the sync thread's DB connection now: this StreamingHttpResponse
    # stays open for STREAM_SECONDS before response.close() fires.
    close_old_connections()
    check = sync_to_async(fingerprint, thread_sensitive=False)

    async def stream():
        last = await check(household)
        yield "retry: 5000\n\n"
        started = time.monotonic()
        while time.monotonic() - started < STREAM_SECONDS:
            await asyncio.sleep(CHECK_SECONDS)
            try:
                current = await check(household)
            except Exception:
                log.exception("hub fingerprint failed")
                continue
            if current != last:
                last = current
                yield "event: changed\ndata: 1\n\n"
            else:
                yield ": still here\n\n"  # keeps proxies from closing a quiet stream

    response = StreamingHttpResponse(stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
