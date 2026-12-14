"""제공자 중립 메시지 형식. Gemini·Groq 어댑터가 각자 형식으로 바꿔 보낸다."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class LLMError(Exception):
    """kind: auth | rate_limited | quota_daily | server | timeout | network | bad_request | blocked | bad_response"""

    def __init__(self, kind: str, message: str, *, retryable: bool = False,
                 retry_after: float | None = None) -> None:
        super().__init__(f"[{kind}] {message}")
        self.kind = kind
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after  # 제공자가 알려 준 대기 시간(초)


class LLMUnavailable(Exception):
    """모든 제공자가 실패했다. 실행은 partial로 저장하고 나중에 이어서 한다."""


class BudgetExceeded(Exception):
    """실행 1회당 호출 상한에 닿았다."""


@dataclass
class ToolCallRequest:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class UserMessage:
    text: str


@dataclass
class AssistantTurn:
    text: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    raw: Any = None  # 제공자 원본 (Gemini thoughtSignature 보존용)
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class ToolResult:
    call_id: str
    name: str
    payload: dict[str, Any]


@dataclass
class ToolResultsMessage:
    results: list[ToolResult]


Message = UserMessage | AssistantTurn | ToolResultsMessage
