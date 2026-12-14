"""공지 1건 분석 루프: 계획(LLM) → 도구 호출 → 결과 관찰 → 다음 행동 결정을 반복한다."""
from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session, sessionmaker

from ..llm.router import LLMRouter
from ..llm.types import ToolResult, ToolResultsMessage, UserMessage, Message
from ..models import Game, GameProfile, ItemStatus, NewsItem, utcnow
from ..tools.analysis import ItemToolkit
from ..tools.base import ToolError, ToolRunner
from .prompts import ITEM_SYSTEM, item_prompt

MAX_STEPS = 6
MAX_NUDGES = 2


@dataclass
class ItemOutcome:
    gid: str
    status: str  # verified | judged | flagged
    steps: int


def analyze_item(session_factory: sessionmaker[Session], llm: LLMRouter, http: httpx.Client,
                 gid: str, *, run_id: int | None, focus: str = "",
                 max_steps: int = MAX_STEPS, system: str = ITEM_SYSTEM,
                 check_quotes: bool = True) -> ItemOutcome:
    toolkit = ItemToolkit(session_factory, gid, http, check_quotes=check_quotes)
    runner = ToolRunner(toolkit.tools(), session_factory, run_id=run_id, item_gid=gid)
    declarations = runner.declarations()

    with session_factory() as s:
        item = s.get(NewsItem, gid)
        item.submit_attempts = 0  # 이어하기로 다시 분석할 때 기회를 새로 준다
        s.commit()
        prompt = item_prompt(item, s.get(Game, item.appid), s.get(GameProfile, 1),
                             toolkit.chunks[0], len(toolkit.chunks))
    if focus:
        prompt += f"\n\n이번 작업에서 특히 볼 점: {focus}"

    messages: list[Message] = [UserMessage(prompt)]
    nudges = 0
    for step in range(1, max_steps + 1):
        turn = llm.complete(system, messages, declarations, purpose="analyze", item_gid=gid)
        messages.append(turn)
        if not turn.tool_calls:
            nudges += 1
            if nudges > MAX_NUDGES:
                return _flag(session_factory, gid, run_id, "모델이 결과를 제출하지 않음", step)
            messages.append(UserMessage("분석이 끝났으면 submit_analysis 도구로 결과를 제출하세요."))
            continue

        results = []
        for call in turn.tool_calls:
            try:
                payload = runner.call(call.name, call.args).model_dump(mode="json")
            except ToolError as e:
                payload = {"error": e.kind, "message": e.message}
            results.append(ToolResult(call.id, call.name, payload))
        messages.append(ToolResultsMessage(results))

        if toolkit.finished:
            _mark_run(session_factory, gid, run_id)
            return ItemOutcome(gid, toolkit.outcome or "judged", step)

    return _flag(session_factory, gid, run_id, f"단계 상한({max_steps})에 닿을 때까지 제출하지 못함", max_steps)


def _mark_run(session_factory: sessionmaker[Session], gid: str, run_id: int | None) -> None:
    with session_factory() as s:
        s.get(NewsItem, gid).analyzed_run_id = run_id
        s.commit()


def _flag(session_factory: sessionmaker[Session], gid: str, run_id: int | None, reason: str,
          steps: int) -> ItemOutcome:
    with session_factory() as s:
        item = s.get(NewsItem, gid)
        item.status = ItemStatus.FLAGGED
        item.flag_reason = reason
        item.analyzed_run_id = run_id
        item.analyzed_at = utcnow()
        s.commit()
    return ItemOutcome(gid, "flagged", steps)
