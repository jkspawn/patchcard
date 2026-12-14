"""FastAPI 앱 (HTMX 화면). 마일스톤 1: 워치리스트 화면 + 수동 공지 수집 미리보기."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import Body, Depends, FastAPI, Form, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .db import Base, make_engine
from .agent.pipeline import Deps, create_run, execute_run, run_items
from .llm.gemini import GeminiProvider
from .llm.openai_compat import OpenAICompatProvider
from .llm.router import LLMRouter, Provider
from .models import Game, GameProfile, LLMCall, NewsItem, Run, RunStatus, ToolCall
from .services.collector import collect_game_news
from .services.watchlist import WatchlistError, add_game, list_games, news_counts, remove_game
from .tools.base import ToolError, ToolRunner
from .tools.steam import SteamClient

TEMPLATES_DIR = Path(__file__).parent / "templates"
KST = timedelta(hours=9)
COLLECT_DAYS = 7


def _kst(dt: datetime | None) -> str:
    return (dt + KST).strftime("%Y-%m-%d %H:%M") if dt else "-"


ACTIVE_STATES = {RunStatus.PLANNED, RunStatus.COLLECTING, RunStatus.ANALYZING}
RESUMABLE_STATES = {RunStatus.PARTIAL, RunStatus.FAILED}


def _thread_executor(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, daemon=True).start()


def default_providers(http: httpx.Client) -> list[Provider]:
    providers: list[Provider] = []
    if settings.gemini_api_key:
        providers.append(GeminiProvider(http, settings.gemini_api_key, settings.gemini_model))
    if settings.groq_api_key and settings.groq_model:
        providers.append(OpenAICompatProvider(http, settings.groq_api_key, settings.groq_model))
    return providers


def create_app(*, database_url: str | None = None, http_client: httpx.Client | None = None,
               sleep: Callable[[float], None] = time.sleep,
               providers: list[Provider] | None = None,
               run_executor: Callable[[Callable[[], None]], None] = _thread_executor) -> FastAPI:
    engine = make_engine(database_url or settings.database_url)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(engine, expire_on_commit=False)

    http = http_client or httpx.Client(
        headers={"User-Agent": "PatchCard/0.1 (course project)"}, follow_redirects=True
    )
    steam = SteamClient(http, country=settings.steam_country, timeout=settings.http_timeout)
    tools = steam.tools()
    llm_providers = providers if providers is not None else default_providers(http)
    running: set[int] = set()
    running_lock = threading.Lock()

    def make_deps() -> Deps:
        llm = (LLMRouter(llm_providers, SessionLocal, max_calls=settings.llm_max_calls, sleep=sleep)
               if llm_providers else None)
        return Deps(session_factory=SessionLocal, steam=steam, http=http, llm=llm)

    def start_run(run_id: int) -> bool:
        with running_lock:
            if run_id in running:
                return False
            running.add(run_id)

        def job() -> None:
            try:
                execute_run(make_deps(), run_id)
            finally:
                with running_lock:
                    running.discard(run_id)

        run_executor(job)
        return True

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
            "profile": s.get(GameProfile, 1), "collect_days": COLLECT_DAYS, "nav": "watchlist",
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

    # ---------------- 실행 ----------------

    def run_context(s: Session, run: Run) -> dict:
        items = run_items(s, run)
        tool_calls = list(s.scalars(select(ToolCall).where(ToolCall.run_id == run.id)))
        llm_calls = list(s.scalars(select(LLMCall).where(LLMCall.run_id == run.id)))
        timeline = sorted([("tool", c) for c in tool_calls] + [("llm", c) for c in llm_calls],
                          key=lambda x: (x[1].created_at, x[0]))
        games = {g.appid: g.name for g in s.scalars(select(Game))}
        counts: dict[str, int] = {}
        for it in items:
            counts[it.status] = counts.get(it.status, 0) + 1
        return {"run": run, "items": items, "timeline": timeline, "games": games, "counts": counts,
                "active": run.status in ACTIVE_STATES, "resumable": run.status in RESUMABLE_STATES,
                "llm_count": len(llm_calls), "tool_count": len(tool_calls),
                "tokens": sum(c.input_tokens + c.output_tokens for c in llm_calls)}

    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request, s: Session = Depends(get_session)) -> HTMLResponse:
        runs = list(s.scalars(select(Run).order_by(Run.id.desc()).limit(30)))
        return templates.TemplateResponse(request, "runs.html", {
            "runs": runs, "nav": "runs", "llm_ready": bool(llm_providers),
            "llm_names": ", ".join(f"{p.name} ({p.model})" for p in llm_providers),
        })

    @app.post("/runs")
    def runs_create(goal: str = Form(""), s: Session = Depends(get_session)) -> RedirectResponse:
        run = create_run(s, goal[:500], "manual")
        start_run(run.id)
        return RedirectResponse(f"/runs/{run.id}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_detail(request: Request, run_id: int, s: Session = Depends(get_session)) -> HTMLResponse:
        run = s.get(Run, run_id)
        if run is None:
            return HTMLResponse("없는 실행입니다.", status_code=404)
        return templates.TemplateResponse(request, "run_detail.html", {**run_context(s, run), "nav": "runs"})

    @app.get("/runs/{run_id}/body", response_class=HTMLResponse)
    def run_body(request: Request, run_id: int, s: Session = Depends(get_session)) -> HTMLResponse:
        run = s.get(Run, run_id)
        if run is None:
            return HTMLResponse("없는 실행입니다.", status_code=404)
        return templates.TemplateResponse(request, "_run_body.html", run_context(s, run))

    @app.post("/runs/{run_id}/resume")
    def run_resume(run_id: int, s: Session = Depends(get_session)) -> RedirectResponse:
        run = s.get(Run, run_id)
        if run is not None and run.status in RESUMABLE_STATES:
            start_run(run_id)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/api/runs")
    def api_create_run(payload: dict = Body(default={}),
                       x_cron_token: str = Header(default=""),
                       s: Session = Depends(get_session)) -> JSONResponse:
        """GitHub Actions cron이 부르는 엔드포인트. CRON_TOKEN이 설정돼 있어야만 열린다."""
        if not settings.cron_token:
            return JSONResponse({"error": "CRON_TOKEN이 설정되지 않음"}, status_code=503)
        if x_cron_token != settings.cron_token:
            return JSONResponse({"error": "토큰 불일치"}, status_code=403)
        run = create_run(s, str(payload.get("goal", ""))[:500], "cron")
        start_run(run.id)
        return JSONResponse({"run_id": run.id}, status_code=202)

    return app
