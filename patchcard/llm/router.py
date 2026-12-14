"""LLM 호출 관문: 재시도 → 예비 제공자 전환 → 호출 상한 → 호출 로그."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

from sqlalchemy.orm import Session, sessionmaker

from ..models import LLMCall
from .types import AssistantTurn, BudgetExceeded, LLMError, LLMUnavailable, Message


class Provider(Protocol):
    name: str
    model: str

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]], *,
                 force_tool: str | None = None) -> AssistantTurn: ...


class LLMRouter:
    def __init__(self, providers: list[Provider], session_factory: sessionmaker[Session], *,
                 max_calls: int = 60, attempts: int = 3, base_delay: float = 2.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if not providers:
            raise ValueError("LLM 제공자가 하나 이상 필요합니다")
        self.providers = providers
        self.session_factory = session_factory
        self.max_calls = max_calls
        self.attempts = attempts
        self.base_delay = base_delay
        self.sleep = sleep
        self.calls = 0
        self.run_id: int | None = None

    def reset(self, run_id: int | None) -> None:
        """실행(또는 이어하기) 1회마다 호출 상한을 새로 센다."""
        self.calls = 0
        self.run_id = run_id

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]], *,
                 purpose: str, item_gid: str | None = None,
                 force_tool: str | None = None) -> AssistantTurn:
        errors: list[str] = []
        for provider in self.providers:
            for attempt in range(1, self.attempts + 1):
                if self.calls >= self.max_calls:
                    raise BudgetExceeded(f"LLM 호출 상한 {self.max_calls}회에 닿음")
                self.calls += 1
                started = time.perf_counter()
                try:
                    turn = provider.complete(system, messages, tools, force_tool=force_tool)
                except LLMError as e:
                    self._log(provider, purpose, item_gid, started, error=e)
                    errors.append(f"{provider.name}: {e.message}")
                    if e.retryable and attempt < self.attempts:
                        backoff = self.base_delay * 2 ** (attempt - 1)
                        self.sleep(min(max(backoff, e.retry_after or 0), 60.0))
                        continue
                    break  # 다음 제공자로
                self._log(provider, purpose, item_gid, started, turn=turn)
                return turn
        raise LLMUnavailable("모든 LLM 제공자 실패: " + " / ".join(dict.fromkeys(errors)))

    def _log(self, provider: Provider, purpose: str, item_gid: str | None, started: float, *,
             turn: AssistantTurn | None = None, error: LLMError | None = None) -> None:
        summary = None
        if turn is not None:
            names = [c.name for c in turn.tool_calls]
            summary = (f"도구 호출: {', '.join(names)}" if names else f"텍스트: {turn.text[:200]}")
        with self.session_factory() as s:
            s.add(LLMCall(
                run_id=self.run_id, item_gid=item_gid, provider=provider.name, model=provider.model,
                purpose=purpose, ok=error is None, error_kind=error.kind if error else None,
                error=error.message[:500] if error else None, response_summary=summary,
                input_tokens=turn.input_tokens if turn else 0,
                output_tokens=turn.output_tokens if turn else 0,
                latency_ms=int((time.perf_counter() - started) * 1000),
            ))
            s.commit()
