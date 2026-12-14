"""OpenAI 호환 Chat Completions 어댑터. 예비 제공자 Groq(무료 티어)에 쓴다."""
from __future__ import annotations

import json
from typing import Any

import httpx

from .schema import to_function_schema
from .types import (AssistantTurn, LLMError, Message, ToolCallRequest, ToolResultsMessage,
                    UserMessage)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class OpenAICompatProvider:
    def __init__(self, http: httpx.Client, api_key: str, model: str, *, name: str = "groq",
                 url: str = GROQ_URL, timeout: float = 60.0) -> None:
        self.http = http
        self.api_key = api_key
        self.model = model
        self.name = name
        self.url = url
        self.timeout = timeout

    def _messages(self, system: str, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if isinstance(m, UserMessage):
                out.append({"role": "user", "content": m.text})
            elif isinstance(m, AssistantTurn):
                msg: dict[str, Any] = {"role": "assistant", "content": m.text or None}
                if m.tool_calls:
                    msg["tool_calls"] = [{"id": c.id, "type": "function",
                                          "function": {"name": c.name,
                                                       "arguments": json.dumps(c.args, ensure_ascii=False)}}
                                         for c in m.tool_calls]
                out.append(msg)
            elif isinstance(m, ToolResultsMessage):
                for r in m.results:
                    out.append({"role": "tool", "tool_call_id": r.call_id,
                                "content": json.dumps(r.payload, ensure_ascii=False)})
        return out

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]], *,
                 force_tool: str | None = None) -> AssistantTurn:
        body: dict[str, Any] = {"model": self.model, "temperature": 0.2,
                                "messages": self._messages(system, messages)}
        if tools:
            body["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"],
                "parameters": to_function_schema(t["parameters"], upper_types=False)}} for t in tools]
            body["tool_choice"] = ({"type": "function", "function": {"name": force_tool}}
                                   if force_tool else "auto")
        try:
            r = self.http.post(self.url, json=body, timeout=self.timeout,
                               headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.TimeoutException as e:
            raise LLMError("timeout", f"{self.name} 응답 시간 초과", retryable=True) from e
        except httpx.TransportError as e:
            raise LLMError("network", f"{self.name} 연결 실패: {e}", retryable=True) from e
        if r.status_code == 429:
            raise LLMError("rate_limited", f"{self.name} 요청 한도 초과", retryable=True)
        if r.status_code >= 500:
            raise LLMError("server", f"{self.name} 서버 오류 {r.status_code}", retryable=True)
        if r.status_code in (401, 403):
            raise LLMError("auth", f"{self.name} 인증 실패 (API 키 확인)")
        if r.status_code >= 400:
            raise LLMError("bad_request", f"{self.name} 요청 거부 {r.status_code}: {r.text[:300]}")
        try:
            data = r.json()
            msg = data["choices"][0]["message"]
        except (ValueError, KeyError, IndexError) as e:
            raise LLMError("bad_response", f"{self.name} 응답 형식 오류", retryable=True) from e
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_unparsable": c["function"].get("arguments")}
            calls.append(ToolCallRequest(id=c["id"], name=c["function"]["name"], args=args))
        usage = data.get("usage") or {}
        return AssistantTurn(text=(msg.get("content") or "").strip(), tool_calls=calls,
                             provider=self.name, model=self.model,
                             input_tokens=int(usage.get("prompt_tokens", 0)),
                             output_tokens=int(usage.get("completion_tokens", 0)))
