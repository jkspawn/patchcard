"""테스트용 가짜 LLM 제공자."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from patchcard.agent.prompts import PLAN_SYSTEM
from patchcard.llm.types import (AssistantTurn, LLMError, Message, ToolCallRequest,
                                 ToolResultsMessage, UserMessage)


def call(name: str, args: dict[str, Any], i: int = 0) -> AssistantTurn:
    return AssistantTurn(tool_calls=[ToolCallRequest(id=f"c{i}", name=name, args=args)],
                         provider="fake", model="fake-1")


def text(t: str) -> AssistantTurn:
    return AssistantTurn(text=t, provider="fake", model="fake-1")


class ScriptedProvider:
    """정해진 응답(또는 LLMError)을 차례로 돌려준다."""

    def __init__(self, script: list[AssistantTurn | LLMError], name: str = "fake") -> None:
        self.script = list(script)
        self.name = name
        self.model = "fake-1"
        self.seen: list[list[Message]] = []

    def complete(self, system, messages, tools, *, force_tool=None) -> AssistantTurn:
        self.seen.append(list(messages))
        nxt = self.script.pop(0)
        if isinstance(nxt, LLMError):
            raise nxt
        return nxt


class SmartProvider:
    """프롬프트를 보고 그럴듯하게 답하는 가짜. 제목에 'Patch'가 있으면 patch 카드를 낸다."""

    name = "fake"
    model = "fake-smart"

    def __init__(self, *, plan_args: dict | None = None,
                 fail_after: int | None = None) -> None:
        self.calls = 0
        self.plan_args = plan_args
        self.fail_after = fail_after

    def complete(self, system, messages, tools, *, force_tool=None) -> AssistantTurn:
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise LLMError("rate_limited", "quota", retryable=True)
        if system == PLAN_SYSTEM:
            return call("make_plan", self.plan_args or {"appids": [570], "days": 7, "focus": ""})
        last = messages[-1]
        if isinstance(last, ToolResultsMessage):
            return text("끝")
        first = messages[0]
        assert isinstance(first, UserMessage)
        title = re.search(r"- 제목: (.*)", first.text).group(1)
        body = first.text.split("<announcement>")[1].split("</announcement>")[0].strip()
        if "Patch" in title:
            quote = next(ln for ln in body.splitlines() if len(ln.strip()) >= 8).strip()
            return call("submit_analysis", {
                "verdict": "patch", "reason": "밸런스 변경", "categories": ["balance"], "importance": 4,
                "card": {"title": "영웅 밸런스 조정", "summary": [{"text": "피해량 감소", "quote": quote}],
                         "implication": "우리도 시즌 중반 밸런스 패치 주기를 점검할 만함"}})
        return call("submit_analysis", {"verdict": "event", "reason": "이벤트 공지", "importance": 1})
