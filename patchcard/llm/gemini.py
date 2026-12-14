"""Gemini generateContent REST 어댑터 (무료 티어)."""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .schema import to_function_schema
from .types import (AssistantTurn, LLMError, Message, ToolCallRequest, ToolResultsMessage,
                    UserMessage)

BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider:
    name = "gemini"

    def __init__(self, http: httpx.Client, api_key: str, model: str, *, timeout: float = 60.0) -> None:
        self.http = http
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def _contents(self, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if isinstance(m, UserMessage):
                out.append({"role": "user", "parts": [{"text": m.text}]})
            elif isinstance(m, AssistantTurn):
                if m.provider == self.name and m.raw is not None:
                    out.append(m.raw)  # thoughtSignature 등을 그대로 돌려준다
                else:
                    parts: list[dict[str, Any]] = []
                    if m.text:
                        parts.append({"text": m.text})
                    parts += [{"functionCall": {"name": c.name, "args": c.args}} for c in m.tool_calls]
                    out.append({"role": "model", "parts": parts or [{"text": ""}]})
            elif isinstance(m, ToolResultsMessage):
                parts = []
                for r in m.results:
                    fr: dict[str, Any] = {"name": r.name, "response": r.payload}
                    if not r.call_id.startswith("local-"):
                        fr["id"] = r.call_id
                    parts.append({"functionResponse": fr})
                out.append({"role": "user", "parts": parts})
        return out

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]], *,
                 force_tool: str | None = None) -> AssistantTurn:
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
            "generationConfig": {"temperature": 0.2},
        }
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"],
                 "parameters": to_function_schema(t["parameters"])} for t in tools]}]
        if force_tool:
            body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY",
                                                            "allowedFunctionNames": [force_tool]}}
        url = f"{BASE}/{self.model}:generateContent"
        try:
            r = self.http.post(url, json=body, headers={"x-goog-api-key": self.api_key},
                               timeout=self.timeout)
        except httpx.TimeoutException as e:
            raise LLMError("timeout", "Gemini 응답 시간 초과", retryable=True) from e
        except httpx.TransportError as e:
            raise LLMError("network", f"Gemini 연결 실패: {e}", retryable=True) from e
        _raise_for_status(r)
        try:
            data = r.json()
        except ValueError as e:
            raise LLMError("bad_response", "Gemini 응답이 JSON이 아님", retryable=True) from e
        return _parse(data, self.model)


def _parse_quota(r: httpx.Response) -> tuple[bool, float | None]:
    """429 응답에서 (하루 한도인지, 대기 초)를 읽는다."""
    try:
        details = r.json()["error"].get("details", [])
    except (ValueError, KeyError, TypeError, AttributeError):
        return False, None
    daily, delay = False, None
    for d in details:
        t = d.get("@type", "")
        if t.endswith("QuotaFailure"):
            daily = any("PerDay" in v.get("quotaId", "") for v in d.get("violations", []))
        elif t.endswith("RetryInfo"):
            m = re.fullmatch(r"([\d.]+)s", str(d.get("retryDelay", "")))
            delay = float(m.group(1)) if m else None
    return daily, delay


def _raise_for_status(r: httpx.Response) -> None:
    if r.status_code < 400:
        return
    detail = r.text[:300]
    if r.status_code == 429:
        daily, delay = _parse_quota(r)
        if daily:
            wait = f" 약 {int(delay // 60)}분 뒤 초기화" if delay else ""
            raise LLMError("quota_daily", f"Gemini 무료 티어 하루 한도 소진.{wait}", retry_after=delay)
        raise LLMError("rate_limited", "Gemini 분당 요청 한도 초과", retryable=True, retry_after=delay)
    if r.status_code >= 500:
        raise LLMError("server", f"Gemini 서버 오류 {r.status_code}", retryable=True)
    if r.status_code in (401, 403):
        raise LLMError("auth", f"Gemini 인증 실패 {r.status_code} (API 키 확인)")
    raise LLMError("bad_request", f"Gemini가 요청을 거부함 {r.status_code}: {detail}")


def _parse(data: dict[str, Any], model: str) -> AssistantTurn:
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "후보 없음")
        raise LLMError("blocked", f"Gemini가 응답하지 않음: {reason}")
    cand = cands[0]
    content = cand.get("content") or {}
    parts = content.get("parts") or []
    finish = cand.get("finishReason", "")
    if not parts and finish not in ("STOP", ""):
        raise LLMError("bad_response", f"빈 응답 (finishReason={finish})",
                       retryable=finish == "MALFORMED_FUNCTION_CALL")
    texts, calls = [], []
    for i, p in enumerate(parts):
        if p.get("thought"):
            continue
        if "text" in p:
            texts.append(p["text"])
        if "functionCall" in p:
            fc = p["functionCall"]
            args = fc.get("args") or {}
            if isinstance(args, str):
                args = json.loads(args or "{}")
            calls.append(ToolCallRequest(id=fc.get("id") or f"local-{i}", name=fc["name"], args=args))
    usage = data.get("usageMetadata") or {}
    return AssistantTurn(
        text="".join(texts).strip(), tool_calls=calls, provider="gemini", model=model,
        raw={"role": "model", "parts": parts},
        input_tokens=int(usage.get("promptTokenCount", 0)),
        output_tokens=int(usage.get("candidatesTokenCount", 0)),
    )
