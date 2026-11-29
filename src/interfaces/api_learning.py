"""Authenticated REST routes for the Skills and Learning screen."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.agent import expenses, learning, timeutil
from src.config.settings import Settings


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillIn(_Body):
    name: str = Field(max_length=200)
    level: int | None = Field(default=None, ge=1, le=5)
    target: int | None = Field(default=None, ge=1, le=5)
    category: str = Field(default="", max_length=100)
    notes: str = Field(default="", max_length=2000)


class SkillPatch(_Body):
    name: str | None = Field(default=None, max_length=200)
    level: int | None = Field(default=None, ge=1, le=5)
    target: int | None = Field(default=None, ge=1, le=5)
    category: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)


class PracticeIn(_Body):
    minutes: int = Field(ge=1, le=1440)
    note: str = Field(default="", max_length=600)
    date: str | None = Field(default=None, max_length=30)


class StepIn(_Body):
    title: str = Field(max_length=400)
    detail: str = Field(default="", max_length=1200)


class StepPatch(_Body):
    done: bool = True


def register(app: FastAPI, *, runtime: Any, settings: Settings, require_auth: Callable, limiter: Any) -> None:
    store = runtime.sqlite_store
    auth = [Depends(require_auth)]

    async def guarded(coro: Any) -> Any:
        try:
            return await coro
        except expenses.ExpenseError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None

    @app.get("/api/learning", dependencies=auth)
    async def learning_all() -> dict[str, Any]:
        skills = await guarded(learning.list_skills(store, settings))
        return {"skills": skills, "overview": await guarded(learning.overview(store, settings, skills)),
                "levels": [{"level": n, "name": name, "meaning": meaning} for n, (name, meaning) in learning.LEVELS.items()],
                "today": timeutil.now(settings).date().isoformat()}

    @app.post("/api/learning/skills", dependencies=auth)
    async def skill_add(body: SkillIn) -> dict[str, Any]:
        if await store.fetchone("SELECT id FROM lr_skills WHERE name_key = ?", (learning._key(body.name),)):          # noqa: SLF001
            raise HTTPException(status_code=400, detail="You already have that skill. Edit it instead.")
        return await guarded(learning.save_skill(store, settings, body.name, body.level, body.target, body.category, body.notes))

    @app.patch("/api/learning/skills/{skill_id}", dependencies=auth)
    async def skill_edit(skill_id: int, body: SkillPatch) -> dict[str, Any]:
        return await guarded(learning.update_skill(store, settings, skill_id, **body.model_dump(exclude_unset=True)))

    @app.delete("/api/learning/skills/{skill_id}", dependencies=auth)
    async def skill_remove(skill_id: int) -> dict[str, Any]:
        return {"ok": True, "name": await guarded(learning.delete_skill(store, skill_id))}

    @app.post("/api/learning/skills/{skill_id}/practice", dependencies=auth)
    async def practice(skill_id: int, body: PracticeIn) -> dict[str, Any]:
        return await guarded(learning.log_practice(store, settings, skill_id, body.minutes, body.note, body.date))

    @app.post("/api/learning/skills/{skill_id}/plan")
    async def plan(skill_id: int, client_key: str = Depends(require_auth)) -> dict[str, Any]:
        if not limiter.allow(f"learning-plan:{client_key}"):
            raise HTTPException(status_code=429, detail="Too many plans at once. Wait a minute.")
        llm = getattr(getattr(runtime, "llm_dispatcher", None), "chat_client", None)
        if settings.llm_provider.lower() == "mock":
            llm = None
        return await guarded(learning.generate_plan(store, settings, llm, skill_id))

    @app.post("/api/learning/skills/{skill_id}/steps", dependencies=auth)
    async def step_add(skill_id: int, body: StepIn) -> dict[str, Any]:
        return await guarded(learning.add_step(store, settings, skill_id, body.title, body.detail))

    @app.patch("/api/learning/steps/{step_id}", dependencies=auth)
    async def step_done(step_id: int, body: StepPatch) -> dict[str, Any]:
        return await guarded(learning.set_step_done(store, settings, step_id, body.done))

    @app.delete("/api/learning/steps/{step_id}", dependencies=auth)
    async def step_remove(step_id: int) -> dict[str, Any]:
        return await guarded(learning.delete_step(store, settings, step_id))
