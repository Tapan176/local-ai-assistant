"""When the AI provider fails (no credit, bad key, rate limit, outage) the app must say so plainly, fail fast, keep trying cheaper routes,
and never fall back to something that changes data on a guess. All keys and names here are invented."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from src.agent import digest, workspace
from src.agent.service import AgentOrchestrator
from src.config.settings import Settings
from src.llm.chat_client import DEFAULT_MAX_TOKENS, ChatClient
from src.storage.sqlite_store import SQLiteStore

MSG = [{"role": "user", "content": "hi"}]


def make(handler, **overrides):
    s = Settings(llm_provider="openrouter", openrouter_api_key="test-key-not-real", environment="local", sqlite_path=":memory:",
                 ollama_url="http://127.0.0.1:9/api/chat", **overrides)
    return ChatClient(s, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def ok(model="m"):
    return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})


async def test_no_credit_is_explained_and_not_retried_on_every_message():
    calls = []

    def handler(req):
        if "openrouter" in str(req.url):
            calls.append(json.loads(req.content)["model"])
        return httpx.Response(402, json={"error": {"message": "Insufficient credits", "code": 402}})

    c = make(handler, openrouter_model="paid/a", openrouter_fallback_model="paid/b", openrouter_free_model="")
    assert await c.complete(MSG) is None
    assert calls == ["paid/a", "paid/b"]
    assert "out of credit" in c.explain_failure() and "openrouter.ai/credits" in c.explain_failure()
    before = len(calls)
    assert await c.complete(MSG) is None                                  # the second message does not hammer a provider that said 402
    assert len(calls) == before
    pause = c._cooldown["openrouter:paid/a"] - time.monotonic()
    assert 60 < pause <= 90                                              # long enough not to retry every message, short enough to recover soon after a top-up


async def test_chat_comes_back_by_itself_after_credit_is_added():
    state = {"credit": False}

    def handler(req):
        return ok() if state["credit"] else httpx.Response(402, json={"error": {"message": "Insufficient credits"}})

    c = make(handler, openrouter_free_model="")
    assert await c.complete(MSG) is None
    state["credit"] = True
    for key in c._cooldown:
        c._cooldown[key] = time.monotonic() - 1                          # the pause has passed
    got = await c.complete(MSG)
    assert got and got.content == "hello" and c.explain_failure() == ""


async def test_a_free_model_is_the_last_resort_when_the_paid_ones_are_refused():
    seen = []

    def handler(req):
        model = json.loads(req.content)["model"]
        seen.append(model)
        return ok() if model == "openrouter/free" else httpx.Response(402, json={"error": {"message": "Insufficient credits"}})

    c = make(handler, openrouter_model="paid/a", openrouter_fallback_model="paid/b", openrouter_free_model="vendor/named:free, openrouter/free")
    got = await c.complete(MSG)
    assert got and got.content == "hello" and got.model == "openrouter/free"
    assert seen == ["paid/a", "paid/b", "vendor/named:free", "openrouter/free"]            # named free models first, the random router last
    assert c.explain_failure() == ""                                      # a success clears the problem


def test_the_default_free_models_are_named_tool_capable_ones_with_the_router_last():
    chain = Settings(llm_provider="mock").openrouter_free_model.split(",")
    assert chain[-1] == "openrouter/free" and len(chain) >= 3 and all(m.endswith(":free") for m in chain[:-1])


async def test_the_free_model_can_be_switched_off():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content)["model"])
        return httpx.Response(500)

    c = make(handler, openrouter_model="paid/a", openrouter_fallback_model="paid/b", openrouter_free_model="")
    await c.complete(MSG)
    assert "openrouter/free" not in seen


@pytest.mark.parametrize("status,words", [(401, "rejected the API key"), (403, "rejected the API key"), (429, "rate limiting"), (500, "returned errors")])
async def test_each_failure_kind_has_its_own_plain_explanation(status, words):
    c = make(lambda req: httpx.Response(status), openrouter_free_model="")
    assert await c.complete(MSG) is None
    assert words in c.explain_failure()


async def test_a_network_failure_is_explained_as_such():
    def handler(req):
        raise httpx.ConnectError("no route")

    c = make(handler, openrouter_free_model="")
    assert await c.complete(MSG) is None and "network" in c.explain_failure()


async def test_replies_never_ask_for_the_models_whole_window():
    sent = {}

    def handler(req):
        sent.update(json.loads(req.content))
        return ok()

    await make(handler).complete(MSG)
    assert sent["max_tokens"] == DEFAULT_MAX_TOKENS


async def test_a_small_balance_gets_a_smaller_request_instead_of_an_error():
    limits = []

    def handler(req):
        body = json.loads(req.content)
        limits.append(body["max_tokens"])
        if body["max_tokens"] > 900:
            return httpx.Response(402, json={"error": {"message": "This request requires more credits, or fewer max_tokens. You requested up to 2048 tokens, but can only afford 900."}})
        return ok()

    got = await make(handler).complete(MSG)
    assert got and got.content == "hello" and limits == [2048, 880]


async def test_a_pictures_failure_is_explained_too():
    c = make(lambda req: httpx.Response(402), openrouter_free_model="")
    assert await c.complete_vision(MSG) is None and "out of credit" in c.explain_failure()


# ── the fallback gateway ───────────────────────────────────────────────
GATEWAY = {"omniroute_url": "https://gateway.example.test/v1/", "omniroute_api_key": "test-gateway-key-not-real"}


async def test_the_gateway_answers_when_openrouter_refuses_the_key():
    seen = []

    def handler(req):
        seen.append((req.url.host, str(req.url.path), req.headers.get("authorization")))
        return ok() if req.url.host == "gateway.example.test" else httpx.Response(401)

    c = make(handler, openrouter_model="paid/a", openrouter_fallback_model="paid/b", openrouter_free_model="free/c", **GATEWAY)
    got = await c.complete(MSG)
    assert got and got.content == "hello" and got.provider == "omniroute" and c.explain_failure() == ""
    # one refusal is enough: the same key is not offered for every other model, now or on the next message
    assert [h for h, _, _ in seen] == ["openrouter.ai", "gateway.example.test"]
    assert seen[1][1] == "/v1/chat/completions" and seen[1][2] == "Bearer test-gateway-key-not-real"
    assert seen[0][2] == "Bearer test-key-not-real"                         # each provider only ever sees its own key
    await c.complete(MSG)
    assert [h for h, _, _ in seen][2:] == ["gateway.example.test"]


async def test_without_a_gateway_key_only_openrouter_is_used():
    c = make(lambda req: ok(), omniroute_url=GATEWAY["omniroute_url"])
    assert [e.name for e in c.endpoints()] == ["openrouter", "ollama"]


async def test_when_both_providers_fail_both_are_named_with_what_to_fix():
    def handler(req):
        if req.url.host == "openrouter.ai":
            return httpx.Response(401)
        raise httpx.ConnectError("asleep")

    c = make(handler, openrouter_free_model="", **GATEWAY)
    assert await c.complete(MSG) is None
    why = c.explain_failure()
    assert "OpenRouter) rejected the API key" in why and "OPENROUTER_API_KEY" in why and "could not reach the AI provider (OmniRoute)" in why
    assert "test-gateway-key" not in why and "test-key" not in why


# ── NVIDIA NIM ─────────────────────────────────────────────────────────
NIM = {"nvidia_api_key": "test-nim-key-not-real", "nvidia_model": "vendor/fast, vendor/big"}


def nim(handler, **overrides):
    s = Settings(llm_provider="nvidia", environment="local", sqlite_path=":memory:", ollama_url="http://127.0.0.1:9/api/chat", **{**NIM, **overrides})
    return ChatClient(s, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_nvidia_is_asked_first_when_chosen_with_its_own_key_and_models():
    seen = []

    def handler(req):
        model = json.loads(req.content)["model"]
        seen.append((str(req.url), req.headers.get("authorization"), model))
        return ok() if model == "vendor/big" else httpx.Response(500)

    c = nim(handler, openrouter_api_key="test-key-not-real")
    assert [e.name for e in c.endpoints()] == ["nvidia", "openrouter", "ollama"] and c.configured
    got = await c.complete(MSG)
    assert got.provider == "nvidia" and got.model == "vendor/big"
    assert seen == [("https://integrate.api.nvidia.com/v1/chat/completions", "Bearer test-nim-key-not-real", m) for m in ("vendor/fast", "vendor/big")]


async def test_openrouter_still_comes_first_when_it_is_chosen_and_nvidia_backs_it_up():
    c = make(lambda req: ok() if "nvidia" in req.url.host else httpx.Response(401), **NIM)
    assert [e.name for e in c.endpoints()] == ["openrouter", "nvidia", "ollama"]
    assert (await c.complete(MSG)).provider == "nvidia"


async def test_a_missing_or_refused_nvidia_key_is_named():
    c = nim(lambda req: httpx.Response(401), nvidia_api_key="", openrouter_api_key="test-key-not-real", openrouter_free_model="")
    assert await c.complete(MSG) is None
    assert c.explain_failure().startswith("NVIDIA NIM is selected but NVIDIA_API_KEY is not set.")
    c = nim(lambda req: httpx.Response(403))
    assert await c.complete(MSG) is None
    assert "NVIDIA NIM) rejected the API key" in c.explain_failure() and "NVIDIA_API_KEY" in c.explain_failure()


@pytest.mark.parametrize("raw,shown", [
    ("<think>secret plan</think>Hello", "Hello"),
    ("the model thinking aloud</think>\n\nHello", "Hello"),
    ("Hello, the tag <think> is written like that", "Hello, the tag <think> is written like that"),
])
async def test_private_reasoning_never_reaches_the_user(raw, shown):
    c = nim(lambda req: httpx.Response(200, json={"choices": [{"message": {"content": raw, "reasoning_content": "secret"}}]}))
    assert (await c.complete(MSG)).content == shown


async def test_a_reply_cut_off_mid_thought_is_not_an_answer_and_the_next_model_is_tried():
    def handler(req):
        cut = json.loads(req.content)["model"] == "vendor/fast"
        return httpx.Response(200, json={"choices": [{"message": {"content": "<think>still going" if cut else "hello"}}]})

    got = await nim(handler).complete(MSG)
    assert got.content == "hello" and got.model == "vendor/big"


async def test_a_model_that_refuses_json_mode_is_asked_again_without_it():
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(400) if "response_format" in bodies[-1] else ok()

    got = await nim(handler).complete(MSG, json_mode=True)
    assert got.content == "hello" and [("response_format" in b) for b in bodies] == [True, False]


async def test_pictures_go_to_the_nvidia_vision_models():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content)["model"])
        return ok()

    await nim(handler, nvidia_vision_model="vendor/eyes").complete_vision(MSG)
    assert seen == ["vendor/eyes"]


def test_nvidia_settings_come_from_the_environment(monkeypatch):
    for name in ("NVIDIA_API_KEY", "NVIDIA_BASE_URL", "NVIDIA_MODEL", "NVIDIA_VISION_MODEL", "NVIDIA_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    s = Settings.from_env()
    assert s.nvidia_api_key == "" and s.nvidia_url == "https://integrate.api.nvidia.com/v1" and s.nvidia_model.split(",")[0] == "z-ai/glm-5.3-flash"
    monkeypatch.setenv("NVIDIA_API_KEY", "test-nim-key-not-real")
    monkeypatch.setenv("NVIDIA_BASE_URL", "https://nim.example.test/v1/")
    monkeypatch.setenv("NVIDIA_MODEL", "vendor/one")
    s = Settings.from_env()
    assert (s.nvidia_api_key, s.nvidia_url, s.nvidia_model) == ("test-nim-key-not-real", "https://nim.example.test/v1", "vendor/one")
    assert s.openrouter_api_key != s.nvidia_api_key and s.omniroute_api_key != s.nvidia_api_key        # each provider has its own key


# ── what the user sees when the AI is down ─────────────────────────────
class DeadLLM:
    configured = True

    def __init__(self, why):
        self.why = why

    def explain_failure(self):
        return self.why

    async def complete(self, *a, **k):
        return None


class Legacy:
    called = 0

    async def handle_user_input(self, session_id, user_text):
        Legacy.called += 1
        raise AssertionError("the legacy pipeline must not run when the AI is down")


@pytest.fixture
async def facade():
    import httpx as _httpx

    from src.agent.loop import AgentLoop
    from src.agent.skill import SkillContext
    from src.agent.skills import build_registry

    store = SQLiteStore(":memory:")
    await store.initialize()
    settings = Settings(llm_provider="openrouter", openrouter_api_key="k", environment="local", sqlite_path=":memory:", timezone="Asia/Kolkata", currency="INR")
    async with _httpx.AsyncClient() as http:
        loop = AgentLoop(settings, DeadLLM("The AI provider (OpenRouter) says the account is out of credit."), build_registry(settings), store,
                         lambda sid: SkillContext(settings, store, http, sid))
        yield AgentOrchestrator(settings, loop, Legacy(), type("E", (), {"add_turn": staticmethod(lambda t: None)})()), store, settings


@pytest.mark.parametrize("text", ["I spent 500 on lunch", "add task buy milk", "remind me to call mom tomorrow at 5pm", "what is the weather"])
async def test_nothing_is_changed_and_the_reason_is_given_when_the_ai_is_down(facade, text):
    orch, store, _ = facade
    reply = await orch.handle_user_input("s", text)
    assert "basic mode" in reply.text and "out of credit" in reply.text and "not changed anything" in reply.text
    assert Legacy.called == 0
    for table in ("reminders", "tasks", "financial_transactions", "ex_spend", "memories"):
        assert (await store.fetchone(f"SELECT COUNT(*) AS n FROM {table}"))["n"] == 0, table


async def test_a_briefing_request_still_gets_a_real_answer_from_your_own_data(facade):
    orch, store, settings = facade
    await workspace.create_task(store, settings, title="Call the vendor", due=workspace.timeutil.now(settings).date().isoformat())
    reply = await orch.handle_user_input("s", "Give me a briefing on my day")
    assert "basic mode" in reply.text and "Here is your day, from your own data" in reply.text and "Call the vendor" in reply.text
    assert reply.text.count("Good morning") == 1 and "remember about you" not in reply.text


async def test_the_mock_provider_keeps_the_legacy_pipeline_for_offline_development():
    s = Settings(llm_provider="mock", environment="local", sqlite_path=":memory:")
    from src.main import build_runtime

    rt = await build_runtime(s)
    reply = await rt.orchestrator.handle_user_input("s", "hello")
    assert reply.debug.get("basic") is None and reply.text
