"""실제 Postgres에서 전체 흐름을 확인한다. PATCHCARD_TEST_PG_URL이 있을 때만 돈다 (배포 DB가 Postgres이므로).

예: PATCHCARD_TEST_PG_URL=postgresql://postgres@localhost:55432/patchcard_test uv run pytest tests/test_postgres.py
테이블을 모두 지우고 시작하므로 반드시 테스트 전용 DB를 쓴다.
"""
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from patchcard.db import Base, ensure_columns, make_engine
from patchcard.models import NewsItem
from patchcard.seed import seed
from patchcard.web import create_app
from tests.fakellm import SmartProvider
from tests.fakerender import FakeRenderer
from tests.fakesteam import FakeSteam, news_item
from tests.test_runs import recent

PG = os.getenv("PATCHCARD_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG, reason="PATCHCARD_TEST_PG_URL 없음")


@pytest.fixture
def pg():
    engine = make_engine(PG)
    from patchcard import models  # noqa: F401
    Base.metadata.drop_all(engine)
    engine.dispose()
    yield PG


def test_full_flow_on_postgres(pg):
    fake = FakeSteam()
    fake.news[570] = [news_item("p1", recent(1), title="Dota 2 Patch 7.43",
                                contents="[p]Bex & Bogg: base damage reduced from 60 to 55[/p]"),
                      news_item("e1", recent(2), title="Winter Event begins", contents="[p]Join now![/p]")]
    app = create_app(database_url=pg, http_client=fake.client(), sleep=lambda s: None,
                     providers=[SmartProvider(plan_args={"appids": [570], "days": 7, "focus": ""})],
                     run_executor=lambda fn: fn(), renderer=FakeRenderer(),
                     webhooks={"test": "https://discord.com/api/webhooks/1/abc"}, auth_password="")
    with app.state.session_factory() as s:
        seed(s)
        seed(s)  # 멱등
    c = TestClient(app)
    r = c.post("/runs", data={"goal": "도타"})
    assert "awaiting_review" in r.text
    with app.state.session_factory() as s:
        item = s.get(NewsItem, "p1")
        assert item.status == "verified" and item.rendered_at and len(item.card_png) > 0
    assert c.get("/cards/p1.png").content[:4] == b"\x89PNG"
    assert c.post("/items/p1/approve").status_code == 200
    r = c.post("/runs/1/publish", data={"channel": "test", "confirm": "on"})
    assert "1장을 보냈어요" in r.text and len(fake.discord_requests) == 2
    with app.state.session_factory() as s:
        assert s.get(NewsItem, "p1").status == "sent"


def test_ensure_columns_on_postgres(pg):
    engine = make_engine(pg)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text('ALTER TABLE news_items DROP COLUMN "send_error"'))
    assert ensure_columns(engine) == ["news_items.send_error"]
    assert ensure_columns(engine) == []
    engine.dispose()
