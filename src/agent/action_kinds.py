"""What can be proposed and, once approved, done: a reminder, a calendar event, an email draft.

Calendar events: writing to Google Calendar needs an OAuth app that only you can create, so an approved event becomes a pre-filled
Google Calendar link (you tap Save there) and a standard .ics file for any other calendar, plus an optional reminder in this app.
Email: an approved draft is saved into your mailbox's Drafts folder. This app has no way to send email at all.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

from src.agent import approvals, graph, timeutil
from src.agent.expenses import ExpenseError
from src.integrations import email_imap

_ADDRESS = re.compile(r"^[^@\s,;<>\"]{1,64}@[^@\s,;<>\"]{1,190}\.[A-Za-z]{2,24}$")
MAX_BODY = 20_000


def _line(value: Any, limit: int, what: str, required: bool = False) -> str:
    out = graph.clean(value, limit + 1)
    if required and not out:
        raise ExpenseError(f"Give the {what}.")
    if len(out) > limit:
        raise ExpenseError(f"The {what} is too long (at most {limit} characters).")
    return out


def _text(value: Any, limit: int) -> str:
    out = "".join(ch for ch in str(value or "").replace("\r\n", "\n") if ch in "\n\t" or ord(ch) >= 32).strip()
    if len(out) > limit:
        raise ExpenseError(f"The text is too long (at most {limit} characters).")
    return out


def _when(settings: Any, value: Any, what: str) -> datetime:
    due = timeutil.parse_when(str(value or ""), settings) if value else None
    if due is None:
        raise ExpenseError(f"Give the {what} as a date and time, like 2026-12-01T17:00.")
    if due.year < 2000 or due.year > 2100:
        raise ExpenseError(f"The {what} is out of range.")
    return due


def _minutes(value: Any, default: int) -> int:
    try:
        return default if value in (None, "") else max(0, min(int(value), 10080))
    except (TypeError, ValueError):
        raise ExpenseError("Reminder minutes must be a number.") from None


def _nice(when: datetime) -> str:
    return f"{when:%a} {when.day} {when:%b %Y, %H:%M}"


# ── reminder ───────────────────────────────────────────────────────────
def prepare_reminder(settings: Any, raw: dict[str, Any]) -> tuple[dict[str, Any], str, list[tuple[str, str]]]:
    title = _line(raw.get("title"), 200, "reminder text", required=True)
    due = _when(settings, raw.get("when"), "reminder time")
    if due <= timeutil.now(settings):
        raise ExpenseError("That time is in the past.")
    details = [("Remind", title), ("When", _nice(due))]
    if raw.get("why"):
        details.append(("Why", _line(raw.get("why"), 300, "reason")))
    return {"title": title, "when": due.isoformat()}, f"Reminder: {title}", details


async def execute_reminder(ctx: Any, data: dict[str, Any]) -> dict[str, Any]:
    due = timeutil.as_aware(data["when"], ctx.settings)
    if due is None or due <= ctx.now():
        raise ExpenseError("That reminder time has passed.")
    reminder_id = await ctx.store.execute(
        "INSERT INTO reminders (session_id, title, due_at, status, created_at, recurrence) VALUES ('approved', ?, ?, 'pending', ?, NULL)",
        (data["title"], due.isoformat(), datetime.now(timezone.utc).isoformat()),
    )
    return {"message": f"Reminder set for {_nice(due)}.", "reminder_id": reminder_id}


# ── calendar event ─────────────────────────────────────────────────────
def prepare_event(settings: Any, raw: dict[str, Any]) -> tuple[dict[str, Any], str, list[tuple[str, str]]]:
    title = _line(raw.get("title"), 200, "event title", required=True)
    start = _when(settings, raw.get("start"), "start")
    end = _when(settings, raw.get("end"), "end") if raw.get("end") else start + timedelta(minutes=_minutes(raw.get("duration_minutes"), 30) or 30)
    if end <= start:
        raise ExpenseError("The event must end after it starts.")
    if end - start > timedelta(days=14):
        raise ExpenseError("That event is longer than two weeks.")
    location = _line(raw.get("location"), 200, "location")
    notes = _text(raw.get("notes"), 2000)
    remind = _minutes(raw.get("remind_minutes"), 10)
    details = [("Event", title), ("Starts", _nice(start)), ("Ends", _nice(end))]
    if location:
        details.append(("Where", location))
    if notes:
        details.append(("Notes", notes))
    details.append(("Reminder here", f"{remind} minutes before" if remind else "none"))
    data = {"title": title, "start": start.isoformat(), "end": end.isoformat(), "location": location, "notes": notes, "remind_minutes": remind}
    return data, f"Calendar event: {title}", details


def _stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def google_link(data: dict[str, Any], settings: Any) -> str:
    start, end = datetime.fromisoformat(data["start"]), datetime.fromisoformat(data["end"])
    query = {"action": "TEMPLATE", "text": data["title"], "dates": f"{_stamp(start)}/{_stamp(end)}", "details": data["notes"], "location": data["location"]}
    if settings.timezone:
        query["ctz"] = settings.timezone
    return "https://calendar.google.com/calendar/render?" + urlencode(query)


def _ics_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_file(data: dict[str, Any], uid: str) -> str:
    start, end = datetime.fromisoformat(data["start"]), datetime.fromisoformat(data["end"])
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Tapan//Assistant//EN", "CALSCALE:GREGORIAN", "BEGIN:VEVENT", f"UID:{uid}",
             f"DTSTAMP:{_stamp(datetime.now(timezone.utc))}", f"DTSTART:{_stamp(start)}", f"DTEND:{_stamp(end)}", f"SUMMARY:{_ics_escape(data['title'])}"]
    if data["location"]:
        lines.append(f"LOCATION:{_ics_escape(data['location'])}")
    if data["notes"]:
        lines.append(f"DESCRIPTION:{_ics_escape(data['notes'])}")
    if data["remind_minutes"]:
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_escape(data['title'])}", f"TRIGGER:-PT{data['remind_minutes']}M", "END:VALARM"]
    lines += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(lines)


async def execute_event(ctx: Any, data: dict[str, Any]) -> dict[str, Any]:
    start = datetime.fromisoformat(data["start"])
    made = ""
    remind_at = start - timedelta(minutes=data["remind_minutes"])
    if data["remind_minutes"] and remind_at > ctx.now():
        await ctx.store.execute(
            "INSERT INTO reminders (session_id, title, due_at, status, created_at, recurrence) VALUES ('approved', ?, ?, 'pending', ?, NULL)",
            (f"{data['title']} at {start:%H:%M}" + (f" ({data['location']})" if data["location"] else ""), remind_at.isoformat(), datetime.now(timezone.utc).isoformat()),
        )
        made = f" I will also remind you {data['remind_minutes']} minutes before."
    return {
        "message": "Ready. Open it in your calendar and tap Save there; this app cannot write to your calendar by itself." + made,
        "link": google_link(data, ctx.settings), "link_label": "Open in Google Calendar",
        "file": {"name": "event.ics", "type": "text/calendar", "content": ics_file(data, f"{int(start.timestamp())}-{abs(hash(data['title'])) % 10**8}@tapan")},
    }


# ── email draft ────────────────────────────────────────────────────────
def prepare_draft(settings: Any, raw: dict[str, Any]) -> tuple[dict[str, Any], str, list[tuple[str, str]]]:
    given = raw.get("to")
    people = [p.strip() for p in (given if isinstance(given, list) else re.split(r"[,;]", str(given or ""))) if str(p).strip()]
    if not people:
        raise ExpenseError("Give at least one email address to write to.")
    if len(people) > 10:
        raise ExpenseError("A draft can go to at most 10 addresses.")
    bad = [p for p in people if not _ADDRESS.match(str(p))]
    if bad:
        raise ExpenseError(f"'{graph.clean(bad[0], 80)}' is not an email address.")
    subject = _line(raw.get("subject"), 200, "subject", required=True)
    body = _text(raw.get("body"), MAX_BODY)
    if not body:
        raise ExpenseError("Write the message.")
    return {"to": people, "subject": subject, "body": body}, f"Email draft: {subject}", [("To", ", ".join(people)), ("Subject", subject), ("Message", body)]


async def execute_draft(ctx: Any, data: dict[str, Any]) -> dict[str, Any]:
    folder = await email_imap.save_draft(ctx.store, data["to"], data["subject"], data["body"], settings=ctx.settings)
    return {"message": f"Saved in your '{folder}' folder. It has not been sent: open your mail app to check it and send it yourself."}


approvals.register(approvals.Kind("reminder", "Reminder", prepare_reminder, execute_reminder))
approvals.register(approvals.Kind("calendar_event", "Calendar event", prepare_event, execute_event))
approvals.register(approvals.Kind("email_draft", "Email draft", prepare_draft, execute_draft))
