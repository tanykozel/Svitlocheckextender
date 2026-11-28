"""Emergency outages (аварійні відключення) from ZTOE's «Чому немає світла?» service.

The schedule data (gpv/api) has no emergencies. ZTOE publishes them in a separate public service,
https://api-ztoe-poweron.inneti.net/api (found 20.10 behind ztoe.com.ua/unhooking.php). It has its own ids, so a
subscriber's address is linked to it by name: district office (РЕМ) -> town -> street. A name that does not match
exactly is never guessed: that address simply gets no emergency alerts.

Load on ZTOE: one request per subscribed street per check (owner, 28.11: every 15 minutes; was 10), never per person.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .api import REQUESTS, USER_AGENT, ApiError
from .schedule import KYIV

BASE_URL = "https://api-ztoe-poweron.inneti.net/api/"
_PREFIX = re.compile(r"^(місто|селище|село|вулиця|провулок|проспект|площа|бульвар|"
                     r"(?:м|с|смт|сщ|вул|пров|просп|пл|бульв?)(?:\.\s*|\s+))\s*")


class PowerOnClient:
    def __init__(self, base_url: str = BASE_URL, timeout: float = 30.0) -> None:
        self.base_url = base_url
        self.timeout = timeout

    def _get(self, path: str, **params: Any) -> Any:
        params = {k: v for k, v in params.items() if v != ""}  # an unknown district is left out, not sent empty
        url = urllib.parse.urljoin(self.base_url, path) + "?" + urllib.parse.urlencode(params)
        REQUESTS.check(path)  # back-off: no request while the emergency service is paused after failures
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/ld+json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            REQUESTS.note(path, ok=False)
            raise ApiError(f"GET {path} failed: {exc}") from exc
        REQUESTS.note(path, ok=True)
        return data

    @staticmethod
    def _members(data: Any) -> list[dict]:
        return data.get("hydra:member", []) if isinstance(data, dict) else list(data or [])

    def otgs(self) -> list[dict]:
        return self._members(self._get("pw_otgs", pagination="false"))

    def cities(self, otg_id: int | str = "") -> list[dict]:
        return self._members(self._get("pw_cities", **{"pagination": "false", "otg.id": otg_id}))

    def streets(self, city_id: int | str) -> list[dict]:
        return self._members(self._get("pw_streets", **{"pagination": "false", "city.id": city_id}))

    def accidents(self, otg_id: int | str, city_id: int | str, street_ids: int | str) -> list[dict]:
        """Current outages on a street (one request per street entry; a street rarely has more than a page)."""
        items: list[dict] = []
        for street_id in str(street_ids).split(","):
            items += self._street_accidents(otg_id, city_id, street_id)
        return items

    # The emergency records only, filtered by the service itself (owner's tests, 28.11: 13,230 records in all,
    # 120 emergencies; 30 per page, page size fixed). The same rule as emergencies() below.
    EMERGENCY_FILTERS = ({"typeOff": 2}, {"typeOff": 1, "switchSubReason": 0})
    MAX_PAGES = 50  # a safety cap per filter

    def oblast_accidents(self, max_requests: int) -> list[dict] | None:
        """Every current emergency in the oblast, or None when that would take more than `max_requests`
        requests (then one request per street is cheaper). Costs one request per filter to find out."""
        firsts = [(f, self._get("pw_accidents", page=1, **f)) for f in self.EMERGENCY_FILTERS]
        needed = 0
        for _f, data in firsts:
            total = int(data.get("hydra:totalItems", 0)) if isinstance(data, dict) else 0
            per_page = max(1, len(self._members(data)))
            needed += max(1, -(-total // per_page))  # pages, rounded up
        if needed > max_requests:
            return None
        items: list[dict] = []
        for f, data in firsts:
            items += self._members(data)
            page = 1
            while isinstance(data, dict) and data.get("hydra:view", {}).get("hydra:next") and page < self.MAX_PAGES:
                page += 1
                data = self._get("pw_accidents", page=page, **f)
                items += self._members(data)
        return items

    def _street_accidents(self, otg_id: int | str, city_id: int | str, street_id: str) -> list[dict]:
        items: list[dict] = []
        for page in (1, 2, 3):
            data = self._get("pw_accidents", **{"page": page, "otg.id": otg_id, "city.id": city_id,
                                                 "street.id": street_id})
            items += self._members(data)
            if not (isinstance(data, dict) and data.get("hydra:view", {}).get("hydra:next")):
                break
        return items


_KINDS = (("вул", ("вул", "вулиця")), ("пров", ("пров", "провулок")), ("просп", ("просп", "проспект")),
          ("пл", ("пл", "площа")), ("бульв", ("бул", "бульв", "бульвар")))


def street_kind(name: str) -> str:
    """«пров Сергія Остапенка» and «провулок Сергія Остапенка» are both a «пров»; «вул.» is a different street."""
    first = re.split(r"[.\s]", name.lower().strip(), maxsplit=1)[0]
    return next((kind for kind, words in _KINDS if first in words), "")


def plain(name: str) -> str:
    """«місто Житомир» = «Житомир», «вул. Лук'яненка» = «вул. Лукʼяненка»: compared without prefixes and case."""
    name = name.lower().replace("’", "'").replace("ʼ", "'").replace("`", "'").replace("‘", "'")
    name = re.sub(r"\s+", " ", name).strip()
    return _PREFIX.sub("", name).strip()


def link_address(client: PowerOnClient, rem_name: str, city_name: str, street_name: str) -> str:
    """'otg|city|street[,street]' ids in the emergency service, or '' when there is no exact, unambiguous match.

    The service lists some towns twice (Звягель, Сусли: one real entry, one nearly empty) and some streets twice
    with different apostrophes (Лук`яненка / Лук'яненка): the town that has the street is taken, and every entry
    of the same street is watched. A street found in two different towns is never guessed.
    """
    otg_id: Any = ""
    if rem_name:
        rem = plain(rem_name).replace(" рем", "")
        otgs = [o for o in client.otgs() if plain(str(o.get("name", ""))).replace(" рем", "") == rem]
        if len(otgs) != 1:
            return ""
        otg_id = otgs[0]["id"]
    cities = [c for c in client.cities(otg_id) if plain(str(c.get("name", ""))) == plain(city_name)]
    found = []
    for city in cities[:4]:
        same_name = [s for s in client.streets(city["id"]) if plain(str(s.get("name", ""))) == plain(street_name)]
        # «вул.» and «пров» of the same name are different streets: the kind must match when both are known
        streets = [s for s in same_name if street_kind(str(s.get("name", ""))) == street_kind(street_name)] or (
            same_name if len({street_kind(str(s.get("name", ""))) for s in same_name}) == 1 else [])
        if streets:
            found.append((city, streets))
    if len(found) != 1:
        return ""  # unknown, or the same address in two towns: never guess
    city, streets = found[0]
    return f"{otg_id}|{city['id']}|{','.join(str(s['id']) for s in streets)}"


@dataclass(frozen=True)
class Emergency:
    id: str
    start: datetime
    until: datetime | None
    houses: tuple[str, ...]


def minute(moment: datetime | None) -> str:
    """The time as the person sees it (to the minute), '' when unknown: what duplicates are compared by."""
    return moment.replace(second=0, microsecond=0).isoformat() if moment else ""


def told_emergencies(em_sent: dict[str, str]) -> dict[str, list[str]]:
    """start -> end times already told. Also reads the older form (ZTOE id -> "start|until", before 21.10), so
    nobody is told again about an emergency they already heard of when this version starts."""
    known: dict[str, list[str]] = {}
    for key, value in em_sent.items():
        if "|" in value:
            start, _, until = value.partition("|")
            start, until = _minute_text(start), _minute_text(until)
            if until not in known.setdefault(start, []):
                known[start].append(until)
        else:
            known.setdefault(key, []).extend(u for u in value.split(",") if u not in known.get(key, []))
    return known


def _minute_text(raw: str) -> str:
    try:
        return minute(datetime.fromisoformat(raw)) if raw else ""
    except ValueError:
        return raw


def emergency_over(fingerprint: str, now: datetime) -> bool:
    """Past its expected end (or, with no end given, two days after its start): safe to forget."""
    start, _, until = fingerprint.partition("|")
    try:
        return (datetime.fromisoformat(until) if until else datetime.fromisoformat(start) + timedelta(days=2)) < now
    except ValueError:
        return True


def _when(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw)).astimezone(KYIV)
    except ValueError:
        return None


def emergencies(records: list[dict]) -> list[Emergency]:
    """Emergency records only. Outages «by queue» (switchSubReason 2, e.g. «3.1») are the regular schedule,
    which the bot already alerts about. Mirrors the «аварійні» filter of ZTOE's own page."""
    found = []
    for r in records:
        emergency = r.get("typeOff") == 2 or (r.get("typeOff") == 1 and r.get("switchSubReason") == 0)
        start = _when(r.get("dateEvent"))
        if not emergency or start is None:
            continue
        houses = tuple(h.strip() for h in str(r.get("buildingNames", "")).split(",") if h.strip())
        found.append(Emergency(str(r.get("id")), start, _when(r.get("datePlanIn")), houses))
    return found


def interval(e: Emergency) -> str:
    start = e.start.strftime("%d.%m %H:%M")
    until = e.until.strftime("%d.%m %H:%M") if e.until else "невідомо"
    return f"з {start} до {until}"


def new_text(label: str, e: Emergency) -> str:
    return f"⚡🔴 Нове аварійне відключення на адресі ({label}): {interval(e)}."


def changed_text(label: str, e: Emergency) -> str:
    return f"⚡🔴 Аварійне відключення на адресі ({label}) змінено: {interval(e)}."
