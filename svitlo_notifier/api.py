"""Client for the ZTOE "GPV" JSON endpoints that back the outage-schedule apps.

The endpoints are public (no account, no key) but undocumented. The contract
below mirrors what the open-source SvitloYE app (MIT) relies on:
https://github.com/dmitthedazed/SvitloYE
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Callable

from .schedule import KYIV

BASE_URL = "https://www.ztoe.com.ua/gpv/api/"
USER_AGENT = "svitlo-notifier/0.1 (+https://github.com/tanykozel/svitlocheckextender)"


class ApiError(RuntimeError):
    pass


class ApiPaused(ApiError):
    """Not sent: the service failed repeatedly and is paused for a while (back-off, owner 28.11)."""


# Request type by endpoint (owner, 28.11: the dashboard shows requests to ZTOE by type and the last success).
REQUEST_KINDS = {
    "api-schedule.php": "schedule", "api-address.php": "address",
    "api-rem.php": "lists", "api-city.php": "lists", "api-street.php": "lists",
    "pw_accidents": "emergency", "pw_otgs": "emergency_lists", "pw_cities": "emergency_lists",
    "pw_streets": "emergency_lists",
}


# The two ZTOE services: the schedule site (www.ztoe.com.ua) and the emergency service. Each backs off on its own.
SERVICE_OF = {"schedule": "site", "address": "site", "lists": "site",
              "emergency": "emergency", "emergency_lists": "emergency", "other": "site"}
PAUSE_AFTER = 2  # failures in a row before a service is paused
PAUSE_FOR = 15 * 60  # seconds; then one request tries again (a failure pauses it again at once)


class RequestLog:
    """Every request to ZTOE, counted by type: numbers and times only, no addresses or ids. Thread-safe (the
    schedule is read by a background thread).

    Back-off (owner, 28.11): after PAUSE_AFTER failures in a row a service is paused for PAUSE_FOR seconds, so a
    ZTOE outage no longer costs a 20-second timeout per request every minute (slow rounds, wasted requests).
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self.counts: dict[str, list[int]] = {}  # kind -> [ok, failed], since the last take()
        self.last_ok: dict[str, str] = {}  # kind -> time of the last successful request (ISO, Kyiv)
        self._failed_in_row: dict[str, int] = {}  # service -> failures in a row
        self._paused_until: dict[str, float] = {}  # service -> clock time

    def check(self, endpoint: str) -> None:
        """Raise ApiPaused, without any request, while this endpoint's service is paused."""
        service = SERVICE_OF[REQUEST_KINDS.get(endpoint, "other")]
        with self._lock:
            until = self._paused_until.get(service, 0)
        if self._clock() < until:
            raise ApiPaused(f"ZTOE {service} paused after repeated failures, retry after {int(until - self._clock())} s")

    def note(self, endpoint: str, ok: bool, now: datetime | None = None) -> None:
        kind = REQUEST_KINDS.get(endpoint, "other")
        service = SERVICE_OF[kind]
        with self._lock:
            self.counts.setdefault(kind, [0, 0])[0 if ok else 1] += 1
            if ok:
                self.last_ok[kind] = (now or datetime.now(KYIV)).isoformat(timespec="seconds")
                self._failed_in_row[service] = 0
                self._paused_until.pop(service, None)
            else:
                self._failed_in_row[service] = self._failed_in_row.get(service, 0) + 1
                if self._failed_in_row[service] >= PAUSE_AFTER:
                    self._paused_until[service] = self._clock() + PAUSE_FOR

    def paused(self) -> dict[str, str]:
        """Services paused right now -> until when (ISO, Kyiv), for the dashboard."""
        now = self._clock()
        with self._lock:
            return {s: datetime.fromtimestamp(t, KYIV).isoformat(timespec="seconds")
                    for s, t in self._paused_until.items() if t > now}

    def take(self) -> tuple[dict[str, list[int]], dict[str, str]]:
        """The counts since the last call (then reset), and the last-success times (kept)."""
        with self._lock:
            counts, self.counts = self.counts, {}
            return counts, dict(self.last_ok)


REQUESTS = RequestLog()  # one log for the whole process: both ZTOE services


class GpvClient:
    def __init__(self, base_url: str = BASE_URL, timeout: float = 20.0) -> None:
        self.base_url = base_url
        self.timeout = timeout

    def _get(self, endpoint: str, **params: Any) -> Any:
        url = urllib.parse.urljoin(self.base_url, endpoint)
        if params:
            url += "?" + urllib.parse.urlencode(params)
        REQUESTS.check(endpoint)  # back-off: no request while the site is paused after failures
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read().decode("utf-8-sig")
        except OSError as exc:
            REQUESTS.note(endpoint, ok=False)
            raise ApiError(f"GET {url} failed: {exc}") from exc
        try:
            data = json.loads(body) if body.strip() else []
        except json.JSONDecodeError as exc:
            REQUESTS.note(endpoint, ok=False)
            raise ApiError(f"GET {url} returned non-JSON: {body[:200]!r}") from exc
        REQUESTS.note(endpoint, ok=True)
        return data

    # Address lookup chain: REM (district office) -> city -> street -> address.
    def rems(self) -> list[dict]:
        return self._get("api-rem.php")

    def cities(self, rem_id: str) -> list[dict]:
        return self._get("api-city.php", rem_id=rem_id)

    def streets(self, city_id: str) -> list[dict]:
        return self._get("api-street.php", city_id=city_id)

    def addresses(self, street_id: str) -> list[dict]:
        """Each address carries its queue: {"id", "name", "cherga", "pidcherga"}."""
        return self._get("api-address.php", street_id=street_id)

    def schedule(self, queue: int, subqueue: int) -> list[dict]:
        """Slots like {"date": "dd.MM.yyyy", "span": "HH:mm-HH:mm", "color": "red", "text": ...}."""
        return self._get("api-schedule.php", cherga_id=queue, pidcherga_id=subqueue)
