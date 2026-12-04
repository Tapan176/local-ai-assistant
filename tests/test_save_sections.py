"""Saving a pasted profile: every fact reaches its own section, long messages survive "continue", memories can be seen.

All names here are invented."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from src.agent import loop
from src.agent.skill import SkillContext
from src.agent.skills import build_registry
from src.config.settings import Settings
from src.interfaces.websocket_api import create_api
from src.main import build_runtime
from src.storage.sqlite_store import SQLiteStore


@pytest.fixture
def settings():
    return Settings(llm_provider="mock", environment="local", sqlite_path=":memory:", timezone="UTC")


@pytest.fixture
async def ctx(settings):
    store = SQLiteStore(":memory:")
    await store.initialize()
    async with httpx.AsyncClient() as http:
        yield SkillContext(settings=settings, store=store, http=http, session_id="s")


async def save(ctx, items):
    ok, text = await build_registry(ctx.settings).execute("save_items", {"items": items}, ctx)
    assert ok
    return json.loads(text)


async def count(ctx, sql):
    return (await ctx.store.fetchone(sql))["n"]


ITEMS = [
    {"section": "memory", "text": "Lives in Lisbon", "category": "profile"},
    {"section": "work", "text": "Builds billing services at Quillon Labs"},
    {"section": "work", "text": "Move reports to the new queue", "kind": "plan"},
    {"section": "growth", "text": "Ship one side project"},
    {"section": "skill", "text": "Rust", "level": 2},
]


async def test_one_call_puts_each_item_in_its_own_section(ctx):
    result = await save(ctx, ITEMS)
    assert result["summary"] == "5 saved, 0 not saved"
    assert await count(ctx, "SELECT COUNT(*) AS n FROM memories") == 1
    assert await count(ctx, "SELECT COUNT(*) AS n FROM notes WHERE space = 'work'") == 2
    assert await count(ctx, "SELECT COUNT(*) AS n FROM notes WHERE space = 'growth' AND kind = 'thought'") == 1
    assert await count(ctx, "SELECT COUNT(*) AS n FROM lr_skills WHERE level = 2") == 1


async def test_saving_the_same_list_again_adds_nothing(ctx):
    await save(ctx, ITEMS)
    await save(ctx, ITEMS)
    assert await count(ctx, "SELECT COUNT(*) AS n FROM memories") == 1
    assert await count(ctx, "SELECT COUNT(*) AS n FROM notes") == 3
    assert await count(ctx, "SELECT COUNT(*) AS n FROM lr_skills") == 1


async def test_a_bad_item_is_reported_and_does_not_block_the_rest(ctx):
    result = await save(ctx, [{"section": "skill", "text": "Elixir"}, {"section": "nowhere", "text": "x"}, {"section": "work", "text": "y", "kind": "poem"},
                              {"section": "memory", "text": "Prefers tea"}])
    assert result["summary"] == "1 saved, 3 not saved"
    assert "ask the user" in result["not_saved"][0]
    assert await count(ctx, "SELECT COUNT(*) AS n FROM lr_skills") == 0          # a level is never invented


async def test_an_oversized_batch_saves_nothing_and_says_so(ctx):
    ok, text = await build_registry(ctx.settings).execute("save_items", {"items": [{"section": "memory", "text": f"fact {i}"} for i in range(21)]}, ctx)
    assert ok and text.startswith("Nothing was saved")
    assert await count(ctx, "SELECT COUNT(*) AS n FROM memories") == 0


def test_outside_content_cannot_trigger_a_bulk_save():
    assert loop.refusal("save_items", {"fetch_url"})


async def test_a_long_recent_message_is_replayed_whole_and_an_old_one_is_not(settings):
    store = SQLiteStore(":memory:")
    await store.initialize()
    for i in range(6):
        await store.execute(
            'INSERT INTO episodes (session_id, "timestamp", user_text, assistant_text, emotional_state) VALUES (?, ?, ?, ?, ?)',
            ("s", "t", f"{i}" * 4000, "ok", "neutral"),
        )
    agent = loop.AgentLoop(settings, None, build_registry(settings), store, lambda s: None)
    users = [m["content"] for m in await agent._history("s") if m["role"] == "user"]
    assert [len(u) == 4000 for u in users] == [False, False, True, True, True, True]


def test_who_the_user_is_stays_in_the_prompt_when_newer_facts_pile_up():
    rows = [{"id": i, "category": "general", "content": "x" * 200} for i in range(100, 1, -1)] + [{"id": 1, "category": "profile", "content": "Name: Zorya"}]
    picked = loop._pick_memories(rows)
    assert picked[0]["id"] == 1 and picked[-1]["id"] == 100
    assert sum(len(m["content"]) for m in picked) <= loop.MEMORY_BLOCK_CHARS


def test_memories_can_be_listed_and_forgotten_over_the_api():
    settings = Settings(llm_provider="mock", environment="local", sqlite_path=":memory:", timezone="UTC", api_token="s3cret")
    runtime = asyncio.run(build_runtime(settings))
    app = create_api(runtime.orchestrator, settings, runtime=runtime)
    auth = {"Authorization": "Bearer s3cret"}
    with TestClient(app) as client:
        assert client.get("/api/memories").status_code == 401
        assert client.delete("/api/memories/1").status_code == 401
        client.portal.call(runtime.sqlite_store.execute, "INSERT INTO memories (content, category, created_at) VALUES ('Prefers tea', 'preference', 't')")
        body = client.get("/api/memories", headers=auth).json()
        assert body["total"] == 1 and body["memories"][0]["content"] == "Prefers tea"
        assert client.delete(f"/api/memories/{body['memories'][0]['id']}", headers=auth).json() == {"ok": True}
        assert client.delete("/api/memories/999", headers=auth).status_code == 404
        assert client.get("/api/memories", headers=auth).json()["total"] == 0


def test_one_oversized_fact_does_not_empty_the_memory_block():
    rows = [{"id": 2, "category": "profile", "content": "x" * (loop.MEMORY_BLOCK_CHARS + 1)}, {"id": 1, "category": "profile", "content": "Name: Zorya"}]
    assert [m["id"] for m in loop._pick_memories(rows)] == [1]
