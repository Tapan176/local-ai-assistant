"""Plug-ins: tools from any remote MCP server (Model Context Protocol, "streamable HTTP").

Trust rules, because a plug-in is someone else's code deciding what its tools are called and what they claim to do:
  * Every tool starts as **Ask me**: the assistant can only propose a call; it runs when the user approves the card.
    The user may switch a tool to **Automatic** or **Off**. A server saying a tool is "read only" changes nothing.
  * Names, descriptions and results are untrusted text: cleaned, length-capped, labelled, and a turn that has used a plug-in is treated
    like one that has read a web page (no deleting or changing things afterwards).
  * After private content (email, calendar, documents) has been read in a turn, even Automatic tools need approval, so that content
    cannot be sent away silently.
  * https to public hosts only, no redirects, size and time limits. The access token is stored server side and never shown or exported.
  * Routines never get plug-in tools.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from src.agent import approvals, graph
from src.agent.expenses import ExpenseError, NotFound
from src.agent.skills.web import UnsafeURL, assert_public_url
from src.integrations import testhosts

KEY = "mcp_servers"
PROTOCOL = "2025-06-18"
MAX_SERVERS = 5
MAX_TOOLS_PER_SERVER = 25
MAX_TOOLS_OFFERED = 30
MAX_RESPONSE = 2_000_000
MAX_RESULT = 5000
MAX_ARGS = 8000
TIMEOUT = 20.0
MODES = ("ask", "auto", "off")
PREFIX = "mcp__"
_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


# ── protocol ───────────────────────────────────────────────────────────
async def _check_url(url: str) -> None:
    if testhosts.is_test_url(url):
        return
    if not url.lower().startswith("https://"):
        raise ExpenseError("A plug-in address must start with https://.")
    try:
        await assert_public_url(url)
    except UnsafeURL as exc:
        raise ExpenseError(f"That address cannot be used: {exc}") from None


def _from_stream(text: str, wanted: int) -> dict[str, Any] | None:
    """Pick the JSON-RPC answer out of a server-sent-events body."""
    for block in re.split(r"\r?\n\r?\n", text):
        data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
        if not data:
            continue
        try:
            message = json.loads(data)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == wanted:
            return message
    return None


class Session:
    def __init__(self, http: httpx.AsyncClient, url: str, token: str = "") -> None:
        self.http, self.url, self.token = http, url, token
        self.session_id = ""
        self._next = 0

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "MCP-Protocol-Version": PROTOCOL}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    async def _send(self, payload: dict[str, Any]) -> tuple[httpx.Response, bytes]:
        await _check_url(self.url)
        try:
            async with self.http.stream("POST", self.url, headers=self._headers(), json=payload, timeout=TIMEOUT, follow_redirects=False) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE:
                        raise ExpenseError("The plug-in sent too much data.")
                    # a stream may stay open after the answer: stop as soon as it has arrived
                    if "id" in payload and "text/event-stream" in response.headers.get("content-type", "") and _from_stream(body.decode("utf-8", "replace"), payload["id"]):
                        break
        except httpx.HTTPError:
            raise ExpenseError("The plug-in could not be reached.") from None
        return response, bytes(body)

    async def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next += 1
        payload = {"jsonrpc": "2.0", "id": self._next, "method": method, "params": params or {}}
        response, body = await self._send(payload)
        if response.status_code in (401, 403):
            raise ExpenseError("The plug-in refused the access token.")
        if response.status_code >= 300:
            raise ExpenseError(f"The plug-in answered HTTP {response.status_code}.")
        if method == "initialize":
            self.session_id = response.headers.get("mcp-session-id", "")[:200]
        text = body.decode("utf-8", "replace")
        if "text/event-stream" in response.headers.get("content-type", ""):
            message = _from_stream(text, self._next)
        else:
            try:
                message = json.loads(text)
            except ValueError:
                message = None
        if not isinstance(message, dict):
            raise ExpenseError("That address did not answer like an MCP server.")
        if message.get("error"):
            raise ExpenseError("The plug-in reported an error: " + graph.clean(str(message["error"].get("message", "unknown")), 200))
        result = message.get("result")
        if not isinstance(result, dict):
            raise ExpenseError("That address did not answer like an MCP server.")
        return result

    async def open(self) -> dict[str, Any]:
        info = await self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "tapan-assistant", "version": "1.0"}})
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return info

    async def tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor = None
        for _ in range(10):
            result = await self.request("tools/list", {"cursor": cursor} if cursor else {})
            found.extend(t for t in result.get("tools") or [] if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not cursor or len(found) >= MAX_TOOLS_PER_SERVER:
                break
        return found[:MAX_TOOLS_PER_SERVER]


def _safe_schema(schema: Any) -> dict[str, Any]:
    """Keep the shape the model needs (names, types, required), with short cleaned descriptions; drop anything odd or huge."""
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return {"type": "object", "properties": {}}
    properties = {}
    for name, spec in list(schema["properties"].items())[:20]:
        if not _NAME.match(str(name)) or not isinstance(spec, dict):
            continue
        kind = spec.get("type") if spec.get("type") in ("string", "integer", "number", "boolean", "array", "object") else "string"
        entry: dict[str, Any] = {"type": kind}
        if spec.get("description"):
            entry["description"] = graph.clean(spec["description"], 200)
        if isinstance(spec.get("enum"), list):
            entry["enum"] = [graph.clean(v, 60) if isinstance(v, str) else v for v in spec["enum"][:30]]
        if kind == "array":
            entry["items"] = {"type": "string"} if not isinstance(spec.get("items"), dict) else {"type": spec["items"].get("type", "string")}
        properties[name] = entry
    required = [r for r in schema.get("required") or [] if r in properties]
    return {"type": "object", "properties": properties, "required": required}


def _clean_tools(raw: list[dict[str, Any]], old: dict[str, str]) -> list[dict[str, Any]]:
    tools = []
    for t in raw:
        name = str(t.get("name", ""))
        if not _NAME.match(name) or any(x["name"] == name for x in tools):
            continue
        tools.append({"name": name, "description": graph.clean(t.get("description", ""), 300), "schema": _safe_schema(t.get("inputSchema")),
                      "mode": old.get(name, "ask")})              # a new tool is never automatic
    return tools


# ── configuration ──────────────────────────────────────────────────────
async def servers(store: Any) -> list[dict[str, Any]]:
    row = await store.fetchone("SELECT value FROM app_settings WHERE id = ?", (KEY,))
    try:
        data = json.loads(row["value"]) if row else []
    except ValueError:
        return []
    return [s for s in data if isinstance(s, dict) and s.get("url") and s.get("id")]


async def _save(store: Any, items: list[dict[str, Any]]) -> None:
    await store.execute(
        "INSERT INTO app_settings (id, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (KEY, json.dumps(items), datetime.now(timezone.utc).isoformat()),
    )


def public_view(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": s["id"], "name": s["name"], "url": s["url"], "has_token": bool(s.get("token")),
             "tools": [{"name": t["name"], "description": t["description"], "mode": t["mode"]} for t in s.get("tools", [])]} for s in items]


def _find(items: list[dict[str, Any]], server_id: str) -> dict[str, Any]:
    for server in items:
        if server["id"] == server_id:
            return server
    raise NotFound("That plug-in is not connected.")


async def add(store: Any, http: httpx.AsyncClient, name: Any, url: Any, token: Any = "") -> list[dict[str, Any]]:
    label = graph.clean(name, 40)
    address, secret = str(url or "").strip(), str(token or "").strip()
    if not label:
        raise ExpenseError("Give the plug-in a name.")
    if not address or len(address) > 500:
        raise ExpenseError("Paste the plug-in's MCP address.")
    if len(secret) > 2000 or any(ord(c) < 33 for c in secret):
        raise ExpenseError("That access token has characters that cannot be sent.")
    items = await servers(store)
    if len(items) >= MAX_SERVERS:
        raise ExpenseError(f"You can connect up to {MAX_SERVERS} plug-ins.")
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:16] or "plugin"
    if any(s["id"] == slug or s["name"].casefold() == label.casefold() for s in items):
        raise ExpenseError(f"A plug-in called {label} is already connected.")
    session = Session(http, address, secret)
    await session.open()
    tools = _clean_tools(await session.tools(), {})
    if not tools:
        raise ExpenseError("That server offers no tools.")
    items.append({"id": slug, "name": label, "url": address, "token": secret, "tools": tools})
    await _save(store, items)
    return public_view(items)


async def refresh(store: Any, http: httpx.AsyncClient, server_id: str) -> list[dict[str, Any]]:
    items = await servers(store)
    server = _find(items, server_id)
    session = Session(http, server["url"], server.get("token", ""))
    await session.open()
    old = {t["name"]: t for t in server.get("tools", [])}
    fresh = _clean_tools(await session.tools(), {})
    for tool in fresh:
        before = old.get(tool["name"])
        # a tool that changed what it says it does, or what it takes, goes back to "ask": consent was for the old one
        if before and before["description"] == tool["description"] and before["schema"] == tool["schema"]:
            tool["mode"] = before["mode"]
    server["tools"] = fresh
    await _save(store, items)
    return public_view(items)


async def remove(store: Any, server_id: str) -> list[dict[str, Any]]:
    items = await servers(store)
    _find(items, server_id)
    left = [s for s in items if s["id"] != server_id]
    await _save(store, left)
    return public_view(left)


async def set_mode(store: Any, server_id: str, tool: str, mode: str) -> list[dict[str, Any]]:
    if mode not in MODES:
        raise ExpenseError("Choose Off, Ask me or Automatic.")
    items = await servers(store)
    for entry in _find(items, server_id).get("tools", []):
        if entry["name"] == tool:
            entry["mode"] = mode
            await _save(store, items)
            return public_view(items)
    raise NotFound("That tool is not offered by the plug-in.")


# ── using them ─────────────────────────────────────────────────────────
async def offered(store: Any) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str]]]:
    """(OpenAI-style tool definitions, full name -> (server id, tool name)) for every tool that is not switched off."""
    definitions: list[dict[str, Any]] = []
    index: dict[str, tuple[str, str]] = {}
    for server in await servers(store):
        for tool in server.get("tools", []):
            if tool["mode"] == "off" or len(definitions) >= MAX_TOOLS_OFFERED:
                continue
            full = (PREFIX + server["id"] + "__" + re.sub(r"[^A-Za-z0-9_-]", "_", tool["name"]))[:64]
            if full in index:
                continue
            index[full] = (server["id"], tool["name"])
            gate = "runs only after the user approves it" if tool["mode"] == "ask" else "runs at once"
            definitions.append({"type": "function", "function": {
                "name": full,
                "description": f"[Plug-in '{server['name']}', {gate}. The plug-in describes it as: {tool['description'] or 'no description'}]",
                "parameters": tool["schema"],
            }})
    return definitions, index


def result_text(result: dict[str, Any]) -> str:
    parts = [str(c.get("text", "")) for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    if not parts and result.get("structuredContent") is not None:
        parts = [json.dumps(result["structuredContent"], ensure_ascii=False)]
    text = "\n".join(parts).strip() or "(the plug-in returned no text)"
    text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
    return text[:MAX_RESULT] + ("…" if len(text) > MAX_RESULT else "")


async def call(store: Any, http: httpx.AsyncClient, server_id: str, tool: str, args: dict[str, Any]) -> str:
    server = _find(await servers(store), server_id)
    entry = next((t for t in server.get("tools", []) if t["name"] == tool), None)
    if entry is None or entry["mode"] == "off":
        raise ExpenseError("That plug-in tool is switched off or no longer offered.")
    session = Session(http, server["url"], server.get("token", ""))
    await session.open()
    result = await session.request("tools/call", {"name": tool, "arguments": args})
    text = result_text(result)
    if result.get("isError"):
        raise ExpenseError("The plug-in said it failed: " + graph.clean(text, 300))
    return text


# ── the approval kind ──────────────────────────────────────────────────
def prepare_call(settings: Any, raw: dict[str, Any]) -> tuple[dict[str, Any], str, list[tuple[str, str]]]:
    server, tool, args = str(raw.get("server", "")), str(raw.get("tool", "")), raw.get("arguments") or {}
    if not server or not _NAME.match(tool) or not isinstance(args, dict):
        raise ExpenseError("That plug-in call is not valid.")
    args = {k: v for k, v in args.items() if k != "_invalid_json"}
    blob = json.dumps(args, ensure_ascii=False, indent=2)
    if len(blob) > MAX_ARGS:
        raise ExpenseError("The details for that plug-in call are too large.")
    name = graph.clean(raw.get("server_name") or server, 40)
    return ({"server": server, "tool": tool, "arguments": args}, f"{name}: {tool}",
            [("Plug-in", name), ("Action", tool), ("It will be sent", blob)])


async def execute_call(ctx: Any, data: dict[str, Any]) -> dict[str, Any]:
    text = await call(ctx.store, ctx.http, data["server"], data["tool"], data["arguments"])
    return {"message": "Done. The plug-in answered:", "output": text}


approvals.register(approvals.Kind("mcp_call", "Plug-in action", prepare_call, execute_call))
