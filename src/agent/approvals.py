"""Approval cards: the assistant (or a nudge) proposes an action, and nothing happens until the user taps Approve.

The safety invariant of the whole feature: **only the authenticated REST route can approve**. There is no skill, no routine, no
Telegram command and no model output that can run a proposed action. A proposal is just a row; what it will do is spelled out in full
on the card, and approving is claimed with one atomic statement, so a double tap or two instances can never run it twice.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from src.agent.expenses import ExpenseError, NotFound

logger = logging.getLogger(__name__)

MAX_PENDING = 40
TTL_DAYS = 7
MAX_PAYLOAD = 60_000


@dataclass(frozen=True)
class Kind:
    """One sort of action. ``prepare`` validates and normalises the payload and describes it; ``execute`` carries it out."""
    name: str
    label: str
    prepare: Callable[[Any, dict[str, Any]], tuple[dict[str, Any], str, list[tuple[str, str]]]]      # (settings, raw) -> (payload, title, detail lines)
    execute: Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]                              # (ctx, payload) -> {"message", ...}


KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> None:
    KINDS[kind.name] = kind


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _shape(row: dict[str, Any]) -> dict[str, Any]:
    data = json.loads(row["payload_json"])
    return {
        "id": row["id"], "kind": row["kind"], "label": KINDS[row["kind"]].label if row["kind"] in KINDS else row["kind"], "title": row["title"],
        "details": data.get("details", []), "status": row["status"], "source": row["source"], "outside": bool(row["outside"]),
        "result": json.loads(row["result_json"]) if row["result_json"] else None, "created_at": row["created_at"], "expires_at": row["expires_at"],
        "decided_at": row["decided_at"],
    }


async def expire_old(store: Any) -> None:
    await store.execute("UPDATE actions SET status = 'expired' WHERE status = 'pending' AND expires_at < ?", (_now().isoformat(),))


async def propose(store: Any, settings: Any, kind: str, payload: dict[str, Any], *, source: str = "chat", outside: bool = False,
                  dedupe_key: str | None = None, ttl_days: int = TTL_DAYS) -> dict[str, Any] | None:
    """Create a pending card. Returns None when ``dedupe_key`` was already used (so a nudge never repeats itself)."""
    spec = KINDS.get(kind)
    if spec is None:
        raise ExpenseError(f"Unknown kind of action '{kind}'.")
    clean, title, details = spec.prepare(settings, payload)
    await expire_old(store)
    if dedupe_key and await store.fetchone("SELECT id FROM actions WHERE dedupe_key = ?", (dedupe_key,)):
        return None
    if (await store.fetchone("SELECT COUNT(*) AS n FROM actions WHERE status = 'pending'"))["n"] >= MAX_PENDING:
        raise ExpenseError(f"There are already {MAX_PENDING} actions waiting for you. Approve or dismiss some first.")
    blob = json.dumps({"data": clean, "details": [{"label": a, "value": b} for a, b in details]}, ensure_ascii=False)
    if len(blob) > MAX_PAYLOAD:
        raise ExpenseError("That action is too large.")
    now = _now()
    row = await store.fetchone(
        "INSERT INTO actions (kind, title, payload_json, status, source, outside, dedupe_key, result_json, created_at, expires_at) "
        "VALUES (?, ?, ?, 'pending', ?, ?, ?, '', ?, ?) ON CONFLICT(dedupe_key) DO NOTHING RETURNING id",
        (kind, title[:200], blob, source, 1 if outside else 0, dedupe_key, now.isoformat(), (now + timedelta(days=ttl_days)).isoformat()),
    )
    return await get(store, row["id"]) if row else None


async def get(store: Any, action_id: int) -> dict[str, Any]:
    row = await store.fetchone("SELECT * FROM actions WHERE id = ?", (action_id,))
    if not row:
        raise NotFound("That action no longer exists.")
    return _shape(row)


async def listing(store: Any, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
    await expire_old(store)
    if status == "recent":       # what is waiting, plus what was approved in the last day: its link, file or error is still needed
        rows = await store.fetchall("SELECT * FROM actions WHERE status = 'pending' OR (status IN ('done', 'failed') AND decided_at > ?) ORDER BY id DESC LIMIT ?",
                                    ((_now() - timedelta(days=1)).isoformat(), 100))
    elif status == "all":
        rows = await store.fetchall("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))
    else:
        rows = await store.fetchall("SELECT * FROM actions WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit))
    return [_shape(r) for r in rows]


async def reject(store: Any, action_id: int) -> dict[str, Any]:
    row = await store.fetchone("UPDATE actions SET status = 'rejected', decided_at = ? WHERE id = ? AND status = 'pending' RETURNING id", (_now().isoformat(), action_id))
    if not row:
        current = await get(store, action_id)
        raise ExpenseError(f"That action is already {current['status']}.")
    return await get(store, action_id)


async def approve(ctx: Any, action_id: int) -> dict[str, Any]:
    """Run a pending action once. Called only by the authenticated REST route."""
    await expire_old(ctx.store)
    row = await ctx.store.fetchone(
        "UPDATE actions SET status = 'approved', decided_at = ? WHERE id = ? AND status = 'pending' RETURNING id, kind, payload_json",
        (_now().isoformat(), action_id),
    )
    if not row:
        current = await get(ctx.store, action_id)
        raise ExpenseError(f"That action is already {current['status']}.")
    spec = KINDS.get(row["kind"])
    try:
        if spec is None:
            raise ExpenseError("This kind of action is no longer available.")
        result = await spec.execute(ctx, json.loads(row["payload_json"])["data"])
        status = "done"
    except ExpenseError as exc:
        result, status = {"message": str(exc)}, "failed"
    except Exception:  # noqa: BLE001 - the card must end in a state the user can read, never stay "approved" forever
        logger.exception("Action %s failed", action_id)
        result, status = {"message": "It did not work. Nothing else was changed. Try again from chat."}, "failed"
    await ctx.store.execute("UPDATE actions SET status = ?, result_json = ? WHERE id = ?", (status, json.dumps(result, ensure_ascii=False), action_id))
    return await get(ctx.store, action_id)
