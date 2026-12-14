"""도구 공통 기반: 스키마, 실패 분류, 재시도, 호출 로그.

에이전트(LLM)는 Tool.declaration()으로 도구 목록을 받고, 실제 호출은 항상
ToolRunner.call()을 거친다. 그래서 입력 검증·재시도·로그가 한곳에서 처리된다.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from ..models import ToolCall


class ToolError(Exception):
    """도구 실패. kind는 처리 규칙을 고르는 데 쓴다.

    kind: invalid_input | unknown_tool | timeout | network | rate_limited |
          http_error | not_found | bad_response
    """

    def __init__(self, kind: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(f"[{kind}] {message}")
        self.kind = kind
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    func: Callable[[Any], BaseModel]
    # read: 읽기 전용 / write_internal: 자기 DB·파일만 / external_send: 외부 발송(에이전트에 노출 금지)
    risk: str = "read"

    def declaration(self) -> dict[str, Any]:
        """LLM function calling에 넘길 선언."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.input_model.model_json_schema(),
        }


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 4.0

    def delay(self, attempt: int) -> float:
        return min(self.base_delay * 2 ** (attempt - 1), self.max_delay)


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def summarize_output(out: BaseModel, limit: int = 400) -> str:
    text = json.dumps(out.model_dump(mode="json"), ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ToolRunner:
    def __init__(
        self,
        tools: Iterable[Tool],
        session_factory: sessionmaker[Session],
        *,
        run_id: int | None = None,
        item_gid: str | None = None,
        retry: RetryPolicy = RetryPolicy(),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.tools = {t.name: t for t in tools}
        self.session_factory = session_factory
        self.run_id = run_id
        self.item_gid = item_gid
        self.retry = retry
        self.sleep = sleep

    def declarations(self, *, include_external: bool = False) -> list[dict[str, Any]]:
        return [
            t.declaration()
            for t in self.tools.values()
            if include_external or t.risk != "external_send"
        ]

    def call(self, name: str, args: dict[str, Any]) -> BaseModel:
        started = time.perf_counter()
        attempts = 0
        logged_input: Any = _jsonable(args)
        try:
            tool = self.tools.get(name)
            if tool is None:
                raise ToolError("unknown_tool", f"등록되지 않은 도구: {name}")
            try:
                parsed = tool.input_model.model_validate(args)
            except ValidationError as e:
                raise ToolError("invalid_input", _validation_summary(e)) from e
            logged_input = parsed.model_dump(mode="json")

            while True:
                attempts += 1
                try:
                    out = tool.func(parsed)
                    break
                except ToolError as e:
                    if not e.retryable or attempts >= self.retry.attempts:
                        raise
                    self.sleep(self.retry.delay(attempts))
        except ToolError as e:
            self._log(name, logged_input, ok=False, attempts=max(attempts, 1),
                      started=started, error_kind=e.kind, error=e.message)
            raise

        self._log(name, logged_input, ok=True, attempts=attempts, started=started,
                  output_summary=summarize_output(out))
        return out

    def _log(self, tool: str, input_: Any, *, ok: bool, attempts: int, started: float,
             output_summary: str | None = None, error_kind: str | None = None,
             error: str | None = None) -> None:
        # 호출 로그는 별도 세션으로 바로 커밋한다. 본 작업이 실패해도 로그는 남아야 한다.
        with self.session_factory() as s:
            s.add(ToolCall(
                run_id=self.run_id, item_gid=self.item_gid, tool=tool, input=input_, ok=ok,
                output_summary=output_summary, error_kind=error_kind, error=error,
                attempts=attempts, duration_ms=int((time.perf_counter() - started) * 1000),
            ))
            s.commit()


def _validation_summary(e: ValidationError) -> str:
    parts = [f"{'.'.join(map(str, err['loc'])) or '입력'}: {err['msg']}" for err in e.errors()]
    return "; ".join(parts)
