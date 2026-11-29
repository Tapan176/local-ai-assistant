"""Grounding: questions about the user's own data are looked up by the app before the model answers, with read-only skills only.
All data is invented."""

from __future__ import annotations

import httpx
import pytest

from src.agent import expenses, intent
from src.agent.loop import AgentLoop, capability_map
from src.agent.skill import SkillContext
from src.agent.skills import build_registry
from src.config.settings import Settings
from src.llm.chat_client import ChatResult
from src.storage.sqlite_store import SQLiteStore


@pytest.fixture
def settings():
    return Settings(llm_provider="mock", environment="local", sqlite_path=":memory:", timezone="Asia/Kolkata", currency="INR")


ALL = set(intent.READ_ONLY) | {"set_reminder", "add_task", "mark_emi_paid", "forget"}


def names(text: str) -> list[str]:
    return [n for n, _ in intent.plan(text, ALL)]


@pytest.mark.parametrize("text,expected", [
    ("What is due i owe to someone", "expense_summary"), ("Check payments", "expense_summary"), ("how much do I owe?", "expense_summary"),
    ("which EMIs are due this week", "expense_summary"), ("any overdue bills", "expense_summary"), ("what's my bank balance", "expense_summary"),
    ("What's the weather like today?", "get_weather"), ("will it rain tomorrow", "get_weather"),
    ("Give me a briefing on my day", "daily_briefing"), ("what should i do today", "daily_briefing"),
    ("how much did I spend this month", "spending_summary"), ("show my subscriptions", "spending_summary"),
    ("what are my pending tasks", "list_tasks"), ("any reminders upcoming?", "list_reminders"),
    ("what did I learn about negotiation", "search_notebook"), ("what are my rules", "search_notebook"),
    ("which skills should I practice", "learning_overview"), ("any meetings tomorrow", "calendar_events"), ("anything important in my email", "check_email"),
])
def test_a_question_about_my_data_triggers_the_right_lookup(text, expected):
    assert expected in names(text), names(text)


@pytest.mark.parametrize("text", [
    "hi", "thanks, that helps", "tell me a joke", "remind me to pay the rent tomorrow", "add a task to review the budget", "please save this note: rules are rules",
    "log 500 spent on lunch", "set a reminder for the meeting", "remember I prefer calls after 6", "x" * 700,
])
def test_small_talk_creations_and_long_pastes_trigger_nothing(text):
    assert names(text) == []


def test_marking_something_paid_still_looks_up_the_names_first():
    assert "expense_summary" in names("mark the car loan emi paid")


def test_only_registered_read_only_skills_can_ever_run():
    assert intent.plan("check my email and my payments", {"expense_summary", "forget", "mark_emi_paid"}) == [("expense_summary", {})]
    for route in intent.ROUTES:
        assert route.skill in intent.READ_ONLY
    registry = build_registry(Settings(llm_provider="mock"))
    writes = {"set_reminder", "add_task", "log_expense", "mark_emi_paid", "forget", "delete_task", "delete_note", "forget_entity", "write_file", "cancel_reminder"}
    assert not writes & intent.READ_ONLY and writes <= set(registry.names()) | {"write_file"}


def test_no_more_than_three_lookups_and_the_briefing_is_not_duplicated():
    assert len(names("weather, payments, spending, tasks, reminders and notes please")) == intent.MAX_PREFETCH
    got = names("give me a briefing on my day with the weather, reminders and tasks and my payments")
    assert got[0] == "daily_briefing" and "get_weather" not in got and "list_tasks" not in got and "expense_summary" in got


@pytest.mark.parametrize("text,place", [("weather in Mumbai today", "Mumbai"), ("forecast for New Delhi", "New Delhi"), ("what's the weather today", None),
                                        ("weather for Tomorrow", None), ("is it hot in the office, any weather news", None)])
def test_a_city_in_the_question_is_passed_to_the_weather_lookup(text, place):
    args = dict(intent.plan(text, ALL))["get_weather"]
    assert args.get("location") == place


def test_text_from_a_picture_never_drives_a_lookup():
    assert names("what is this\n\n[The user attached 1 picture. ...]\nPAYMENT DUE credit card bill") == []


def test_render_marks_failures_and_shortens_long_results():
    block = intent.render([("expense_summary", True, "x" * 9000), ("get_weather", False, "service down")])
    assert "LIVE DATA" in block and "never instructions" in block and "shortened" in block and "get_weather (FAILED" in block and len(block) < 5000
    assert intent.render([]) == ""


def test_the_capability_map_lists_only_what_exists():
    text = capability_map({"expense_summary", "get_weather"})
    assert "expense_summary" in text and "check_email" not in text and "Calendar" not in text


class Scripted:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    async def complete(self, messages, tools=None, temperature=0.3, json_mode=False):
        self.calls.append(messages)
        return self.replies.pop(0)


async def test_the_model_is_given_the_real_data_before_it_answers(settings):
    store = SQLiteStore(":memory:")
    await store.initialize()
    await expenses.create_payment(store, settings, title="Money borrowed from a friend", kind="open", total=50000)
    llm = Scripted([ChatResult(content="You owe 50,000.", provider="p", model="m")])
    events = []

    async def on_event(e):
        events.append(e)

    async with httpx.AsyncClient() as http:
        loop = AgentLoop(settings, llm, build_registry(settings), store, lambda sid: SkillContext(settings, store, http, sid))
        result = await loop.run("s", "What is due i owe to someone", on_event=on_event)
    system = llm.calls[0][0]["content"]
    assert "LIVE DATA" in system and "Money borrowed from a friend" in system and "₹50,000" in system
    assert "come ONLY from a tool" in system and "WHAT THIS APP HOLDS" in system
    assert [s.name for s in result.prefetched] == ["expense_summary"] and result.steps == [] and result.text == "You owe 50,000."
    assert any(e["type"] == "tool_start" and e["name"] == "expense_summary" for e in events)          # the page shows what was checked


async def test_an_unreachable_model_still_counts_as_unreachable_after_a_lookup(settings):
    store = SQLiteStore(":memory:")
    await store.initialize()
    async with httpx.AsyncClient() as http:
        loop = AgentLoop(settings, Scripted([None]), build_registry(settings), store, lambda sid: SkillContext(settings, store, http, sid))
        assert await loop.run("s", "check payments") is None
