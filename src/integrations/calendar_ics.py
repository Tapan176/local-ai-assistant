"""Calendar connector (read only) through a calendar's private ICS address.

Google Calendar ("Secret address in iCal format"), Outlook ("Publish a calendar") and Apple calendars all offer such a link. No OAuth,
no write access, nothing to approve at a provider: the link itself is the permission, so it is treated as a secret (stored server side,
never returned to the browser, never exported). Fetches are https only, to public hosts, with a size limit.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, time as clock, timedelta, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from src.agent import graph, timeutil
from src.agent.expenses import ExpenseError, NotFound
from src.agent.skills.web import USER_AGENT, UnsafeURL, assert_public_url
from src.config.settings import Settings
from src.integrations import testhosts

try:  # optional at import time so the app still runs if the libraries are missing
    import icalendar
    import recurring_ical_events
except ImportError:  # pragma: no cover - depends on the install
    icalendar = recurring_ical_events = None  # type: ignore[assignment]

KEY = "calendar_feeds"
MAX_FEEDS = 5
MAX_BYTES = 4_000_000
MAX_EVENTS = 60
CACHE_SECONDS = 600.0
_cache: dict[str, tuple[float, bytes]] = {}


async def feeds(store: Any) -> list[dict[str, str]]:
    row = await store.fetchone("SELECT value FROM app_settings WHERE id = ?", (KEY,))
    try:
        data = json.loads(row["value"]) if row else []
    except ValueError:
        return []
    return [f for f in data if isinstance(f, dict) and f.get("url") and f.get("name")]


async def _save(store: Any, items: list[dict[str, str]]) -> None:
    await store.execute(
        "INSERT INTO app_settings (id, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (KEY, json.dumps(items), datetime.now(timezone.utc).isoformat()),
    )


def public_view(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """What the browser may see: the name and the host, never the secret part of the address."""
    return [{"name": f["name"], "host": urlparse(f["url"]).hostname or ""} for f in items]


async def _download(http: httpx.AsyncClient, url: str) -> bytes:
    hit = _cache.get(url)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    current = url
    for _ in range(4):
        if not testhosts.is_test_url(current):                    # (stand-in servers for tests only; never allowed in production)
            if urlparse(current).scheme != "https":
                raise ExpenseError("A calendar address must start with https://.")
            try:
                await assert_public_url(current)
            except UnsafeURL as exc:
                raise ExpenseError(f"That address cannot be used: {exc}") from None
        try:
            async with http.stream("GET", current, headers={"User-Agent": USER_AGENT}, timeout=15.0, follow_redirects=False) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    current = urljoin(current, resp.headers["location"])
                    continue
                if resp.status_code >= 400:
                    raise ExpenseError(f"The calendar returned HTTP {resp.status_code}. Check that the address is the private iCal link and still active.")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise ExpenseError("That calendar file is too large.")
        except httpx.HTTPError:
            raise ExpenseError("The calendar could not be reached right now.") from None
        data = bytes(body)
        if b"BEGIN:VCALENDAR" not in data[:2000]:
            raise ExpenseError("That address does not return a calendar. Use the iCal (ICS) link, not the web page link.")
        _cache[url] = (time.monotonic(), data)
        return data
    raise ExpenseError("The calendar address redirects too many times.")


async def add(store: Any, http: httpx.AsyncClient, name: Any, url: Any) -> list[dict[str, str]]:
    if icalendar is None:
        raise ExpenseError("Calendar support is not installed on this server.")
    label = graph.clean(name, 40) or "Calendar"
    address = str(url or "").strip()
    if address.lower().startswith("webcal://"):
        address = "https://" + address[9:]
    if not (address.lower().startswith("https://") or testhosts.is_test_url(address)) or len(address) > 1000:
        raise ExpenseError("Paste the calendar's private iCal address (it starts with https://).")
    items = await feeds(store)
    if len(items) >= MAX_FEEDS:
        raise ExpenseError(f"You can connect up to {MAX_FEEDS} calendars.")
    if any(f["name"].casefold() == label.casefold() for f in items):
        raise ExpenseError(f"A calendar called {label} is already connected.")
    data = await _download(http, address)                          # prove it works before saving
    try:
        await asyncio.to_thread(icalendar.Calendar.from_ical, data)
    except Exception:  # noqa: BLE001 - the library raises many types on bad input
        raise ExpenseError("That calendar file could not be read.") from None
    items.append({"name": label, "url": address})
    await _save(store, items)
    return public_view(items)


async def remove(store: Any, name: str) -> list[dict[str, str]]:
    items = await feeds(store)
    left = [f for f in items if f["name"].casefold() != str(name).casefold()]
    if len(left) == len(items):
        raise NotFound("No calendar with that name is connected.")
    await _save(store, left)
    return public_view(left)


def _parse(data: bytes, start: datetime, end: datetime, settings: Settings, calendar_name: str) -> list[dict[str, Any]]:
    cal = icalendar.Calendar.from_ical(data)
    tz = timeutil.get_tz(settings)
    out: list[dict[str, Any]] = []
    for event in recurring_ical_events.of(cal, skip_bad_series=True).between(start, end):
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        begin = event.get("DTSTART").dt
        finish = event.get("DTEND").dt if event.get("DTEND") else begin
        all_day = isinstance(begin, date) and not isinstance(begin, datetime)
        if all_day:
            when = datetime.combine(begin, clock.min, tz)
            until = datetime.combine(finish, clock.min, tz) if isinstance(finish, date) else when
        else:
            when = (begin if begin.tzinfo else begin.replace(tzinfo=tz)).astimezone(tz)
            until = (finish if finish.tzinfo else finish.replace(tzinfo=tz)).astimezone(tz) if isinstance(finish, datetime) else when
        out.append({
            "title": graph.clean(event.get("SUMMARY", "(no title)"), 120) or "(no title)",
            "start": when.isoformat(timespec="minutes"), "end": until.isoformat(timespec="minutes"), "all_day": all_day,
            "location": graph.clean(event.get("LOCATION", ""), 120), "calendar": calendar_name,
        })
    return out


async def events(store: Any, http: httpx.AsyncClient, settings: Settings, days: int = 7, from_day: date | None = None) -> dict[str, Any]:
    """Events from today (or ``from_day``) for ``days`` days, across every connected calendar."""
    items = await feeds(store)
    if not items:
        return {"connected": False, "events": [], "problems": []}
    if icalendar is None:
        return {"connected": True, "events": [], "problems": ["Calendar support is not installed on this server."]}
    tz = timeutil.get_tz(settings)
    first = from_day or timeutil.now(settings).date()
    start = datetime.combine(first, clock.min, tz)
    end = start + timedelta(days=max(1, min(int(days), 62)))

    async def one(feed: dict[str, str]) -> tuple[list[dict[str, Any]], str]:
        try:
            data = await _download(http, feed["url"])
            return await asyncio.to_thread(_parse, data, start, end, settings, feed["name"]), ""
        except ExpenseError as exc:
            return [], f"{feed['name']}: {exc}"
        except Exception:  # noqa: BLE001 - one broken calendar must not hide the others
            return [], f"{feed['name']}: could not be read."

    results = await asyncio.gather(*(one(f) for f in items))
    found = sorted((e for evs, _ in results for e in evs), key=lambda e: (e["start"], e["title"]))
    return {"connected": True, "events": found[:MAX_EVENTS], "problems": [p for _, p in results if p]}
