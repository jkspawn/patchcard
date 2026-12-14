from datetime import datetime

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from patchcard.agent.item_agent import analyze_item
from patchcard.agent.planner import make_plan
from patchcard.db import Base, make_engine
from patchcard.llm.router import LLMRouter
from patchcard.llm.types import LLMError, ToolResultsMessage
from patchcard.models import Game, ItemStatus, NewsItem
from patchcard.seed import seed
from patchcard.tools.analysis import ItemToolkit, quote_found
from patchcard.tools.base import ToolError
from tests.fakellm import ScriptedProvider, call, text

BODY = "## Heroes\n- Bex & Bogg: base damage reduced from 60 to 55\n- Fixed a crash when reconnecting"
CARD = {"title": "벡스 너프", "summary": [{"text": "기본 피해 60→55", "quote": "base damage reduced from 60 to 55"}],
        "implication": "신규 영웅 출시 직후 빠른 너프 사례"}
PATCH = {"verdict": "patch", "reason": "밸런스", "categories": ["balance"], "importance": 4, "card": CARD}
BAD = {**PATCH, "card": {**CARD, "summary": [{"text": "x", "quote": "damage was reduced to 50 percent"}]}}


@pytest.fixture
def sf():
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(engine, expire_on_commit=False)
    with SessionLocal() as s:
        seed(s)
        s.add(NewsItem(gid="g1", appid=570, title="Dota 2 Patch", url="https://x", published_at=datetime(2026, 12, 10),
                       tags=[], raw_contents=BODY, clean_text=BODY, status=ItemStatus.CLEANED))
        s.commit()
    return SessionLocal


def item(sf, gid="g1"):
    with sf() as s:
        return s.get(NewsItem, gid)


def router(sf, script):
    r = LLMRouter([ScriptedProvider(script)], sf, sleep=lambda s: None)
    r.reset(None)
    return r


def no_http():
    def boom(request):
        raise AssertionError("unexpected http")
    return httpx.Client(transport=httpx.MockTransport(boom))


def test_quote_normalization():
    assert quote_found("Base damage  reduced from 60 to 55.", BODY)
    assert quote_found("“Bex & Bogg: base damage”", BODY)
    assert not quote_found("short", BODY)  # 8자 미만
    assert not quote_found("damage increased", BODY)


def test_verify_then_submit_verified(sf):
    r = router(sf, [call("verify_quotes", {"quotes": ["base damage reduced from 60 to 55"]}),
                    call("submit_analysis", PATCH)])
    out = analyze_item(sf, r, no_http(), "g1", run_id=None)
    assert (out.status, out.steps) == ("verified", 2)
    it = item(sf)
    assert it.status == "verified" and it.card["title"] == "벡스 너프" and it.categories == ["balance"]


def test_unverified_quote_gets_two_rewrites_then_flagged(sf):
    p = ScriptedProvider([call("submit_analysis", BAD), call("submit_analysis", BAD), call("submit_analysis", BAD)])
    r = LLMRouter([p], sf, sleep=lambda s: None)
    out = analyze_item(sf, r, no_http(), "g1", run_id=None)
    assert out.status == "flagged"
    it = item(sf)
    assert it.status == "flagged" and "근거 검증 실패" in it.flag_reason and it.card is not None
    # 첫 거절 메시지가 모델에게 돌아갔는지
    feedback = p.seen[1][-1]
    assert isinstance(feedback, ToolResultsMessage)
    assert feedback.results[0].payload["accepted"] is False
    assert feedback.results[0].payload["unverified_quotes"] == ["damage was reduced to 50 percent"]


def test_rewrite_succeeds_on_second_try(sf):
    r = router(sf, [call("submit_analysis", BAD), call("submit_analysis", PATCH)])
    assert analyze_item(sf, r, no_http(), "g1", run_id=None).status == "verified"


def test_patch_without_card_is_sent_back(sf):
    r = router(sf, [call("submit_analysis", {"verdict": "patch", "reason": "r"}),
                    call("submit_analysis", PATCH)])
    assert analyze_item(sf, r, no_http(), "g1", run_id=None).status == "verified"


def test_non_patch_is_judged(sf):
    r = router(sf, [call("submit_analysis", {"verdict": "event", "reason": "이벤트"})])
    assert analyze_item(sf, r, no_http(), "g1", run_id=None).status == "judged"
    assert item(sf).status == "judged" and item(sf).card is None


def test_text_only_answers_are_nudged_then_flagged(sf):
    r = router(sf, [text("음"), text("음"), text("음")])
    out = analyze_item(sf, r, no_http(), "g1", run_id=None)
    assert out.status == "flagged" and "제출하지 않음" in item(sf).flag_reason


def test_bad_tool_args_become_observation(sf):
    p = ScriptedProvider([call("submit_analysis", {"verdict": "nope"}), call("submit_analysis", PATCH)])
    r = LLMRouter([p], sf, sleep=lambda s: None)
    assert analyze_item(sf, r, no_http(), "g1", run_id=None).status == "verified"
    assert p.seen[1][-1].results[0].payload["error"] == "invalid_input"


def test_step_cap(sf):
    r = router(sf, [call("verify_quotes", {"quotes": ["base damage reduced"]})] * 3)
    out = analyze_item(sf, r, no_http(), "g1", run_id=None, max_steps=3)
    assert out.status == "flagged" and "단계 상한" in item(sf).flag_reason


def test_fetch_url_allowlist_and_saves_extra_text(sf):
    pages = {"https://www.dota2.com/patches/7.43": httpx.Response(
        200, html="<html><script>evil()</script><p>Full notes: Tusk armor +1</p></html>")}

    def handler(request):
        if request.url.host == "redirect.dota2.com":
            return httpx.Response(302, headers={"location": "https://evil.test/x"})
        return pages.get(str(request.url), httpx.Response(404))

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    tk = ItemToolkit(sf, "g1", http)
    from patchcard.tools.analysis import FetchUrlInput, VerifyQuotesInput
    out = tk.fetch_url(FetchUrlInput(url="https://www.dota2.com/patches/7.43"))
    assert "Tusk armor +1" in out.text and "evil" not in out.text
    assert "Tusk armor +1" in item(sf).extra_text
    assert tk.verify_quotes(VerifyQuotesInput(quotes=["Full notes: Tusk armor +1"])).results[0].found
    for bad in ["https://evil.test/x", "http://www.dota2.com/x", "https://dota2.com.evil.test/"]:
        with pytest.raises(ToolError) as ei:
            tk.fetch_url(FetchUrlInput(url=bad))
        assert ei.value.kind == "not_allowed"
    with pytest.raises(ToolError) as ei:
        tk.fetch_url(FetchUrlInput(url="https://redirect.dota2.com/a"))
    assert ei.value.kind == "not_allowed"


def test_read_item_text_chunks(sf):
    with sf() as s:
        long = "\n\n".join(f"para {i} " + "z" * 900 for i in range(50))
        s.get(NewsItem, "g1").clean_text = long
        s.commit()
    tk = ItemToolkit(sf, "g1", no_http())
    from patchcard.tools.analysis import ReadItemTextInput
    assert len(tk.chunks) >= 3
    assert tk.read_item_text(ReadItemTextInput(chunk=2)).text.startswith("para")
    with pytest.raises(ToolError):
        tk.read_item_text(ReadItemTextInput(chunk=99))


def games(sf):
    with sf() as s:
        return list(s.query(Game).order_by(Game.appid))


def test_plan_defaults_and_validation(sf):
    gs = games(sf)
    assert make_plan(None, "", gs)["appids"] == [g.appid for g in gs]
    r = router(sf, [call("make_plan", {"appids": [570, 999], "days": 14, "focus": "밸런스"})])
    plan = make_plan(r, "도타 2주", gs)
    assert plan["appids"] == [570] and plan["days"] == 14 and "999" in plan["note"]
    r = router(sf, [call("make_plan", {"appids": [], "days": 99})])
    assert "형식 오류" in make_plan(r, "x", gs)["note"]
    r = LLMRouter([ScriptedProvider([LLMError("auth", "k")])], sf, sleep=lambda s: None)
    assert "기본 계획" in make_plan(r, "x", gs)["note"]


def test_card_dropped_for_non_patch_verdict(sf):
    from patchcard.tools.analysis import SubmitAnalysisInput
    tk = ItemToolkit(sf, "g1", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    out = tk.submit_analysis(SubmitAnalysisInput.model_validate({**PATCH, "verdict": "sale_marketing"}))
    assert out.accepted and out.status == "judged"
    got = item(sf)
    assert got.card is None and got.status == ItemStatus.JUDGED
