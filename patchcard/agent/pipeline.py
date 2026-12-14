"""실행 파이프라인 (상태 기계). 단계마다 DB에 체크포인트를 남겨 끊겨도 이어서 할 수 있다.

planned → collecting → analyzing → rendering → awaiting_review → (사람 승인 후) publishing → done
LLM 상한·제공자 장애는 partial, 그 밖의 예외는 failed. 둘 다 resume으로 이어서 한다.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..cards.render import CardRenderer
from ..cards.service import render_items
from ..llm.router import LLMRouter
from ..llm.types import BudgetExceeded, LLMUnavailable
from ..models import Game, ItemStatus, NewsItem, Run, RunStatus, utcnow
from ..services.collector import collect_game_news
from ..services.watchlist import list_games
from ..tools.base import ToolError, ToolRunner
from ..tools.steam import SteamClient
from .item_agent import analyze_item
from .planner import make_plan

log = logging.getLogger(__name__)

FINAL_STATES = {RunStatus.AWAITING_REVIEW, RunStatus.PUBLISHING, RunStatus.DONE}
MAX_ITEMS_PER_RUN = 30


@dataclass
class Deps:
    session_factory: sessionmaker[Session]
    steam: SteamClient
    http: httpx.Client
    llm: LLMRouter | None
    renderer: CardRenderer | None = None


def create_run(session: Session, goal: str, trigger: str) -> Run:
    now = utcnow()
    run = Run(goal=goal.strip(), trigger=trigger, status=RunStatus.PLANNED,
              period_start=now - timedelta(days=7), period_end=now)
    session.add(run)
    session.commit()
    return run


def _save(s: Session, run: Run, **fields) -> None:
    for k, v in fields.items():
        setattr(run, k, v)
    s.commit()


def execute_run(deps: Deps, run_id: int) -> str:
    sf = deps.session_factory
    with sf() as s:
        run = s.get(Run, run_id)
        if run is None or run.status in FINAL_STATES:
            return run.status if run else "missing"
        _save(s, run, error=None)
    if deps.llm is not None:
        deps.llm.reset(run_id)

    try:
        # 1) 계획
        with sf() as s:
            run = s.get(Run, run_id)
            if run.plan is None:
                plan = make_plan(deps.llm, run.goal, list_games(s))
                plan.update({"collected": [], "skipped": {}})
                _save(s, run, plan=plan, period_start=run.period_end - timedelta(days=plan["days"]))
            if deps.llm is None:
                raise LLMUnavailable("LLM이 설정되지 않음 (.env의 GEMINI_API_KEY 확인)")

        # 2) 수집 (게임 단위 체크포인트)
        with sf() as s:
            run = s.get(Run, run_id)
            _save(s, run, status=RunStatus.COLLECTING)
            plan = dict(run.plan)
            runner = ToolRunner(deps.steam.tools(), sf, run_id=run_id)
            for appid in plan["appids"]:
                if appid in plan["collected"]:
                    continue
                game = s.get(Game, appid)
                try:
                    collect_game_news(s, runner, game, run.period_start.date(), run_id=run_id)
                except ToolError as e:
                    plan["skipped"] = {**plan["skipped"], str(appid): f"{e.kind}: {e.message}"}
                plan["collected"] = [*plan["collected"], appid]
                _save(s, run, plan=dict(plan))

        # 3) 분석 (공지 단위 체크포인트: 상태가 cleaned인 것만 분석)
        with sf() as s:
            run = s.get(Run, run_id)
            _save(s, run, status=RunStatus.ANALYZING)
            gids = list(s.scalars(
                select(NewsItem.gid).where(
                    NewsItem.appid.in_(run.plan["appids"]),
                    NewsItem.published_at >= run.period_start,
                    NewsItem.published_at <= run.period_end,
                    NewsItem.status == ItemStatus.CLEANED,
                ).order_by(NewsItem.published_at.desc()).limit(MAX_ITEMS_PER_RUN)
            ))
            focus = run.plan.get("focus", "")
        for gid in gids:
            analyze_item(sf, deps.llm, deps.http, gid, run_id=run_id, focus=focus)

        # 4) 카드 렌더링 (PNG가 없는 카드만 → 이어하기 안전)
        with sf() as s:
            run = s.get(Run, run_id)
            _save(s, run, status=RunStatus.RENDERING)
            pending = [it.gid for it in run_items(s, run)
                       if it.card and it.card_png is None and it.status != ItemStatus.REJECTED]
        if deps.renderer is not None and pending:
            render_items(sf, deps.renderer, pending)

        with sf() as s:
            _save(s, s.get(Run, run_id), status=RunStatus.AWAITING_REVIEW)
        return RunStatus.AWAITING_REVIEW

    except (BudgetExceeded, LLMUnavailable) as e:
        with sf() as s:
            _save(s, s.get(Run, run_id), status=RunStatus.PARTIAL, error=str(e))
        return RunStatus.PARTIAL
    except Exception as e:  # 예상 못 한 오류도 상태에 남겨 화면에서 보이게 한다
        log.exception("run %s failed", run_id)
        with sf() as s:
            _save(s, s.get(Run, run_id), status=RunStatus.FAILED, error=f"{type(e).__name__}: {e}")
        return RunStatus.FAILED


def run_items(session: Session, run: Run) -> list[NewsItem]:
    """실행 상세 화면에 보여 줄 공지: 계획한 게임·기간 안의 공지."""
    if not run.plan:
        return []
    return list(session.scalars(
        select(NewsItem).where(
            NewsItem.appid.in_(run.plan["appids"]),
            NewsItem.published_at >= run.period_start,
            NewsItem.published_at <= run.period_end,
        ).order_by(NewsItem.importance.desc().nulls_last(), NewsItem.published_at.desc())
    ))
