"""Schedules kept in memory and refreshed in the background (always-on server).

The bot answers people and checks alerts every minute using these copies, so a reply never waits for
the ZTOE website. A background thread fetches every needed queue every few minutes. If ZTOE does not
answer, the last good copy stays in use (the schedule covers today and tomorrow) and the failure is
counted for the dashboard.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Iterable

from .api import ApiPaused


class ScheduleCache:
    def __init__(self, directory, clock: Callable[[], float] = time.monotonic):
        self._dir = directory
        self._clock = clock
        self._lock = threading.Lock()
        self._data: dict[tuple[int, int], tuple[float, list[dict]]] = {}
        self._errors = 0
        self._lists: dict[tuple, tuple[float, list[dict]]] = {}

    LISTS_FOR = 24 * 3600  # districts, towns and street lists hardly change: keep them a day

    def __getattr__(self, name):  # addresses(): always live (the address quiz needs current queues)
        return getattr(self._dir, name)

    def _list(self, method: str, *args) -> list[dict]:
        key = (method, *args)
        with self._lock:
            hit = self._lists.get(key)
        if hit is not None and self._clock() - hit[0] < self.LISTS_FOR:
            return hit[1]
        data = getattr(self._dir, method)(*args)
        with self._lock:
            self._lists[key] = (self._clock(), data)
        return data

    def rems(self) -> list[dict]:
        return self._list("rems")

    def cities(self, rem_id: str) -> list[dict]:
        return self._list("cities", rem_id)

    def streets(self, city_id: str) -> list[dict]:
        """966 streets for Zhytomyr take ZTOE seconds: kept, so the next «3/4» comes at once."""
        return self._list("streets", city_id)

    def schedule(self, queue: int, subqueue: int) -> list[dict]:
        """The cached schedule; fetched live only the first time a queue is needed (e.g. a new subscriber)."""
        with self._lock:
            hit = self._data.get((queue, subqueue))
        if hit is not None:
            return hit[1]
        raw = self._dir.schedule(queue, subqueue)  # errors go to the caller, like an uncached call
        with self._lock:
            self._data[(queue, subqueue)] = (self._clock(), raw)
        return raw

    def refresh(self, keys: Iterable[tuple[int, int]], pause: float = 0,
                wait: Callable[[float], object] = time.sleep) -> int:
        """Fetch each queue again, one at a time with `pause` seconds between requests (gentle on ZTOE).

        On failure the previous copy stays. Returns how many requests failed in this round.
        """
        failed = 0
        for index, key in enumerate(sorted(set(keys))):
            if index and pause:
                wait(pause)
            try:
                raw = self._dir.schedule(*key)
            except ApiPaused:
                continue  # not sent (back-off after failures): not a failure, the last copy stays
            except Exception:  # noqa: BLE001 - one queue failing must not stop the others
                failed += 1
                continue
            with self._lock:
                self._data[key] = (self._clock(), raw)
        with self._lock:
            self._errors += failed
        return failed

    def take_errors(self) -> int:
        """Failed background fetches since the last call (moved into the dashboard counters)."""
        with self._lock:
            errors, self._errors = self._errors, 0
        return errors

    def age(self, queue: int, subqueue: int) -> float | None:
        with self._lock:
            hit = self._data.get((queue, subqueue))
        return None if hit is None else self._clock() - hit[0]


def start_refresher(cache: ScheduleCache, keys: Callable[[], Iterable[tuple[int, int]]], every: float,
                    stop: threading.Event, pause: float = 2) -> threading.Thread:
    """Refresh `keys()` now and then every `every` seconds until `stop` is set.

    Requests are spaced `pause` seconds apart; after a round with ZTOE errors the next round is skipped,
    so a struggling site gets a break instead of more requests.
    """
    def run() -> None:
        while not stop.is_set():
            failed = 0
            try:
                failed = cache.refresh(keys(), pause=pause, wait=stop.wait)
            except Exception:  # noqa: BLE001 - never let the refresher die; the next round retries
                failed = 1
            stop.wait(every * (2 if failed else 1))

    thread = threading.Thread(target=run, name="ztoe-refresh", daemon=True)
    thread.start()
    return thread
