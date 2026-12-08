"""Refreshing cached outside data (calendar feeds, weather) off the request.

vHub is one uvicorn process with no task queue (Dockerfile, config/deploy.yml),
and Django's cache is that process's memory, so a refresh is a job on a small
thread pool here. A screen asking for a stale copy gets it at once and the
refresh happens behind it (stale-while-revalidate); only a cold cache waits
for the outside service.

`refresh(key, fn, *args)` runs fn once per key at a time in the background: a
second ask while one is running is dropped. `run_once(key, fn, *args)` does the
same synchronously and joins an already-running refresh of `key` (or claims a
queued one) so foreground and background callers never fetch the same key twice.
The jobs make HTTP calls only, never queries, and close any DB connections
defensively on exit.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from django.db import close_old_connections, connections

log = logging.getLogger(__name__)

# Two: a slow calendar feed shouldn't hold up the weather.
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vhub-refresh")
_inflight: dict[str, _Flight] = {}
_lock = threading.Lock()


class _Flight:
    def __init__(self, started: bool = False):
        self.started = started
        self.future: Future = Future()


def refresh(key: str, fn, *args) -> bool:
    """Run fn(*args) in the background unless a refresh of `key` is already
    queued or running. True if this call queued it."""
    with _lock:
        if key in _inflight:
            return False
        flight = _Flight(started=False)
        _inflight[key] = flight

    def job():
        with _lock:
            if flight.started:
                return
            flight.started = True
        had_db = any(c.connection is not None for c in connections.all(initialized_only=True))
        try:
            flight.future.set_result(fn(*args))
        except Exception as exc:
            log.exception("background refresh %s failed", key)
            flight.future.set_exception(exc)
        finally:
            with _lock:
                if _inflight.get(key) is flight:
                    _inflight.pop(key, None)
            if not had_db:
                close_old_connections()

    try:
        submit(job)
    except RuntimeError:
        # Interpreter / pool shutdown: keep serving stale data rather than 500ing.
        with _lock:
            if _inflight.get(key) is flight and not flight.started:
                _inflight.pop(key, None)
                flight.started = True
                flight.future.cancel()
        return False
    except Exception:
        with _lock:
            if _inflight.get(key) is flight and not flight.started:
                _inflight.pop(key, None)
                flight.started = True
                flight.future.cancel()
        raise
    return True


def run_once(key: str, fn, *args):
    """Run fn(*args) synchronously, joining any in-flight load for `key` (or
    claiming a queued background refresh so a cold screen doesn't wait behind
    unrelated pool jobs)."""
    with _lock:
        existing = _inflight.get(key)
        if existing is None:
            flight = _Flight(started=True)
            _inflight[key] = flight
            wait_on = None
        elif not existing.started:
            existing.started = True
            flight = existing
            wait_on = None
        else:
            wait_on = existing.future
    if wait_on is not None:
        return wait_on.result()
    try:
        result = fn(*args)
    except BaseException as exc:
        flight.future.set_exception(exc)
        raise
    else:
        flight.future.set_result(result)
        return result
    finally:
        with _lock:
            if _inflight.get(key) is flight:
                _inflight.pop(key, None)


def submit(job) -> None:
    """The seam tests replace, to run jobs inline or hold them."""
    _pool.submit(job)
