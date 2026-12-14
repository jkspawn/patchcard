"""실행 계획: 사용자 목표 → 대상 게임·기간·초점. 목표가 없거나(정기 실행) LLM이 실패하면 기본 계획."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ..llm.router import LLMRouter
from ..llm.types import BudgetExceeded, LLMUnavailable, UserMessage
from ..models import Game
from .prompts import PLAN_SYSTEM

DEFAULT_DAYS = 7


class MakePlanInput(BaseModel):
    appids: list[int] = Field(description="대상 게임 appid 목록")
    days: int = Field(ge=1, le=30, description="볼 기간(일)")
    focus: str = Field(default="", max_length=200, description="특히 볼 점")


MAKE_PLAN_DECL = {
    "name": "make_plan",
    "description": "작업 계획을 제출한다.",
    "parameters": MakePlanInput.model_json_schema(),
}


def default_plan(games: list[Game], note: str) -> dict[str, Any]:
    return {"appids": [g.appid for g in games], "days": DEFAULT_DAYS, "focus": "", "note": note}


def make_plan(llm: LLMRouter | None, goal: str, games: list[Game]) -> dict[str, Any]:
    if not goal.strip():
        return default_plan(games, "목표 없음 → 기본 계획 (전체 게임, 7일)")
    if llm is None:
        return default_plan(games, "LLM 미설정 → 기본 계획")
    watchlist = "\n".join(f"- {g.appid}: {g.name}" for g in games)
    try:
        turn = llm.complete(PLAN_SYSTEM, [UserMessage(f"## 목표\n{goal}\n\n## 워치리스트\n{watchlist}")],
                            [MAKE_PLAN_DECL], purpose="plan", force_tool="make_plan")
    except BudgetExceeded:
        raise
    except LLMUnavailable as e:
        return default_plan(games, f"계획 LLM 실패 → 기본 계획 ({e})")
    call = next((c for c in turn.tool_calls if c.name == "make_plan"), None)
    if call is None:
        return default_plan(games, "모델이 계획을 제출하지 않음 → 기본 계획")
    try:
        plan = MakePlanInput.model_validate(call.args)
    except ValidationError:
        return default_plan(games, "계획 형식 오류 → 기본 계획")
    known = {g.appid for g in games}
    appids = [a for a in dict.fromkeys(plan.appids) if a in known]
    dropped = [a for a in plan.appids if a not in known]
    note = "LLM 계획"
    if dropped:
        note += f" (워치리스트에 없는 appid 제외: {dropped})"
    if not appids:
        appids = sorted(known)
        note += " (대상이 비어 전체 게임으로 대체)"
    return {"appids": appids, "days": plan.days, "focus": plan.focus, "note": note}
