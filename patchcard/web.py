"""FastAPI 앱 (HTMX 화면). 마일스톤 1: 워치리스트 화면 + 수동 공지 수집 미리보기."""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .db import Base, make_engine
from .models import Game, GameProfile, NewsItem, ToolCall
from .services.collector import collect_game_news
from .services.watchlist import WatchlistError, add_game, list_games, news_counts, remove_game
from .tools.base import ToolError, ToolRunner
from .tools.steam import SteamClient

TEMPLATES_DIR = Path(__file__).parent / "templates"
KST = timedelta(hours=9)
COLLECT_DAYS = 7


def _kst(dt: datetime | None) -> str:
    return (dt + KST).strftime("%Y-%m-%d %H:%M") if dt else "-"


def create_app(*, database_url: str | None = None, http_client: httpx.Client | None = None,
               sleep: Callable[[float], None] = time.sleep) -> FastAPI:
    engine = make_engine(database_url or settings.database_url)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(engine, expire_on_commit=False)

    http = http_client or httpx.Client(
        headers={"User-Agent": "PatchCard/0.1 (course project)"}, follow_redirects=True
    )
    steam = SteamClient(http, country=settings.steam_country, timeout=settings.http_timeout)
    tools = steam.tools()

    app = FastAPI(title="PatchCard")
    app.state.session_factory = SessionLocal
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["kst"] = _kst

    def get_session() -> Iterator[Session]:
        with SessionLocal() as s:
            yield s

    def make_runner() -> ToolRunner:
        return ToolRunner(tools, SessionLocal, sleep=sleep)

    def games_partial(request: Request, s: Session, *, error: str | None = None,
                      notice: str | None = None, clear_candidates: bool = False) -> HTMLResponse:
        resp = templates.TemplateResponse(request, "_games.html", {
            "games": list_games(s), "counts": news_counts(s), "error": error,
            "notice": notice, "clear_candidates": clear_candidates,
        })
        resp.headers["HX-Trigger"] = "toolcalls-changed"
        return resp

    @app.get("/")
    def index() -> RedirectResponse:
        return RedirectResponse("/watchlist", status_code=303)

    @app.get("/watchlist", response_class=HTMLResponse)
    def watchlist_page(request: Request, s: Session = Depends(get_session)) -> HTMLResponse:
        return templates.TemplateResponse(request, "watchlist.html", {
            "games": list_games(s), "counts": news_counts(s), "error": None, "notice": None,
            "profile": s.get(GameProfile, 1), "collect_days": COLLECT_DAYS,
        })

    @app.post("/watchlist/search", response_class=HTMLResponse)
    def watchlist_search(request: Request, term: str = Form("")) -> HTMLResponse:
        candidates, error = [], None
        try:
            out = make_runner().call("steam_search_app", {"term": term.strip()})
            candidates = out.candidates  # type: ignore[attr-defined]
            if not candidates:
                error = f"'{term}'와 일치하는 게임이 없습니다."
        except ToolError as e:
            error = f"검색 실패 ({e.kind}): {e.message}. 아래에 appid를 직접 입력할 수 있어요."
        resp = templates.TemplateResponse(request, "_candidates.html", {
            "candidates": candidates, "error": error, "term": term,
        })
        resp.headers["HX-Trigger"] = "toolcalls-changed"
        return resp

    @app.post("/watchlist", response_class=HTMLResponse)
    def watchlist_add(request: Request, appid: str = Form(""), name: str = Form(""),
                      s: Session = Depends(get_session)) -> HTMLResponse:
        try:
            game = add_game(s, int(appid) if appid.strip().isdigit() else 0, name)
        except WatchlistError as e:
            return games_partial(request, s, error=str(e))
        return games_partial(request, s, notice=f"{game.name}을(를) 추가했어요.",
                             clear_candidates=True)

    @app.post("/watchlist/{appid}/remove", response_class=HTMLResponse)
    def watchlist_remove(request: Request, appid: int,
                         s: Session = Depends(get_session)) -> HTMLResponse:
        try:
            remove_game(s, appid)
        except WatchlistError as e:
            return games_partial(request, s, error=str(e))
        return games_partial(request, s, notice="제거했어요. 수집 기록은 남아 있어요.")

    def news_partial(request: Request, s: Session, game: Game, *, result=None,
                     error: str | None = None) -> HTMLResponse:
        items = list(s.scalars(
            select(NewsItem).where(NewsItem.appid == game.appid)
            .order_by(NewsItem.published_at.desc()).limit(30)
        ))
        resp = templates.TemplateResponse(request, "_news.html", {
            "game": game, "items": items, "result": result, "error": error,
        })
        resp.headers["HX-Trigger"] = "toolcalls-changed, games-changed"
        return resp

    @app.get("/watchlist/{appid}/news", response_class=HTMLResponse)
    def watchlist_news(request: Request, appid: int,
                       s: Session = Depends(get_session)) -> HTMLResponse:
        game = s.get(Game, appid)
        if game is None:
            return HTMLResponse("<p class='error'>없는 게임입니다.</p>", status_code=404)
        return news_partial(request, s, game)

    @app.post("/watchlist/{appid}/collect", response_class=HTMLResponse)
    def watchlist_collect(request: Request, appid: int,
                          s: Session = Depends(get_session)) -> HTMLResponse:
        game = s.get(Game, appid)
        if game is None or not game.active:
            return HTMLResponse("<p class='error'>워치리스트에 없는 게임입니다.</p>", status_code=404)
        since = date.today() - timedelta(days=COLLECT_DAYS)
        try:
            result = collect_game_news(s, make_runner(), game, since)
        except ToolError as e:
            return news_partial(request, s, game, error=f"수집 실패 ({e.kind}): {e.message}")
        return news_partial(request, s, game, result=result)

    @app.get("/partials/games", response_class=HTMLResponse)
    def partial_games(request: Request, s: Session = Depends(get_session)) -> HTMLResponse:
        return templates.TemplateResponse(request, "_games.html", {
            "games": list_games(s), "counts": news_counts(s), "error": None, "notice": None,
        })

    @app.get("/partials/toolcalls", response_class=HTMLResponse)
    def partial_toolcalls(request: Request, s: Session = Depends(get_session)) -> HTMLResponse:
        calls = list(s.scalars(select(ToolCall).order_by(ToolCall.id.desc()).limit(15)))
        return templates.TemplateResponse(request, "_toolcalls.html", {"calls": calls})

    return app
