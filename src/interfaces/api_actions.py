"""Authenticated REST routes for approval cards, documents, plug-ins and nudges. Approving happens only here."""

from __future__ import annotations

from typing import Any, Callable

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from src.agent import action_kinds, approvals, documents, expenses, nudges  # noqa: F401 - action_kinds registers the kinds
from src.agent.skill import SkillContext
from src.config.settings import Settings
from src.integrations import mcp

USER_KINDS = ("reminder", "calendar_event", "email_draft")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ActionIn(_Body):
    kind: str = Field(max_length=40)
    payload: dict[str, Any]


class PluginIn(_Body):
    name: str = Field(max_length=80)
    url: str = Field(max_length=600)
    token: str = Field(default="", max_length=2200)


class ModeIn(_Body):
    mode: str = Field(max_length=10)


class NudgeIn(_Body):
    enabled: bool
    meetings: bool = True
    minutes: int = Field(default=10, ge=5, le=120)
    bills: bool = True


def register(app: FastAPI, *, runtime: Any, settings: Settings, require_auth: Callable, limiter: Any) -> None:
    store = runtime.sqlite_store
    auth = [Depends(require_auth)]

    async def guarded(coro: Any) -> Any:
        try:
            return await coro
        except expenses.ExpenseError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None

    def throttle(key: str) -> None:
        if not limiter.allow(key):
            raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute.")

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient()

    # ── approval cards ──
    @app.get("/api/actions", dependencies=auth)
    async def actions_list(status: str = Query(default="pending", pattern="^(pending|recent|done|failed|rejected|expired|all)$")) -> dict[str, Any]:
        return {"actions": await approvals.listing(store, status)}

    @app.post("/api/actions", dependencies=auth)
    async def action_create(body: ActionIn) -> dict[str, Any]:
        if body.kind not in USER_KINDS:
            raise HTTPException(status_code=400, detail="That kind of action cannot be created here.")
        return await guarded(approvals.propose(store, settings, body.kind, body.payload, source="user"))

    @app.post("/api/actions/{action_id}/approve", dependencies=auth)
    async def action_approve(action_id: int) -> dict[str, Any]:
        async with client() as http:
            ctx = SkillContext(settings=settings, store=store, http=http, session_id="approved")
            return await guarded(approvals.approve(ctx, action_id))

    @app.post("/api/actions/{action_id}/reject", dependencies=auth)
    async def action_reject(action_id: int) -> dict[str, Any]:
        return await guarded(approvals.reject(store, action_id))

    # ── documents ──
    @app.get("/api/documents", dependencies=auth)
    async def documents_list() -> dict[str, Any]:
        return {"documents": await documents.listing(store), "max_bytes": documents.MAX_FILE_BYTES, "max_files": documents.MAX_FILES}

    @app.post("/api/documents")
    async def document_add(request: Request, name: str = Query(max_length=200), client_key: str = Depends(require_auth)) -> dict[str, Any]:
        throttle(f"document-upload:{client_key}")
        data = bytearray()
        async for chunk in request.stream():                       # stop reading as soon as it is too big
            data.extend(chunk)
            if len(data) > documents.MAX_FILE_BYTES:
                raise HTTPException(status_code=413, detail="That file is larger than 8 MB.")
        return await guarded(documents.add(store, name, bytes(data)))

    @app.get("/api/documents/search", dependencies=auth)
    async def document_search(q: str = Query(max_length=200)) -> dict[str, Any]:
        return {"results": await documents.search(store, q, 8)}

    @app.delete("/api/documents/{file_id}", dependencies=auth)
    async def document_delete(file_id: int) -> dict[str, Any]:
        return {"ok": True, "name": await guarded(documents.delete(store, file_id))}

    # ── plug-ins (MCP) ──
    @app.get("/api/plugins", dependencies=auth)
    async def plugins_list() -> dict[str, Any]:
        return {"plugins": mcp.public_view(await mcp.servers(store)), "max": mcp.MAX_SERVERS}

    @app.post("/api/plugins")
    async def plugin_add(body: PluginIn, client_key: str = Depends(require_auth)) -> dict[str, Any]:
        throttle(f"plugin:{client_key}")
        async with client() as http:
            return {"plugins": await guarded(mcp.add(store, http, body.name, body.url, body.token))}

    @app.post("/api/plugins/{server_id}/refresh")
    async def plugin_refresh(server_id: str, client_key: str = Depends(require_auth)) -> dict[str, Any]:
        throttle(f"plugin:{client_key}")
        async with client() as http:
            return {"plugins": await guarded(mcp.refresh(store, http, server_id))}

    @app.patch("/api/plugins/{server_id}/tools/{tool}", dependencies=auth)
    async def plugin_mode(server_id: str, tool: str, body: ModeIn) -> dict[str, Any]:
        return {"plugins": await guarded(mcp.set_mode(store, server_id, tool, body.mode))}

    @app.delete("/api/plugins/{server_id}", dependencies=auth)
    async def plugin_remove(server_id: str) -> dict[str, Any]:
        return {"plugins": await guarded(mcp.remove(store, server_id))}

    # ── nudges ──
    @app.get("/api/nudges", dependencies=auth)
    async def nudges_get() -> dict[str, Any]:
        return await nudges.get_config(store)

    @app.put("/api/nudges", dependencies=auth)
    async def nudges_set(body: NudgeIn) -> dict[str, Any]:
        return await guarded(nudges.set_config(store, body.enabled, body.meetings, body.minutes, body.bills))

    @app.post("/api/nudges/check")
    async def nudges_check(client_key: str = Depends(require_auth)) -> dict[str, Any]:
        """Look now (does not repeat nudges already sent)."""
        throttle(f"nudge-check:{client_key}")
        config = await nudges.get_config(store)
        notifier = getattr(getattr(runtime, "scheduler", None), "push", None)
        out: dict[str, Any] = {"meetings": 0, "bills": 0, "problems": []}
        async with client() as http:
            if config["meetings"]:
                try:
                    out["meetings"] = await nudges.meetings(store, settings, http, notifier, config["minutes"])
                except expenses.ExpenseError as exc:
                    out["problems"].append(str(exc))
            if config["bills"]:
                try:
                    out["bills"] = await nudges.bills(store, settings, notifier)
                except expenses.ExpenseError as exc:
                    out["problems"].append(str(exc))
        return out
