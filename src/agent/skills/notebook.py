"""Chat skills for the Work notes and the personal-growth journal: the same service the Work and Growth screens use."""

from __future__ import annotations

from typing import Any

import json

from src.agent import learning, workspace
from src.agent.expenses import ExpenseError
from src.agent.skill import SkillContext, SkillRegistry, schema
from src.agent.skills.core import remember

MAX_BATCH_ITEMS = 20          # keeps one call's JSON well inside the model's reply limit
SECTIONS = ("memory", "work", "growth", "skill")


async def _save(ctx: SkillContext, space: str, args: dict[str, Any]) -> str:
    try:
        note = await workspace.create_note(ctx.store, space=space, kind=args.get("kind"), title=args.get("title") or "", body=args.get("text"), tags=args.get("tags") or "")
    except ExpenseError as exc:
        return str(exc)
    where = "your growth journal" if space == "growth" else "your work notes"
    label = {"rule": "rulebook", "quote": "quotes"}.get(note["kind"], note["kind"])
    return f"Saved to {where} as a {note['kind']} (#{note['id']})." + (" It is in the rulebook." if label == "rulebook" else "")


async def save_growth_note(ctx: SkillContext, args: dict[str, Any]) -> str:
    return await _save(ctx, "growth", args)


async def add_work_note(ctx: SkillContext, args: dict[str, Any]) -> str:
    return await _save(ctx, "work", args)


async def _save_item(ctx: SkillContext, item: dict[str, Any]) -> tuple[bool, str]:
    """Save one item of a batch. Returns (saved, where it went or why it did not)."""
    section = str(item.get("section") or "").strip().lower()
    text = str(item.get("text") or "").strip()
    if section not in SECTIONS:
        return False, f"section must be one of {', '.join(SECTIONS)}"
    if not text:
        return False, "missing text"
    if section == "memory":
        reply = await remember(ctx, {"content": text, "category": item.get("category")})
        return reply.startswith("Remembered"), reply.split(":", 1)[0]
    if section == "skill":
        known = await ctx.store.fetchone("SELECT id FROM lr_skills WHERE lower(name) = lower(?)", (text,))
        if not known and item.get("level") in (None, ""):
            return False, "no level (1-5) given for this new skill: ask the user, do not guess"
        skill = await learning.save_skill(ctx.store, ctx.settings, text, item.get("level"), None, item.get("category"), None)
        return True, f"Skills, level {skill['level']}"
    if await ctx.store.fetchone("SELECT id FROM notes WHERE space = ? AND lower(body) = lower(?)", (section, text)):
        return False, "already saved"
    kind = item.get("kind") or ("thought" if section == "growth" else "note")
    note = await workspace.create_note(ctx.store, space=section, kind=kind, title=item.get("title") or "", body=text, tags="")
    return True, f"{section.title()} {note['kind']} #{note['id']}"


async def save_items(ctx: SkillContext, args: dict[str, Any]) -> Any:
    """Save many facts at once, each into its own section. One bad item never blocks the rest."""
    items = args.get("items")
    if isinstance(items, str):  # some models send the array as a JSON string
        try:
            items = json.loads(items)
        except ValueError:
            return "'items' must be an array of {section, text} objects."
    if not isinstance(items, list) or not items:
        return "Provide a non-empty array of {section, text} objects in 'items'."
    if len(items) > MAX_BATCH_ITEMS:
        return f"Nothing was saved: at most {MAX_BATCH_ITEMS} items per call. Send them in several calls."

    saved: list[str] = []
    skipped: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            skipped.append("an item was not a {section, text} object")
            continue
        try:
            ok, detail = await _save_item(ctx, item)
        except ExpenseError as exc:
            ok, detail = False, str(exc)
        label = " ".join(str(item.get("text") or "").split())[:60]
        (saved if ok else skipped).append(f"{label} -> {detail}")
    return {"summary": f"{len(saved)} saved, {len(skipped)} not saved", "saved": saved, "not_saved": skipped}


async def search_notebook(ctx: SkillContext, args: dict[str, Any]) -> Any:
    spaces = [args["space"]] if args.get("space") else list(workspace.SPACES)
    out: list[dict[str, Any]] = []
    try:
        for space in spaces:
            for n in await workspace.list_notes(ctx.store, space, args.get("kind"), args.get("query"), limit=15):
                out.append({"id": n["id"], "space": n["space"], "kind": n["kind"], "title": n["title"] or None, "text": n["body"][:400], "tags": n["tags"]})
    except ExpenseError as exc:
        return str(exc)
    return out or "Nothing in your notebook matches that."


async def daily_principle(ctx: SkillContext, args: dict[str, Any]) -> Any:
    pick = await workspace.todays_pick(ctx.store, ctx.settings)
    if not pick:
        return "Your rulebook, lessons and quotes are empty. Save one first (for example: save this as a rule: …)."
    return {"kind": pick["kind"], "title": pick["title"] or None, "text": pick["body"]}


def register(registry: SkillRegistry) -> None:
    registry.add(
        "save_items",
        "Save SEVERAL facts in one call, each into the right section. Use whenever the user gives two or more things to save (a list, bullets, "
        "a profile). section: 'memory' = personal facts about the user (identity, preferences, people, history); 'work' = jobs, employers, "
        "work projects and work plans; 'growth' = goals, learnings, lessons, rules; 'skill' = a skill (text is only the skill name, and level "
        f"is needed for a new one). One item per fact, in the user's own words, never merged or shortened. At most {MAX_BATCH_ITEMS} items per "
        "call: call again until everything is saved. Tell the user only what the result lists as saved.",
        schema({
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "section": {"type": "string", "enum": list(SECTIONS)}, "text": {"type": "string"},
                "kind": {"type": "string", "description": "work: note | plan | meeting | idea. growth: learning | lesson | quote | thought | rule."},
                "title": {"type": "string"}, "category": {"type": "string", "description": "memory: profile | preference | person | goal | general."},
                "level": {"type": "integer", "minimum": 1, "maximum": 5, "description": "skill only, and only if the user said it."},
            }, "required": ["section", "text"]}},
        }, ["items"]),
        save_items,
    )
    registry.add(
        "save_growth_note",
        "Save something to the user's personal-growth journal: a learning (something they just learned), a lesson (from an experience), "
        "a quote, a thought, or a rule (a personal rule for living, kept in their rulebook). Use when they say 'note this lesson', "
        "'save this quote', 'add a rule: …'. Keep their own wording.",
        schema({
            "kind": {"type": "string", "enum": list(workspace.GROWTH_KINDS)}, "text": {"type": "string", "description": "What to save, in the user's words."},
            "title": {"type": "string", "description": "Optional short title, or the source/author for a quote."}, "tags": {"type": "string", "description": "Optional, comma-separated."},
        }, ["kind", "text"]),
        save_growth_note,
    )
    registry.add(
        "add_work_note",
        "Save a work note, plan, meeting note or idea to the user's Work section. For something to DO use add_task instead.",
        schema({
            "kind": {"type": "string", "enum": list(workspace.WORK_KINDS)}, "text": {"type": "string"},
            "title": {"type": "string"}, "tags": {"type": "string", "description": "Optional, comma-separated."},
        }, ["text"]),
        add_work_note,
    )
    registry.add(
        "search_notebook",
        "Search the user's work notes and growth journal (learnings, lessons, quotes, thoughts, rules) by text or tag. Use for 'what did I learn about …', "
        "'what are my rules about …', 'my notes on the Q3 plan'.",
        schema({
            "query": {"type": "string"}, "space": {"type": "string", "enum": list(workspace.SPACES)},
            "kind": {"type": "string", "description": "Optional kind filter (needs `space`)."},
        }),
        search_notebook,
    )
    registry.add(
        "daily_principle",
        "One rule, quote or lesson from the user's growth journal for today (the same one all day). Use for 'remind me of my rules', 'a thought for today'.",
        schema(),
        daily_principle,
    )
