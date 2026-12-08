"""Refreshing cached outside data (calendar feeds, weather) off the request.

vHub is one uvicorn process with no task queue (Dockerfile, config/deploy.yml),
and Django's cache is that process's memory, so a refresh is a job on a small
thread pool here. A screen asking for a stale copy gets it at once and the
refresh happens behind it (stale-while-revalidate); only a cold cache waits
for the outside service.

`refresh(key, fn, *args)` runs fn once per key at a time: a second ask while
one is running is dropped. The jobs make HTTP calls only, never queries, so
they hold no database connection.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger(__name__)

# Two: a slow calendar feed shouldn't hold up the weather.
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vhub-refresh")
_running: set[str] = set()
_lock = threading.Lock()


def refresh(key: str, fn, *args) -> bool:
    """Run fn(*args) in the background unless a refresh of `key` is already
    queued or running. True if this call queued it."""
    with _lock:
        if key in _running:
            return False
        _running.add(key)

    def job():
        try:
            fn(*args)
        except Exception:
            log.exception("background refresh %s failed", key)
        finally:
            with _lock:
                _running.discard(key)

    try:
        submit(job)
    except Exception:
        with _lock:
            _running.discard(key)
        raise
    return True


def submit(job) -> None:
    """The seam tests replace, to run jobs inline or hold them."""
    _pool.submit(job)
