# Світло Люся: what the bot needs from ZTOE (data API specification)

Owner: Tetiana Kozel · Draft 1 · 28.11.2026 · Status: **for discussion with АТ «Житомиробленерго» (ZTOE)**

## 1. Purpose
Світло Люся (@Svitlo_Lyusia_zt_bot) is an unofficial, non-commercial Telegram bot that warns residents of Zhytomyr
oblast **before** a planned outage starts or ends, using ZTOE's public schedule. This document describes:

1. **As-is:** which public ZTOE data the bot reads today, how often, and how many requests that makes (section 3–4).
2. **To-be:** the official data feed the bot would ideally use instead, if ZTOE offers one (section 5).
3. **Our commitments** as a well-behaved consumer (section 6), and open questions for ZTOE (section 7).

## 2. Context
- Users: 11 subscribers on 28.11.2026 (growing by word of mouth).
- Hosting: one server in the EU (Hetzner, Nuremberg). Since ~14.11.2026 the schedule site `www.ztoe.com.ua` does not
  answer this server (connection timeout), while it answers other networks; the emergency service still answers.
- The bot never sends personal data to ZTOE: requests contain only queue numbers and ZTOE's own address ids.

## 3. As-is: request types

All requests are HTTPS `GET`, JSON responses, User-Agent
`svitlo-notifier/0.1 (+https://github.com/tanykozel/svitlocheckextender)`, timeout 20–30 s, one request at a time.

| # | Request type | Endpoint (as-is) | Purpose | Trigger | Frequency | Grows with |
|---|---|---|---|---|---|---|
| R1 | **Schedule** | `www.ztoe.com.ua/gpv/api/api-schedule.php?cherga_id=&pidcherga_id=` | Half-hour slots for today and tomorrow: `cherga, pidcherga, date, span, color` (`white` on, `red` off, `yellow` possible) | Background timer | **Every 15 min per queue in use** (was 10 until 28.11) | Queues in use: **max 12** |
| R2 | Address re-check | `…/api-address.php?street_id=` | Houses of a street with their queue: `id, name, cherga, pidcherga` (ZTOE sometimes moves houses to another queue) | Background timer | Per street, **adaptive**: every 2 h, and 6 h → 12 h → 24 h while the queue stays the same (base: `SVITLO_RECHECK_HOURS`); a street the address quiz has just loaded is not requested again | Different streets (≈1 a day per quiet street) |
| R3 | District list | `…/api-rem.php` | `id, name` of the 11 districts (РЕМ) | Address quiz (new user) | At most once a day (cached 24 h) | – |
| R4 | Town list | `…/api-city.php?rem_id=` | `id, name, rem_id` | Address quiz | At most once a day per district (cached) | Districts used |
| R5 | Street list | `…/api-street.php?city_id=` | `id, name` | Address quiz | At most once a day per town (cached) | Towns used |
| R6 | Houses (quiz) | `…/api-address.php?street_id=` | As R2, to find the person's queue | Address quiz | Once per new user (1–2 requests) | New users |
| R7 | **Emergency outages** | `api-ztoe-poweron.inneti.net/api/pw_accidents?typeOff=…` (whole oblast, emergencies only) or `…?otg.id=&city.id=&street.id=` (one street) | Current emergency outages | Background timer | **Every 15 min**: whichever takes fewer requests, the whole oblast (a few pages of 30) or one per street | Number of emergencies in the oblast, not users |
| R8 | Emergency address link | `…/pw_otgs`, `…/pw_cities`, `…/pw_streets` | Link an address to the emergency service once | New address | Once per address (retried daily if no match) | New addresses |

## 4. As-is: request volume per 24 hours (15-minute interval)

Formula: R1 = 96 × queues · R2 = 12 × streets · R7 = 96 × min(streets, pages of oblast emergencies + 1) · R3–R6,
R8 = a few per new user. On 28.11 the oblast had 120 emergencies = 4 pages + 1 = **5 requests per check**.

| Scenario | Queues | Streets (est.) | **`www.ztoe.com.ua`** (R1–R6) | Emergency service (R7–R8) |
|---|---|---|---|---|
| **Now** (11 users) | 3 | ~7 | 288 + 84 + ~10 ≈ **380 / day (~16 / hour)** | ~480 / day (~20 / hour) |
| 100 users | 12 (max) | ~60 | 1,152 + 720 + ~30 ≈ **1,900 / day (~1.3 / min)** | ~480 / day |
| 1,000 users | 12 (max) | ~400 | 1,152 + 4,800 + ~100 ≈ **6,050 / day (~4 / min)** | ~480 / day |

Emergencies at ~120 in the oblast; on a day with many more, the bot switches to one request per street whenever that
is cheaper, so R7 never costs more than before.

**Back-off:** after 2 failed requests in a row, a service (schedule site or emergency service) is paused for 15 minutes,
then tried once; while it does not answer, the bot makes ~4 requests an hour to it instead of one every minute.

Key facts for ZTOE:
- **The schedule load (R1) does not grow with users:** one request per queue, whatever the number of people in it, and
  there are at most 12 queues, so at most **1,152 schedule requests a day**.
- Each request is one small JSON file, the same one ZTOE's own page loads. One person opening the schedule page in a
  browser makes dozens of requests (page, scripts, images), and the bot saves its subscribers from doing that.
- What grows with users is per street: R2, now adaptive (a quiet street ≈ 1 request a day instead of 12; at 1,000
  users roughly 400–1,000 a day instead of ~4,800). R7 (emergencies) no longer grows:
  the bot reads the oblast's emergency list (filtered by the service) when that is cheaper.

## 5. To-be: the official feed we would like (proposal)

Any of the options below would let the bot stop reading the public web pages. In order of preference.

### 5.1 Schedule (replaces R1)
`GET /v1/schedule?queue=1.2&date=2026-11-28`
```json
{
  "queue": "1.2",
  "date": "2026-11-28",
  "updated_at": "2026-11-28T16:05:00+02:00",
  "slots": [
    {"start": "00:00", "end": "00:30", "status": "on"},
    {"start": "18:00", "end": "20:00", "status": "off"},
    {"start": "20:00", "end": "20:30", "status": "possible"}
  ]
}
```
- `status`: `on` / `off` / `possible`; times in Europe/Kyiv.
- **`ETag` or `Last-Modified`** headers: the bot asks "changed since …?" and gets `304 Not Modified` (no body) when nothing
  changed. This would cut the real data transfer to almost nothing.
- Even better: **one call for all 12 queues** (`GET /v1/schedule?date=…`), so the load becomes ~96 requests a day in
  total, or a **push** (webhook) when a schedule is published or changed.

### 5.2 Address → queue (replaces R2–R6)
`GET /v1/addresses?street_id=…` → `[{"house": "12А", "queue": "1.2", "customer": "household|business"}]`
plus the district / town / street lists, with `updated_at` so they can be cached for days.

### 5.3 Emergency outages (replaces R7)
`GET /v1/emergencies?updated_since=2026-11-28T16:00:00+02:00` → all current emergency outages in the oblast, each
with `id, start, expected_end, town, street, houses`. **One request per interval for the whole oblast instead of one per
street:** at 1,000 users that is 96 requests a day instead of ~38,400.

### 5.4 Access
- An API key per consumer (header `X-Api-Key`), so ZTOE can see, limit or revoke our use.
- A documented rate limit (e.g. "at most 1 request per minute"); we stay under it.
- Access from our server's IP: **178.104.120.212** (or an allow-list).

## 6. Our commitments as a consumer
| Commitment | How |
|---|---|
| Identify ourselves | Fixed User-Agent with the project link; a contact e-mail on request |
| Minimal load | Only queues and streets of real subscribers; 15-minute interval; lists cached 24 h; one request at a time with pauses; after a failure, wait instead of retrying in a loop |
| Respect limits | Follow any rate limit or time window ZTOE sets; stop at once if asked |
| Attribution | Every schedule message links to ztoe.com.ua; ZTOE is named as the source |
| No confusion with ZTOE | `/help` and the bot description say «Неофіційний бот, не пов'язаний з АТ «Житомиробленерго»» |
| Privacy | No personal data is sent to ZTOE; subscribers' data is encrypted at rest |
| Non-commercial | Free for residents, no ads |

## 7. Open questions for ZTOE
1. Is there an official API or data file for the hourly schedule (and for emergency outages)?
2. If not: may the bot keep reading the public endpoints at the volume in section 4? Is there a preferred rate or time
   window?
3. Can requests from our server's IP be allowed, or is there an allow-list process?
4. Is there a technical contact for questions like these?

## 8. Change log
| Date | Change |
|---|---|
| 28.11.2026 | Draft 1. Interval for R1 and R7 lowered from every 10 to every 15 minutes (owner). |
| 28.11.2026 | R7 reads the whole oblast's emergencies when cheaper (owner's tests: the service filters by type; 120 emergencies, 30 per page). Back-off after failures. |
