"""카드 HTML 만들기와 PNG 렌더링 (1080×1350)."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Protocol

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..models import Game, GameProfile, NewsItem
from .labels import CATEGORY_LABELS, VERDICT_LABELS, steam_news_url

WIDTH, HEIGHT = 1080, 1350
_env = Environment(loader=FileSystemLoader(str(Path(__file__).parent)),
                   autoescape=select_autoescape(["html"]))


def card_html(item: NewsItem, game: Game | None, profile: GameProfile | None) -> str:
    if not item.card:
        raise ValueError(f"카드 초안이 없는 공지: {item.gid}")
    return _env.get_template("card.html").render(
        card=item.card,
        game_name=game.name if game else str(item.appid),
        date=(item.published_at + timedelta(hours=9)).strftime("%Y.%m.%d"),
        verdict_label=VERDICT_LABELS.get(item.verdict or "", "분석"),
        flagged=item.status == "flagged",
        categories=item.categories or [],
        category_labels=CATEGORY_LABELS,
        importance=max(1, min(5, item.importance or 1)),
        profile_name=profile.name if profile else "우리 게임",
        source_url=steam_news_url(item.appid, item.gid).removeprefix("https://"),
    )


class CardRenderer(Protocol):
    def render(self, htmls: list[str]) -> list[bytes]: ...


class PlaywrightRenderer:
    """헤드리스 Chromium으로 HTML을 PNG로 찍는다. 묶음마다 브라우저를 한 번만 띄운다."""

    def render(self, htmls: list[str]) -> list[bytes]:
        from playwright.sync_api import sync_playwright

        out: list[bytes] = []
        with sync_playwright() as p:
            # 컨테이너의 /dev/shm은 작아서(64MB) 기본 설정이면 Chromium이 죽을 수 있다
            browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
                for html in htmls:
                    page.set_content(html, wait_until="load")
                    out.append(page.screenshot(type="png", clip={"x": 0, "y": 0, "width": WIDTH, "height": HEIGHT}))
            finally:
                browser.close()
        return out
