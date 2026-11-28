"""Client for the ZTOE "GPV" JSON endpoints that back the outage-schedule apps.

The endpoints are public (no account, no key) but undocumented. The contract
below mirrors what the open-source SvitloYE app (MIT) relies on:
https://github.com/dmitthedazed/SvitloYE
"""

from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .schedule import KYIV

BASE_URL = "https://www.ztoe.com.ua/gpv/api/"
USER_AGENT = "svitlo-notifier/0.1 (+https://github.com/tanykozel/svitlocheckextender)"


class ApiError(RuntimeError):
    pass


# Request type by endpoint (owner, 28.11: the dashboard shows requests to ZTOE by type and the last success).
REQUEST_KINDS = {
    "api-schedule.php": "schedule", "api-address.php": "address",
    "api-rem.php": "lists", "api-city.php": "lists", "api-street.php": "lists",
    "pw_accidents": "emergency", "pw_otgs": "emergency_lists", "pw_cities": "emergency_lists",
    "pw_streets": "emergency_lists",
}


class RequestLog:
    """Every request to ZTOE, counted by type: numbers and times only, no addresses or ids. Thread-safe (the
    schedule is read by a background thread)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counts: dict[str, list[int]] = {}  # kind -> [ok, failed], since the last take()
        self.last_ok: dict[str, str] = {}  # kind -> time of the last successful request (ISO, Kyiv)

    def note(self, endpoint: str, ok: bool, now: datetime | None = None) -> None:
        kind = REQUEST_KINDS.get(endpoint, "other")
        with self._lock:
            self.counts.setdefault(kind, [0, 0])[0 if ok else 1] += 1
            if ok:
                self.last_ok[kind] = (now or datetime.now(KYIV)).isoformat(timespec="seconds")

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
