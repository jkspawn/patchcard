import json
import struct
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from patchcard.cards.render import PlaywrightRenderer, card_html
from patchcard.models import Game, NewsItem, Run
from patchcard.seed import seed
from patchcard.tools.discord import mask_webhook
from patchcard.web import create_app
from tests.fakellm import SmartProvider
from tests.fakerender import FakeRenderer
from tests.fakesteam import FakeSteam, news_item, ts

HOOKS = {"test": "https://discord.com/api/webhooks/123456789/secret-token"}


def recent(days_ago: int) -> int:
    d = date.today() - timedelta(days=days_ago)
    return ts(d.year, d.month, d.day)


@pytest.fixture
def ctx(tmp_path):
    fake = FakeSteam()
    fake.news[570] = [
        news_item("p1", recent(1), title="Dota 2 Patch 7.43",
                  contents="[p]Bex & Bogg: base damage reduced from 60 to 55[/p]"),
        news_item("p2", recent(2), title="Dota 2 Patch 7.42c", contents="[p]Tusk armor increased by 1[/p]"),
        news_item("e1", recent(3), title="Winter Event begins", contents="[p]Join the festivities now![/p]"),
    ]
    renderer = FakeRenderer()
    app = create_app(database_url=f"sqlite:///{tmp_path / 't.db'}", http_client=fake.client(),
                     sleep=lambda s: None, run_executor=lambda fn: fn(), renderer=renderer,
                     providers=[SmartProvider(plan_args={"appids": [570], "days": 7, "focus": ""})],
                     webhooks=dict(HOOKS))
    with app.state.session_factory() as s:
        seed(s)
    client = TestClient(app)
    client.post("/runs", data={"goal": "도타"})
    return fake, app, client, renderer


def get(app, gid):
    with app.state.session_factory() as s:
        return s.get(NewsItem, gid)


def edit_form(**over):
    form = {"title": "벡스 너프", "line_0": "기본 피해 60→55", "implication": "출시 직후 빠른 너프", "importance": "4"}
    form.update(over)
    return form


def test_pipeline_renders_cards_and_links_review(ctx):
    _, app, client, renderer = ctx
    assert len(renderer.htmls) == 2  # patch 2건만 카드
    with app.state.session_factory() as s:
        p1 = s.get(NewsItem, "p1")
        assert p1.card_png is not None and p1.rendered_at is not None
        assert s.get(NewsItem, "e1").card_png is None
    page = client.get("/runs/1").text
    assert "카드 검토" in page and "대기 2장" in page
    r = client.get("/cards/p1.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert client.get("/cards/e1.png").status_code == 404


def test_render_failure_is_recorded_not_fatal(tmp_path):
    fake = FakeSteam()
    fake.news[570] = [news_item("p1", recent(1), title="Patch", contents="[p]base damage reduced from 60 to 55[/p]")]
    app = create_app(database_url=f"sqlite:///{tmp_path / 't.db'}", http_client=fake.client(),
                     sleep=lambda s: None, run_executor=lambda fn: fn(), renderer=FakeRenderer(fail=True),
                     providers=[SmartProvider()], webhooks={})
    with app.state.session_factory() as s:
        seed(s)
    client = TestClient(app)
    assert "awaiting_review" in client.post("/runs", data={"goal": "x"}).text
    assert "browser missing" in get(app, "p1").render_error
    assert "카드 이미지 없음" in client.get("/runs/1/review").text


def test_card_html_escapes_and_fills_fields(ctx):
    _, app, *_ = ctx
    with app.state.session_factory() as s:
        item = s.get(NewsItem, "p1")
        item.card = {**item.card, "title": "<script>alert(1)</script>"}
        html = card_html(item, s.get(Game, 570), None)
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "Dota 2" in html and "store.steampowered.com/news/app/570/view/p1" in html
    assert "●●●●○" in html


def test_review_page_and_edit_rerenders(ctx):
    _, app, client, renderer = ctx
    page = client.get("/runs/1/review").text
    assert "근거: “Bex &amp; Bogg: base damage reduced from 60 to 55”" in page
    assert "Winter Event begins" in page  # 카드 없는 공지 목록
    before = len(renderer.htmls)
    r = client.post("/items/p1/edit", data=edit_form())
    assert "저장하고 카드를 다시 만들었어요" in r.text
    assert len(renderer.htmls) == before + 1 and "벡스 너프" in renderer.htmls[-1]
    item = get(app, "p1")
    assert item.card["title"] == "벡스 너프"
    assert item.card["summary"][0]["quote"] == "Bex & Bogg: base damage reduced from 60 to 55"  # 인용은 유지


@pytest.mark.parametrize("over,msg", [({"title": "x" * 41}, "40자 이내"), ({"line_0": " "}, "비울 수 없습니다"),
                                      ({"importance": "9"}, "1~5")])
def test_edit_validation(ctx, over, msg):
    _, _, client, _ = ctx
    assert msg in client.post("/items/p1/edit", data=edit_form(**over)).text


def test_flagged_needs_confirmation(ctx):
    _, app, client, _ = ctx
    with app.state.session_factory() as s:
        it = s.get(NewsItem, "p2")
        it.status, it.flag_reason = "flagged", "근거 검증 실패: 원문에 없는 인용 1개"
        s.commit()
    assert "직접 확인했다고 체크" in client.post("/items/p2/approve", data={}).text
    assert "승인했어요" in client.post("/items/p2/approve", data={"confirm_flagged": "on"}).text
    assert get(app, "p2").status == "approved"
    # 되돌리면 flagged로 돌아간다
    client.post("/items/p2/reopen")
    assert get(app, "p2").status == "flagged"


def test_approved_card_is_locked_until_reopened(ctx):
    _, app, client, _ = ctx
    client.post("/items/p1/approve", data={"note": "좋음"})
    assert "고칠 수 없습니다" in client.post("/items/p1/edit", data=edit_form()).text
    client.post("/items/p1/reopen")
    assert get(app, "p1").status == "verified"
    client.post("/items/p1/reject", data={})
    assert get(app, "p1").status == "rejected"


def test_publish_requires_confirmation_and_channel(ctx):
    fake, _, client, _ = ctx
    client.post("/items/p1/approve", data={})
    r = client.post("/runs/1/publish", data={"channel": "test"})
    assert r.status_code == 400 and "체크해야" in r.text
    r = client.post("/runs/1/publish", data={"channel": "main", "confirm": "on"})
    assert r.status_code == 400 and "채널을 고르세요" in r.text
    assert fake.discord_requests == []


def test_publish_sends_header_and_cards_then_done(ctx):
    fake, app, client, _ = ctx
    client.post("/items/p1/approve", data={})
    client.post("/items/p2/approve", data={})
    page = client.get("/runs/1/publish").text
    assert "보낼 카드 2장" in page and "discord.com/api/webhooks/123456…/****" in page
    assert "secret-token" not in page
    r = client.post("/runs/1/publish", data={"channel": "test", "confirm": "on"})
    assert "2장을 보냈어요" in r.text and "done" in r.text
    reqs = fake.discord_requests
    assert len(reqs) == 3
    header = json.loads(reqs[0].content)
    assert "PatchCard 경쟁작 업데이트" in header["content"] and header["allowed_mentions"] == {"parse": []}
    assert reqs[1].url.params["wait"] == "true"
    body = reqs[1].content
    assert b'name="files[0]"; filename="card.png"' in body and b"allowed_mentions" in body
    assert get(app, "p1").status == "sent" and get(app, "p1").sent_at is not None
    with app.state.session_factory() as s:
        assert s.get(Run, 1).status == "done"
    # 두 번 보내지 않는다
    r = client.post("/runs/1/publish", data={"channel": "test", "confirm": "on"})
    assert r.status_code == 400 and len(fake.discord_requests) == 3


def test_publish_keeps_unreviewed_cards_and_run_open(ctx):
    fake, app, client, _ = ctx
    client.post("/items/p1/approve", data={})
    r = client.post("/runs/1/publish", data={"channel": "test", "confirm": "on"})
    assert "1장을 보냈어요" in r.text
    with app.state.session_factory() as s:
        assert s.get(Run, 1).status == "awaiting_review"  # p2가 아직 검토 대기


def test_discord_rate_limit_then_success(ctx):
    fake, app, client, _ = ctx
    client.post("/items/p1/approve", data={})
    fake.discord_queue = [httpx.Response(200, json={"id": "h"}),
                          httpx.Response(429, json={"retry_after": 1.5}), httpx.Response(200, json={"id": "c"})]
    r = client.post("/runs/1/publish", data={"channel": "test", "confirm": "on"})
    assert "1장을 보냈어요" in r.text and get(app, "p1").status == "sent"


def test_bad_webhook_leaves_cards_approved(ctx):
    fake, app, client, _ = ctx
    client.post("/items/p1/approve", data={})
    client.post("/items/p2/approve", data={})
    fake.discord_queue = [httpx.Response(200, json={"id": "h"}), httpx.Response(404, json={"message": "Unknown Webhook"})]
    r = client.post("/runs/1/publish", data={"channel": "test", "confirm": "on"})
    assert "실패 2장" in r.text and "웹훅이 유효하지 않음" in r.text
    assert get(app, "p1").status == "approved" and get(app, "p2").status == "approved"
    assert len(fake.discord_requests) == 2  # 웹훅 오류 뒤로는 보내지 않음
    with app.state.session_factory() as s:
        assert s.get(Run, 1).status == "awaiting_review"


def test_mask_webhook():
    assert mask_webhook("https://discord.com/api/webhooks/123456789/abc") == "discord.com/api/webhooks/123456…/****"
    assert mask_webhook("nonsense") == "****"


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_available(), reason="Chromium이 설치되지 않음")
def test_real_playwright_render_size(ctx):
    _, app, *_ = ctx
    with app.state.session_factory() as s:
        html = card_html(s.get(NewsItem, "p1"), s.get(Game, 570), None)
    [png] = PlaywrightRenderer().render([html])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", png[16:24]) == (1080, 1350)
