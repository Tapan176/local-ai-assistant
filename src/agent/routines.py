"""Routines: "every weekday at 9, summarise my unread email and today's meetings". A saved request the assistant runs by itself.

Safety rules, because nobody is watching when they run:
  * Only read-only tools are offered (plus web search/fetch and maths). A routine can look and report; it can never add, change,
    delete, send or pay anything, whatever the request or the text it reads says.
  * At most once a day per routine, claimed atomically (two instances during a deploy cannot both run it).
  * A routine missed by more than a few hours is skipped, not run in the middle of the night.
  * Limits on how many exist (each run costs model calls).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from src.agent import intent, timeutil
from src.agent.expenses import ExpenseError, NotFound
from src.config.settings import Settings

logger = logging.getLogger(__name__)

MAX_ROUTINES = 10
LATE_WINDOW = timedelta(hours=3)
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SAFE_TOOLS = frozenset(intent.READ_ONLY | {"web_search", "fetch_url", "calculate", "get_current_time", "recall", "search_history", "search_notes", "recall_connections", "daily_principle"})
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_days(value: Any) -> str:
    text = str(value or "daily").strip().lower()
    if text in ("daily", "every day", "everyday", "all"):
        return ",".join(DAY_NAMES)
    if text in ("weekdays", "weekday", "mon-fri"):
        return ",".join(DAY_NAMES[:5])
    if text in ("weekends", "weekend"):
        return ",".join(DAY_NAMES[5:])
    picked = {p.strip()[:3] for p in re.split(r"[,\s]+", text) if p.strip()}
    if not picked or picked - set(DAY_NAMES):
        raise ExpenseError("Days must be daily, weekdays, weekends, or names such as mon, wed, fri.")
    return ",".join(d for d in DAY_NAMES if d in picked)


def _clean(title: Any, prompt: Any, at: Any) -> tuple[str, str, str]:
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    p = str(prompt or "").strip()
    a = str(at or "").strip()
    if not 1 <= len(t) <= 60:
        raise ExpenseError("Give the routine a short name (up to 60 characters).")
    if not 5 <= len(p) <= 600:
        raise ExpenseError("Say what the routine should do (5 to 600 characters).")
    if not _TIME.match(a):
        raise ExpenseError("Give the time as hours and minutes, like 09:00.")
    return t, p, a


async def list_routines(store: Any) -> list[dict[str, Any]]:
    rows = await store.fetchall("SELECT * FROM routines ORDER BY at_time, id")
    return [{"id": r["id"], "title": r["title"], "prompt": r["prompt"], "time": r["at_time"], "days": r["days"].split(","), "enabled": bool(r["enabled"]),
             "last_run": r["last_run"], "last_result": r["last_result"]} for r in rows]


async def get(store: Any, routine_id: int) -> dict[str, Any]:
    found = next((r for r in await list_routines(store) if r["id"] == routine_id), None)
    if not found:
        raise NotFound("That routine no longer exists.")
    return found


async def create(store: Any, title: Any, prompt: Any, at: Any, days: Any = "daily") -> dict[str, Any]:
    t, p, a = _clean(title, prompt, at)
    d = parse_days(days)
    if (await store.fetchone("SELECT COUNT(*) AS n FROM routines"))["n"] >= MAX_ROUTINES:
        raise ExpenseError(f"You can have up to {MAX_ROUTINES} routines. Delete one first.")
    new_id = await store.execute("INSERT INTO routines (title, prompt, at_time, days, enabled, last_result, created_at) VALUES (?, ?, ?, ?, 1, '', ?)",
                                 (t, p, a, d, _now_iso()))
    return await get(store, new_id)


async def update(store: Any, routine_id: int, *, title: Any = None, prompt: Any = None, time: Any = None, days: Any = None, enabled: Any = None) -> dict[str, Any]:
    old = await get(store, routine_id)
    t, p, a = _clean(title if title is not None else old["title"], prompt if prompt is not None else old["prompt"], time if time is not None else old["time"])
    d = parse_days(days) if days is not None else ",".join(old["days"])
    on = old["enabled"] if enabled is None else bool(enabled)
    await store.execute("UPDATE routines SET title = ?, prompt = ?, at_time = ?, days = ?, enabled = ? WHERE id = ?", (t, p, a, d, 1 if on else 0, routine_id))
    return await get(store, routine_id)


async def delete(store: Any, routine_id: int) -> str:
    old = await get(store, routine_id)
    await store.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
    return old["title"]


def is_due(routine: dict[str, Any], now: datetime) -> bool:
    if not routine["enabled"] or DAY_NAMES[now.weekday()] not in routine["days"] or routine["last_run"] == now.date().isoformat():
        return False
    hh, mm = (int(x) for x in routine["time"].split(":"))
    at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return at <= now <= at + LATE_WINDOW


async def claim(store: Any, routine_id: int, today: str) -> bool:
    row = await store.fetchone("UPDATE routines SET last_run = ? WHERE id = ? AND (last_run IS NULL OR last_run <> ?) RETURNING id", (today, routine_id, today))
    return bool(row)


async def run_one(store: Any, settings: Settings, agent: Any, notifier: Any, routine: dict[str, Any]) -> str:
    """Run the routine's request with read-only tools, keep the answer, and send it to every channel."""
    request = (f"This is the user's saved routine \"{routine['title']}\", running by itself at {routine['time']}; they are not in the chat. "
               f"Do it now with the tools available (they only read), then report briefly in plain text, most important first.\n\n{routine['prompt']}")
    text = ""
    try:
        result = await agent.run(f"routine-{routine['id']}", request, allowed_tools=SAFE_TOOLS, ground_on=routine["prompt"])
        text = (result.text if result else "") or ""
    except Exception:
        logger.exception("Routine %s failed", routine["id"])
    if not text:
        llm = getattr(agent, "llm", None)
        why = llm.explain_failure() if llm is not None and hasattr(llm, "explain_failure") else ""
        text = "I could not run this routine." + (f" {why}" if why else " The AI model did not answer.")
    text = text.strip()[:3000]
    title = f"Routine: {routine['title']}"
    await store.execute("UPDATE routines SET last_result = ? WHERE id = ?", (text, routine["id"]))
    await store.execute("INSERT INTO notifications (kind, title, body, created_at) VALUES ('digest', ?, ?, ?)", (title, text, _now_iso()))
    if notifier is not None:
        try:
            await notifier.notify_digest(title, text)
        except Exception:
            logger.exception("Routine %s: delivery failed", routine["id"])
    return text


async def due_now(store: Any, settings: Settings) -> list[dict[str, Any]]:
    """Routines that should run now, already claimed for today (so the caller must run them)."""
    now = timeutil.now(settings)
    out = []
    for routine in await list_routines(store):
        if is_due(routine, now) and await claim(store, routine["id"], now.date().isoformat()):
            out.append(routine)
    return out
