"""Chat skills for the Skills & Learning section: the same service the screen uses."""

from __future__ import annotations

from typing import Any

from src.agent import learning
from src.agent.expenses import ExpenseError
from src.agent.skill import SkillContext, SkillRegistry, schema


def _brief(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": s["id"], "skill": s["name"], "category": s["category"] or None, "level": f"{s['level']} ({s['level_name']})", "target": f"{s['target']} ({s['target_name']})",
        "last_practised": s["last_practiced"], "minutes_this_week": s["minutes_week"], "plan": f"{s['steps_done']}/{s['steps_total']} steps done" if s["steps_total"] else "no plan yet",
        "next_step": s["next_step"]["title"] if s["next_step"] else None,
    }


async def list_skills(ctx: SkillContext, args: dict[str, Any]) -> Any:
    skills = await learning.list_skills(ctx.store, ctx.settings, args.get("query"))
    return [_brief(s) for s in skills] or "No skills saved yet. Add one with save_skill."


async def learning_overview(ctx: SkillContext, args: dict[str, Any]) -> Any:
    skills = await learning.list_skills(ctx.store, ctx.settings)
    if not skills:
        return "No skills saved yet. Ask the user which skills they know (and their level) or want to learn, then call save_skill."
    ov = await learning.overview(ctx.store, ctx.settings, skills)
    return {"overview": ov, "skills": [_brief(s) for s in skills[:40]]}


async def save_skill(ctx: SkillContext, args: dict[str, Any]) -> str:
    try:
        s = await learning.save_skill(ctx.store, ctx.settings, args.get("name"), args.get("level"), args.get("target_level"), args.get("category"), args.get("notes"))
    except ExpenseError as exc:
        return str(exc)
    return f"Saved skill {s['name']}: level {s['level']} ({s['level_name']}), target {s['target']} ({s['target_name']})."


async def log_practice(ctx: SkillContext, args: dict[str, Any]) -> str:
    try:
        skill = await learning.find_skill(ctx.store, args.get("skill"))
        s = await learning.log_practice(ctx.store, ctx.settings, skill["id"], args.get("minutes"), args.get("note") or "", args.get("date"))
    except ExpenseError as exc:
        return str(exc)
    return f"Logged practice for {s['name']}: {s['minutes_week']} minutes in the last 7 days."


async def save_learning_plan(ctx: SkillContext, args: dict[str, Any]) -> str:
    try:
        skill = await learning.find_skill(ctx.store, args.get("skill"))
        s = await learning.save_plan(ctx.store, ctx.settings, skill["id"], args.get("steps"))
    except ExpenseError as exc:
        return str(exc)
    return f"Plan saved for {s['name']}: {s['steps_total']} steps. Next: {s['next_step']['title'] if s['next_step'] else 'nothing left'}."


async def complete_learning_step(ctx: SkillContext, args: dict[str, Any]) -> str:
    try:
        skill = await learning.find_skill(ctx.store, args.get("skill"))
        current = await learning.get_skill(ctx.store, ctx.settings, skill["id"])
        wanted = args.get("step_number")
        if wanted in (None, ""):
            step = current["next_step"]
        else:
            step = next((x for x in current["steps"] if str(x["seq"]) == str(wanted).strip()), None)
        if not step:
            return f"{current['name']} has no such open step."
        s = await learning.set_step_done(ctx.store, ctx.settings, step["id"], True)
    except ExpenseError as exc:
        return str(exc)
    return f"Step done: {step['title']}. {s['steps_done']}/{s['steps_total']} complete. Next: {s['next_step']['title'] if s['next_step'] else 'the plan is finished'}."


def register(registry: SkillRegistry) -> None:
    level = {"type": "integer", "minimum": 1, "maximum": 5, "description": "1 Beginner, 2 Basic, 3 Intermediate, 4 Advanced, 5 Expert"}
    registry.add("list_skills", "The user's skills with their level (1-5), target, last practice and next learning step.",
                 schema({"query": {"type": "string", "description": "Optional name or category filter."}}), list_skills)
    registry.add("learning_overview", "Learning at a glance: streak, minutes this week, what to practise today and each skill's next step. "
                 "Use for 'what should I learn or practise', 'how is my learning going'.", schema(), learning_overview)
    registry.add(
        "save_skill", "Add a skill the user knows or wants to learn, or update its level, target, category or notes. Ask for the level if they did not say one.",
        schema({"name": {"type": "string"}, "level": level, "target_level": level, "category": {"type": "string"}, "notes": {"type": "string"}}, ["name"]), save_skill,
    )
    registry.add("log_practice", "Record that the user practised or studied a skill.",
                 schema({"skill": {"type": "string", "description": "Skill name or id."}, "minutes": {"type": "integer"}, "note": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD, default today."}}, ["skill", "minutes"]),
                 log_practice)
    registry.add(
        "save_learning_plan",
        "Save a step-by-step learning plan you wrote for one of the user's skills (replaces the unfinished steps). Show the user the plan too.",
        schema({"skill": {"type": "string"}, "steps": {"type": "array", "items": {"type": "object", "properties": {"title": {"type": "string"}, "detail": {"type": "string"}}, "required": ["title"]}}}, ["skill", "steps"]),
        save_learning_plan,
    )
    registry.add("complete_learning_step", "Mark a step of a skill's learning plan as done (the next open one if no number is given). Only when the user says they finished it.",
                 schema({"skill": {"type": "string"}, "step_number": {"type": "integer"}}, ["skill"]), complete_learning_step)
