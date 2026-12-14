"""FastAPI 앱 (HTMX 화면). 마일스톤 1: 워치리스트 화면 + 수동 공지 수집 미리보기."""
from __future__ import annotations

import hmac
import json

import threading
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import Body, Depends, FastAPI, Form, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .db import Base, ensure_columns, make_engine
from .oidc import GitHubOIDCVerifier, OIDCError
from .auth import COOKIE, Auth, AuthMiddleware, client_ip, set_session_cookie
from .agent.pipeline import Deps, create_run, execute_run, run_items
from .cards.labels import CATEGORY_LABELS, VERDICT_LABELS, steam_news_url
from .cards.render import CardRenderer, PlaywrightRenderer, card_html
from .cards.service import ReviewError, approve, edit_card, render_items, reject, reopen
from .llm.gemini import GeminiProvider
from .llm.openai_compat import OpenAICompatProvider
from .llm.router import LLMRouter, Provider
from .models import Game, GameProfile, ItemStatus, LLMCall, NewsItem, Run, RunStatus, ToolCall
from .services.collector import collect_game_news
from .services.watchlist import WatchlistError, add_game, list_games, news_counts, remove_game
from .tools.base import RetryPolicy, ToolError, ToolRunner
from .tools.discord import DiscordSender, mask_webhook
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
               run_executor: Callable[[Callable[[], None]], None] = _thread_executor,
               renderer: CardRenderer | None = None,
               webhooks: dict[str, str] | None = None,
               auth_password: str | None = None,
               oidc_verifier: GitHubOIDCVerifier | None = None) -> FastAPI:
    engine = make_engine(database_url or settings.database_url)
    Base.metadata.create_all(engine)
    ensure_columns(engine)
    SessionLocal = sessionmaker(engine, expire_on_commit=False)

    http = http_client or httpx.Client(
        headers={"User-Agent": "PatchCard/0.1 (course project)"}, follow_redirects=True
    )
    steam = SteamClient(http, country=settings.steam_country, timeout=settings.http_timeout)
    tools = steam.tools()
    llm_providers = providers if providers is not None else default_providers(http)
    card_renderer: CardRenderer = renderer or PlaywrightRenderer()
    hooks = webhooks if webhooks is not None else {
        "main": settings.discord_webhook_url, "test": settings.discord_test_webhook_url}
    discord = DiscordSender(http, SessionLocal, hooks, sleep=sleep)
    running: set[int] = set()
    running_lock = threading.Lock()

    def make_deps() -> Deps:
        llm = (LLMRouter(llm_providers, SessionLocal, max_calls=settings.llm_max_calls, sleep=sleep)
               if llm_providers else None)
        return Deps(session_factory=SessionLocal, steam=steam, http=http, llm=llm,
                    renderer=card_renderer)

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
    auth = Auth(settings.app_password if auth_password is None else auth_password, settings.session_secret)
    if settings.require_auth and not auth.enabled:
        raise RuntimeError("REQUIRE_AUTH=1인데 APP_PASSWORD가 비어 있습니다. 배포 환경에서는 비밀번호가 필수입니다.")
    app.add_middleware(AuthMiddleware, auth=auth)
    oidc = oidc_verifier or GitHubOIDCVerifier(settings.github_oidc_repo)
    app.state.session_factory = SessionLocal
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["kst"] = _kst
    templates.env.filters["json_ko"] = lambda v: json.dumps(v, ensure_ascii=False)  # 한글을 \uXXXX 대신 그대로 (HTML 이스케이프는 유지)
    templates.env.globals["auth_enabled"] = auth.enabled
    templates.env.globals.update(verdict_labels=VERDICT_LABELS, category_labels=CATEGORY_LABELS,
                                 steam_news_url=steam_news_url)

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

    # ---------------- 인증 ----------------

    def _safe_next(nxt: str) -> str:
        # 다른 사이트로 보내는 오픈 리다이렉트를 막는다
        return nxt if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else "/runs"

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/runs") -> Response:
        if not auth.enabled or auth.valid(request.cookies.get(COOKIE)):
            return RedirectResponse(_safe_next(next), status_code=303)
        return templates.TemplateResponse(request, "login.html", {"next": _safe_next(next), "error": None})

    @app.post("/login", response_class=HTMLResponse)
    def login_submit(request: Request, password: str = Form(""), next: str = Form("/runs")) -> Response:
        if not auth.enabled:
            return RedirectResponse("/runs", status_code=303)
        ip = client_ip(request)
        if auth.blocked(ip):
            return templates.TemplateResponse(request, "login.html", {
                "next": _safe_next(next), "error": "로그인 실패가 너무 많아요. 10분 뒤에 다시 시도하세요."},
                status_code=429)
        if not auth.check_password(ip, password):
            return templates.TemplateResponse(request, "login.html", {
                "next": _safe_next(next), "error": "비밀번호가 맞지 않아요."}, status_code=401)
        resp = RedirectResponse(_safe_next(next), status_code=303)
        set_session_cookie(resp, auth, request)
        return resp

    @app.post("/logout")
    def logout() -> RedirectResponse:
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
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
        review_waiting = sum(1 for it in items if it.card and it.status in
                             (ItemStatus.VERIFIED, ItemStatus.FLAGGED))
        approved = sum(1 for it in items if it.status == ItemStatus.APPROVED)
        return {"run": run, "items": items, "timeline": timeline, "games": games, "counts": counts,
                "review_waiting": review_waiting, "approved": approved,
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
                       authorization: str = Header(default=""),
                       s: Session = Depends(get_session)) -> JSONResponse:
        """GitHub Actions 정기 실행이 부르는 엔드포인트.

        인증 두 가지 중 하나: (1) GitHub OIDC 토큰 (Authorization: Bearer, 비밀 값 불필요, 기본)
        (2) X-Cron-Token == CRON_TOKEN (예비). 둘 다 설정이 없으면 닫혀 있다.
        """
        if not settings.github_oidc_repo and not settings.cron_token:
            return JSONResponse({"error": "정기 실행 인증이 설정되지 않음"}, status_code=503)
        ok = False
        if authorization.lower().startswith("bearer ") and settings.github_oidc_repo:
            try:
                oidc.verify(authorization[7:].strip())
                ok = True
            except OIDCError as e:
                return JSONResponse({"error": str(e)}, status_code=403)
        elif settings.cron_token and x_cron_token:
            ok = hmac.compare_digest(x_cron_token.strip().encode(), settings.cron_token.encode())
        if not ok:
            return JSONResponse({"error": "인증 실패"}, status_code=403)
        run = create_run(s, str(payload.get("goal", ""))[:500], "cron")
        start_run(run.id)
        return JSONResponse({"run_id": run.id}, status_code=202)

    from .evals.labeling import register as register_eval
    register_eval(app, templates)

    # ---------------- 카드 · 검토(H2) · 발송(H3) ----------------

    @app.get("/cards/{gid}.png")
    def card_png(gid: str, s: Session = Depends(get_session)) -> Response:
        item = s.get(NewsItem, gid)
        if item is None or item.card_png is None:
            return Response(status_code=404)
        return Response(item.card_png, media_type="image/png",
                        headers={"Cache-Control": "no-cache"})

    @app.get("/cards/{gid}/preview", response_class=HTMLResponse)
    def card_preview(gid: str, s: Session = Depends(get_session)) -> HTMLResponse:
        item = s.get(NewsItem, gid)
        if item is None or not item.card:
            return HTMLResponse("카드가 없습니다.", status_code=404)
        return HTMLResponse(card_html(item, s.get(Game, item.appid), s.get(GameProfile, 1)))

    def review_items(s: Session, run: Run) -> tuple[list[NewsItem], list[NewsItem]]:
        items = run_items(s, run)
        return [it for it in items if it.card], [it for it in items if not it.card]

    def card_partial(request: Request, s: Session, gid: str, *, error: str | None = None,
                     notice: str | None = None) -> HTMLResponse:
        item = s.get(NewsItem, gid)
        game = s.get(Game, item.appid)
        return templates.TemplateResponse(request, "_review_card.html", {
            "it": item, "game_name": game.name if game else item.appid, "error": error, "notice": notice})

    @app.get("/runs/{run_id}/review", response_class=HTMLResponse)
    def review_page(request: Request, run_id: int, s: Session = Depends(get_session)) -> HTMLResponse:
        run = s.get(Run, run_id)
        if run is None:
            return HTMLResponse("없는 실행입니다.", status_code=404)
        cards, others = review_items(s, run)
        games = {g.appid: g.name for g in s.scalars(select(Game))}
        return templates.TemplateResponse(request, "review.html", {
            "run": run, "cards": cards, "others": others, "games": games, "nav": "runs"})

    def _edit_args(form: dict) -> dict:
        lines = [form[k] for k in sorted(k for k in form if k.startswith("line_"))]
        try:
            importance = int(form.get("importance", "0"))
        except ValueError:
            importance = 0
        return {"title": form.get("title", ""), "lines": lines,
                "implication": form.get("implication", ""), "importance": importance}

    @app.post("/items/{gid}/edit", response_class=HTMLResponse)
    async def item_edit(request: Request, gid: str) -> HTMLResponse:
        form = dict(await request.form())
        with SessionLocal() as s:
            try:
                edit_card(s, gid, **_edit_args(form))
            except ReviewError as e:
                return card_partial(request, s, gid, error=str(e))
        errors = render_items(SessionLocal, card_renderer, [gid])
        with SessionLocal() as s:
            err = errors.get(gid)
            return card_partial(request, s, gid, error=f"렌더링 실패: {err}" if err else None,
                                notice=None if err else "저장하고 카드를 다시 만들었어요.")

    @app.post("/items/{gid}/render", response_class=HTMLResponse)
    def item_render(request: Request, gid: str) -> HTMLResponse:
        errors = render_items(SessionLocal, card_renderer, [gid])
        with SessionLocal() as s:
            err = errors.get(gid)
            return card_partial(request, s, gid, error=f"렌더링 실패: {err}" if err else None,
                                notice=None if err else "카드를 다시 만들었어요.")

    @app.post("/items/{gid}/approve", response_class=HTMLResponse)
    def item_approve(request: Request, gid: str, confirm_flagged: str = Form(""),
                     note: str = Form(""), s: Session = Depends(get_session)) -> HTMLResponse:
        try:
            approve(s, gid, confirmed_flagged=confirm_flagged == "on", note=note)
        except ReviewError as e:
            return card_partial(request, s, gid, error=str(e))
        return card_partial(request, s, gid, notice="승인했어요.")

    @app.post("/items/{gid}/reject", response_class=HTMLResponse)
    def item_reject(request: Request, gid: str, note: str = Form(""),
                    s: Session = Depends(get_session)) -> HTMLResponse:
        try:
            reject(s, gid, note=note)
        except ReviewError as e:
            return card_partial(request, s, gid, error=str(e))
        return card_partial(request, s, gid, notice="반려했어요.")

    @app.post("/items/{gid}/reopen", response_class=HTMLResponse)
    def item_reopen(request: Request, gid: str, s: Session = Depends(get_session)) -> HTMLResponse:
        try:
            reopen(s, gid)
        except ReviewError as e:
            return card_partial(request, s, gid, error=str(e))
        return card_partial(request, s, gid, notice="검토 대기로 되돌렸어요.")

    def publish_context(s: Session, run: Run) -> dict:
        cards, _ = review_items(s, run)
        ready = [it for it in cards if it.status == ItemStatus.APPROVED]
        sent = [it for it in cards if it.status == ItemStatus.SENT]
        waiting = [it for it in cards if it.status in (ItemStatus.VERIFIED, ItemStatus.FLAGGED)]
        games = {g.appid: g.name for g in s.scalars(select(Game))}
        header = build_header(run, ready, games)
        channels = [(k, mask_webhook(v)) for k, v in hooks.items() if v]
        return {"run": run, "ready": ready, "sent": sent, "waiting": waiting, "games": games,
                "header": header, "channels": channels, "nav": "runs"}

    def build_header(run: Run, ready: list[NewsItem], games: dict[int, str]) -> str:
        lines = [f"📰 **PatchCard 경쟁작 업데이트** ({_kst(run.period_start)[:10]} ~ {_kst(run.period_end)[:10]}) · {len(ready)}건"]
        for it in ready:
            lines.append(f"• {games.get(it.appid, it.appid)} — {it.card['title']}")
        return "\n".join(lines)

    @app.get("/runs/{run_id}/publish", response_class=HTMLResponse)
    def publish_page(request: Request, run_id: int, s: Session = Depends(get_session)) -> HTMLResponse:
        run = s.get(Run, run_id)
        if run is None:
            return HTMLResponse("없는 실행입니다.", status_code=404)
        return templates.TemplateResponse(request, "publish.html", publish_context(s, run))

    @app.post("/runs/{run_id}/publish", response_class=HTMLResponse)
    def publish_send(request: Request, run_id: int, channel: str = Form(""),
                     confirm: str = Form(""), s: Session = Depends(get_session)) -> HTMLResponse:
        run = s.get(Run, run_id)
        if run is None:
            return HTMLResponse("없는 실행입니다.", status_code=404)
        ctx = publish_context(s, run)
        if run.status not in (RunStatus.AWAITING_REVIEW, RunStatus.PUBLISHING):
            ctx["error"] = f"지금 상태({run.status})에서는 발송할 수 없습니다."
        elif confirm != "on":
            ctx["error"] = "발송 확인란에 체크해야 보낼 수 있습니다."
        elif channel not in hooks or not hooks.get(channel):
            ctx["error"] = "보낼 채널을 고르세요."
        elif not ctx["ready"]:
            ctx["error"] = "보낼 승인된 카드가 없습니다."
        if "error" in ctx:
            return templates.TemplateResponse(request, "publish.html", ctx, status_code=400)

        run.status = RunStatus.PUBLISHING
        s.commit()
        runner = ToolRunner(discord.tools(), SessionLocal, run_id=run_id,
                            retry=RetryPolicy(attempts=1))
        result, error = None, None
        try:
            result = runner.call("send_discord", {
                "gids": [it.gid for it in ctx["ready"]][:10], "channel": channel, "header": ctx["header"]})
        except ToolError as e:
            error = f"발송 실패 ({e.kind}): {e.message}"
        s.expire_all()
        run = s.get(Run, run_id)
        ctx = publish_context(s, run)
        done = result is not None and not result.failed and not ctx["ready"] and not ctx["waiting"]
        run.status = RunStatus.DONE if done else RunStatus.AWAITING_REVIEW
        s.commit()
        ctx.update(result=result, error=error, channel_name=channel)
        return templates.TemplateResponse(request, "publish.html", ctx)

    return app
