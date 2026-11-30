"""Proactive nudges: speak up before being asked, with fixed rules (no AI model involved, so they work when it does not).

  * Meetings: a heads-up a few minutes before an event on a connected calendar.
  * Bills in email: a recent message that mentions a payment and a future due date becomes a suggested reminder (an approval card; the
    reminder is only created if the user approves it).

Each nudge is claimed once in the database, so two instances (or a restart) never send it twice. Off until switched on.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, time as clock, timedelta, timezone
from typing import Any

import httpx

from src.agent import approvals, graph, timeutil
from src.agent.expenses import ExpenseError
from src.config.settings import Settings
from src.integrations import calendar_ics, email_imap

logger = logging.getLogger(__name__)

KEY = "nudge_config"
DEFAULT = {"enabled": False, "meetings": True, "minutes": 10, "bills": True}
LOOK_BACK_DAYS = 5
MAX_AHEAD_DAYS = 90

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE = re.compile(
    rf"(?P<iso>\b20\d\d-\d\d-\d\d\b)|(?P<dmy>\b\d{{1,2}}[/-]\d{{1,2}}[/-](?:20)?\d\d\b)|"
    rf"(?P<dm>\b\d{{1,2}}(?:st|nd|rd|th)?[ -]{_MONTH}\b(?:[ ,-]+20\d\d)?)|(?P<md>\b{_MONTH} \d{{1,2}}(?:st|nd|rd|th)?\b(?:,? 20\d\d)?)",
    re.IGNORECASE,
)
_CUE = re.compile(r"\b(due(?: date| on| by)?|pay(?:ment)? (?:by|before|due)|last date|expires?(?: on)?|renew(?:al)?(?: date| by| on)?|before|deadline)\b", re.IGNORECASE)
_BILL = re.compile(r"\b(bill|invoice|payment|premium|emi|instal?ment|due|renewal|statement|recharge|subscription|rent|tax|fee)\b", re.IGNORECASE)
_MONEY = re.compile(r"(?:₹|\bRs\.?|\bINR|\$|€|£)\s?(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s?(?:INR|rupees)\b", re.IGNORECASE)


def parse_date(text: str, today: date) -> date | None:
    """The date written in ``text`` (day first for 05/12/2026, as used in India and Europe). A date without a year is the next one."""
    match = _DATE.search(text)
    if not match:
        return None
    try:
        if match.group("iso"):
            return date.fromisoformat(match.group("iso"))
        if match.group("dmy"):
            d, m, y = (int(x) for x in re.split(r"[/-]", match.group("dmy")))
            return date(y + 2000 if y < 100 else y, m, d)
        words = match.group("dm") or match.group("md")
        month = _MONTHS[re.search(_MONTH, words, re.IGNORECASE).group(0)[:3].lower()]
        year_match = re.search(r"20\d\d", words)
        day = int(re.search(r"\d{1,2}", words).group(0))
        if year_match:
            return date(int(year_match.group(0)), month, day)
        guess = date(today.year, month, day)
        return guess if guess >= today - timedelta(days=3) else date(today.year + 1, month, day)
    except (ValueError, KeyError, AttributeError):
        return None


def find_bill(subject: str, preview: str, today: date) -> dict[str, Any] | None:
    """A payment with a future date mentioned in a message, or None. Strict on purpose: a missed nudge is better than a wrong one."""
    text = f"{subject}. {preview}"
    if not _BILL.search(text):
        return None
    due = None
    for cue in _CUE.finditer(text):
        due = parse_date(text[cue.start(): cue.end() + 40], today)
        if due:
            break
    if due is None or due < today or due > today + timedelta(days=MAX_AHEAD_DAYS):
        return None
    money = _MONEY.search(text)
    amount = (money.group(0).strip() if money else "")
    return {"due": due, "amount": amount, "subject": graph.clean(subject, 120)}


async def get_config(store: Any) -> dict[str, Any]:
    row = await store.fetchone("SELECT value FROM app_settings WHERE id = ?", (KEY,))
    try:
        data = json.loads(row["value"]) if row else {}
        return {"enabled": bool(data.get("enabled", False)), "meetings": bool(data.get("meetings", True)),
                "minutes": max(5, min(int(data.get("minutes", 10)), 120)), "bills": bool(data.get("bills", True))}
    except (ValueError, TypeError, AttributeError):
        return dict(DEFAULT)


async def set_config(store: Any, enabled: bool, meetings: bool, minutes: Any, bills: bool) -> dict[str, Any]:
    try:
        mins = int(minutes)
    except (TypeError, ValueError):
        raise ExpenseError("Minutes before a meeting must be a number.") from None
    if not 5 <= mins <= 120:
        raise ExpenseError("Choose between 5 and 120 minutes before a meeting.")
    config = {"enabled": bool(enabled), "meetings": bool(meetings), "minutes": mins, "bills": bool(bills)}
    await store.execute(
        "INSERT INTO app_settings (id, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (KEY, json.dumps(config), datetime.now(timezone.utc).isoformat()),
    )
    return config


async def claim(store: Any, key: str) -> bool:
    row = await store.fetchone("INSERT INTO nudge_log (id, created_at) VALUES (?, ?) ON CONFLICT(id) DO NOTHING RETURNING id",
                               (key[:200], datetime.now(timezone.utc).isoformat()))
    return bool(row)


async def _tell(store: Any, notifier: Any, title: str, body: str) -> None:
    await store.execute("INSERT INTO notifications (kind, title, body, created_at) VALUES ('digest', ?, ?, ?)",
                        (title, body, datetime.now(timezone.utc).isoformat()))
    if notifier is not None:
        try:
            await notifier.notify_digest(title, body)
        except Exception:
            logger.exception("Nudge delivery failed")


async def meetings(store: Any, settings: Settings, http: httpx.AsyncClient, notifier: Any, minutes: int) -> int:
    now = timeutil.now(settings)
    got = await calendar_ics.events(store, http, settings, days=2, from_day=now.date())
    sent = 0
    for event in got["events"]:
        if event["all_day"]:
            continue
        start = datetime.fromisoformat(event["start"])
        away = (start - now).total_seconds() / 60
        if not 0 < away <= minutes + 1:
            continue
        key = "meet:" + hashlib.sha256(f"{event['calendar']}|{event['title']}|{event['start']}".encode()).hexdigest()[:32]
        if await claim(store, key):
            where = f" · {event['location']}" if event["location"] else ""
            await _tell(store, notifier, f"In {max(1, round(away))} min: {event['title']}", f"{start:%H:%M}{where} ({event['calendar']})")
            sent += 1
    return sent


async def bills(store: Any, settings: Settings, notifier: Any, connect: Any = None) -> int:
    extra = {"connect": connect} if connect else {}
    got = await email_imap.read_messages(store, unread_only=False, days=LOOK_BACK_DAYS, limit=15, **extra)
    today = timeutil.now(settings).date()
    made = []
    for message in got["messages"]:
        bill = find_bill(message["subject"], message["preview"], today)
        if not bill:
            continue
        key = "bill:" + hashlib.sha256(f"{message['from']}|{message['subject']}|{bill['due']}".encode()).hexdigest()[:32]
        when = datetime.combine(max(today, bill["due"] - timedelta(days=1)), clock(9, 0), timeutil.get_tz(settings))
        now = timeutil.now(settings)
        if when <= now:
            when = min(now + timedelta(hours=1), datetime.combine(bill["due"], clock(23, 0), timeutil.get_tz(settings)))
        if when <= now:
            continue
        title = f"Pay: {bill['subject']}" + (f" ({bill['amount']})" if bill["amount"] else "") + f", due {bill['due'].day} {bill['due']:%b}"
        try:
            card = await approvals.propose(store, settings, "reminder", {"title": title, "when": when.isoformat(), "why": f"Email from {message['from']}"},
                                           source="nudge", outside=True, dedupe_key=key)
        except ExpenseError as exc:
            logger.info("Bill nudge not proposed: %s", exc)
            continue
        if card:
            made.append(card)
    if made:
        lines = "; ".join(c["title"].removeprefix("Reminder: ") for c in made[:3]) + (f" and {len(made) - 3} more" if len(made) > 3 else "")
        await _tell(store, notifier, f"{len(made)} payment{'s' if len(made) > 1 else ''} found in your email",
                    f"{lines}. Open the app to approve a reminder.")
    return len(made)
