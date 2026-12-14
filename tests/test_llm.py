import json

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from patchcard.db import Base, make_engine
from patchcard.llm.gemini import GeminiProvider
from patchcard.llm.openai_compat import OpenAICompatProvider
from patchcard.llm.router import LLMRouter
from patchcard.llm.schema import to_function_schema
from patchcard.llm.types import (BudgetExceeded, LLMError, LLMUnavailable, ToolResult,
                                 ToolResultsMessage, UserMessage)
from patchcard.models import LLMCall
from patchcard.tools.analysis import SubmitAnalysisInput
from tests.fakellm import ScriptedProvider, text

TOOL = {"name": "submit_analysis", "description": "d", "parameters": SubmitAnalysisInput.model_json_schema()}


def test_schema_is_inlined_and_cleaned():
    sch = to_function_schema(SubmitAnalysisInput.model_json_schema())
    dumped = json.dumps(sch)
    assert "$ref" not in dumped and "$defs" not in dumped

    def no_meta(node):  # 스키마 메타 키(title/default)가 없어야 한다. properties 안의 필드 이름은 예외
        if isinstance(node, dict):
            assert "default" not in node
            for k, v in node.items():
                if k == "properties":
                    for sub in v.values():
                        no_meta(sub)
                else:
                    assert k != "title"
                    no_meta(v)
        elif isinstance(node, list):
            for n in node:
                no_meta(n)

    no_meta(sch)
    assert "title" in sch["properties"]["card"]["properties"]  # 카드의 title 필드는 남아야 한다
    assert sch["type"] == "OBJECT"
    assert sch["properties"]["verdict"]["enum"] == ["patch", "event", "sale_marketing", "other"]
    card = sch["properties"]["card"]
    assert card["nullable"] is True and card["type"] == "OBJECT"
    assert card["properties"]["summary"]["items"]["properties"]["quote"]["type"] == "STRING"
    lower = to_function_schema(SubmitAnalysisInput.model_json_schema(), upper_types=False)
    assert lower["type"] == "object"


class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        return self.responses.pop(0)


def gemini_with(responses):
    rec = Recorder(responses)
    return GeminiProvider(httpx.Client(transport=httpx.MockTransport(rec)), "KEY", "gemini-x"), rec


def test_gemini_request_and_function_call_roundtrip():
    parts = [{"functionCall": {"name": "submit_analysis", "args": {"verdict": "event"}, "id": "fc1"},
              "thoughtSignature": "SIG"}]
    g, rec = gemini_with([
        httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": parts},
                                                  "finishReason": "STOP"}],
                                  "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 5}}),
        httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]}),
    ])
    turn = g.complete("SYS", [UserMessage("hi")], [TOOL], force_tool="submit_analysis")
    req = rec.requests[0]
    body = json.loads(req.content)
    assert req.headers["x-goog-api-key"] == "KEY"
    assert req.url.path.endswith("/gemini-x:generateContent")
    assert body["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert body["tools"][0]["functionDeclarations"][0]["name"] == "submit_analysis"
    assert body["toolConfig"]["functionCallingConfig"] == {"mode": "ANY",
                                                           "allowedFunctionNames": ["submit_analysis"]}
    assert turn.tool_calls[0].id == "fc1" and turn.tool_calls[0].args == {"verdict": "event"}
    assert (turn.input_tokens, turn.output_tokens) == (11, 5)

    msgs = [UserMessage("hi"), turn,
            ToolResultsMessage([ToolResult("fc1", "submit_analysis", {"accepted": True})])]
    second = g.complete("SYS", msgs, [TOOL])
    contents = json.loads(rec.requests[1].content)["contents"]
    assert contents[1] == {"role": "model", "parts": parts}  # thoughtSignature 그대로
    assert contents[2] == {"role": "user", "parts": [{"functionResponse": {
        "name": "submit_analysis", "response": {"accepted": True}, "id": "fc1"}}]}
    assert "toolConfig" not in json.loads(rec.requests[1].content)
    assert second.text == "ok"


@pytest.mark.parametrize("status,kind,retryable", [(429, "rate_limited", True), (503, "server", True),
                                                   (401, "auth", False), (400, "bad_request", False)])
def test_gemini_error_mapping(status, kind, retryable):
    g, _ = gemini_with([httpx.Response(status, text="nope")])
    with pytest.raises(LLMError) as ei:
        g.complete("S", [UserMessage("x")], [])
    assert (ei.value.kind, ei.value.retryable) == (kind, retryable)


def test_gemini_blocked_prompt():
    g, _ = gemini_with([httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})])
    with pytest.raises(LLMError) as ei:
        g.complete("S", [UserMessage("x")], [])
    assert ei.value.kind == "blocked"


def test_openai_compat_roundtrip():
    rec = Recorder([httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "t1", "type": "function", "function": {"name": "submit_analysis",
                                                      "arguments": "{\"verdict\": \"other\"}"}}]}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2}})])
    p = OpenAICompatProvider(httpx.Client(transport=httpx.MockTransport(rec)), "K", "m")
    turn = p.complete("SYS", [UserMessage("hi")], [TOOL], force_tool="submit_analysis")
    body = json.loads(rec.requests[0].content)
    assert body["messages"][0] == {"role": "system", "content": "SYS"}
    assert body["tool_choice"] == {"type": "function", "function": {"name": "submit_analysis"}}
    assert body["tools"][0]["function"]["parameters"]["type"] == "object"
    assert rec.requests[0].headers["Authorization"] == "Bearer K"
    assert turn.tool_calls[0].args == {"verdict": "other"} and turn.provider == "groq"


@pytest.fixture
def sf():
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(engine)


def test_router_retries_then_succeeds_and_logs(sf):
    sleeps = []
    p = ScriptedProvider([LLMError("rate_limited", "q", retryable=True), text("hi")])
    router = LLMRouter([p], sf, sleep=sleeps.append, base_delay=2.0)
    router.reset(None)
    assert router.complete("S", [UserMessage("x")], [], purpose="analyze").text == "hi"
    assert sleeps == [2.0]
    with sf() as s:
        logs = list(s.scalars(select(LLMCall).order_by(LLMCall.id)))
    assert [(l.ok, l.error_kind) for l in logs] == [(False, "rate_limited"), (True, None)]


def test_router_falls_back_to_second_provider(sf):
    a = ScriptedProvider([LLMError("auth", "bad key")], name="gemini")
    b = ScriptedProvider([text("from b")], name="groq")
    router = LLMRouter([a, b], sf, sleep=lambda s: None)
    assert router.complete("S", [UserMessage("x")], [], purpose="analyze").text == "from b"


def test_router_unavailable_when_all_fail(sf):
    a = ScriptedProvider([LLMError("server", "x", retryable=True)] * 3)
    router = LLMRouter([a], sf, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable):
        router.complete("S", [UserMessage("x")], [], purpose="analyze")


def test_router_budget(sf):
    p = ScriptedProvider([text("1"), text("2")])
    router = LLMRouter([p], sf, max_calls=1, sleep=lambda s: None)
    router.complete("S", [UserMessage("x")], [], purpose="analyze")
    with pytest.raises(BudgetExceeded):
        router.complete("S", [UserMessage("x")], [], purpose="analyze")
    router.reset(None)
    assert router.complete("S", [UserMessage("x")], [], purpose="analyze").text == "2"


def quota_429(quota_id, delay):
    return httpx.Response(429, json={"error": {"code": 429, "message": "quota", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": quota_id, "quotaValue": "500"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}})


def test_gemini_daily_quota_is_not_retryable():
    g, _ = gemini_with([quota_429("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "2586s")])
    with pytest.raises(LLMError) as ei:
        g.complete("S", [UserMessage("x")], [])
    e = ei.value
    assert (e.kind, e.retryable, e.retry_after) == ("quota_daily", False, 2586.0)
    assert "43분" in e.message


def test_gemini_per_minute_quota_uses_retry_delay(sf):
    g, _ = gemini_with([quota_429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "17.5s"),
                        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})])
    sleeps = []
    router = LLMRouter([g], sf, sleep=sleeps.append, base_delay=2.0)
    assert router.complete("S", [UserMessage("x")], [], purpose="analyze").text == "ok"
    assert sleeps == [17.5]


def test_daily_quota_stops_without_retry(sf):
    g, rec = gemini_with([quota_429("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "60s")])
    router = LLMRouter([g], sf, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable) as ei:
        router.complete("S", [UserMessage("x")], [], purpose="analyze")
    assert len(rec.requests) == 1 and "하루 한도" in str(ei.value)
