"""Authenticated REST routes for connected accounts (calendar, email: read only) and for routines."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from src.agent import expenses, routines
from src.config.settings import Settings
from src.integrations import calendar_ics, email_imap


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CalendarIn(_Body):
    name: str = Field(default="", max_length=80)
    url: str = Field(max_length=1200)


class EmailIn(_Body):
    address: str = Field(max_length=260)
    password: str = Field(max_length=260)
    host: str = Field(default="imap.gmail.com", max_length=80)


class RoutineIn(_Body):
    title: str = Field(max_length=120)
    prompt: str = Field(max_length=1200)
    time: str = Field(max_length=5)
    days: str = Field(default="daily", max_length=60)


class RoutinePatch(_Body):
    title: str | None = Field(default=None, max_length=120)
    prompt: str | None = Field(default=None, max_length=1200)
    time: str | None = Field(default=None, max_length=5)
    days: str | None = Field(default=None, max_length=60)
    enabled: bool | None = None


def register(app: FastAPI, *, runtime: Any, settings: Settings, require_auth: Callable, limiter: Any) -> None:
    store = runtime.sqlite_store
    auth = [Depends(require_auth)]
    background: set[asyncio.Task] = set()

    async def guarded(coro: Any) -> Any:
        try:
            return await coro
        except expenses.ExpenseError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None

    def throttle(key: str) -> None:
        if not limiter.allow(key):
            raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute.")

    @app.get("/api/connections", dependencies=auth)
    async def connections() -> dict[str, Any]:
        return {"calendars": calendar_ics.public_view(await calendar_ics.feeds(store)), "email": await email_imap.status(store)}

    @app.post("/api/connections/calendar")
    async def calendar_add(body: CalendarIn, client_key: str = Depends(require_auth)) -> dict[str, Any]:
        throttle(f"connect:{client_key}")
        async with httpx.AsyncClient() as http:
            return {"calendars": await guarded(calendar_ics.add(store, http, body.name, body.url))}

    @app.delete("/api/connections/calendar", dependencies=auth)
    async def calendar_remove(name: str = Query(max_length=80)) -> dict[str, Any]:
        return {"calendars": await guarded(calendar_ics.remove(store, name))}

    @app.post("/api/connections/email")
    async def email_add(body: EmailIn, client_key: str = Depends(require_auth)) -> dict[str, Any]:
        throttle(f"connect:{client_key}")
        return {"email": await guarded(email_imap.connect_account(store, body.address, body.password, body.host))}

    @app.delete("/api/connections/email", dependencies=auth)
    async def email_remove() -> dict[str, bool]:
        await email_imap.disconnect(store)
        return {"ok": True}

    @app.get("/api/routines", dependencies=auth)
    async def routines_list() -> dict[str, Any]:
        return {"routines": await routines.list_routines(store), "max": routines.MAX_ROUTINES, "timezone": settings.timezone}

    @app.post("/api/routines", dependencies=auth)
    async def routine_add(body: RoutineIn) -> dict[str, Any]:
        return await guarded(routines.create(store, body.title, body.prompt, body.time, body.days))

    @app.patch("/api/routines/{routine_id}", dependencies=auth)
    async def routine_edit(routine_id: int, body: RoutinePatch) -> dict[str, Any]:
        return await guarded(routines.update(store, routine_id, **body.model_dump(exclude_unset=True)))

    @app.delete("/api/routines/{routine_id}", dependencies=auth)
    async def routine_remove(routine_id: int) -> dict[str, Any]:
        return {"ok": True, "title": await guarded(routines.delete(store, routine_id))}

    @app.post("/api/routines/{routine_id}/run")
    async def routine_run(routine_id: int, client_key: str = Depends(require_auth)) -> dict[str, Any]:
        """Run it now (does not count as today's scheduled run). The answer arrives in the chat and as a notification."""
        throttle(f"routine-run:{client_key}")
        routine = await guarded(routines.get(store, routine_id))
        scheduler = getattr(runtime, "scheduler", None)
        agent = getattr(scheduler, "agent", None)
        if agent is None:
            raise HTTPException(status_code=503, detail="Routines need an AI model, and none is set up on this server.")
        task = asyncio.create_task(routines.run_one(store, settings, agent, getattr(scheduler, "push", None), routine))
        background.add(task)
        task.add_done_callback(background.discard)
        return {"ok": True, "started": routine["title"]}
