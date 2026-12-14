"""실험 실행기. 설정마다 같은 40건을 돌려 eval/results/<설정>.json 에 남긴다.

- 규칙 설정(tags_rule, title_rule)은 LLM 없이 바로 끝난다: 비교 기준선.
- 에이전트 설정은 실제 에이전트 루프(analyze_item)를 설정마다 따로 둔 작업 DB(eval/work/)에서 돌린다.
  개발용 DB(data/patchcard.db)는 건드리지 않는다.
- 끊겨도 된다: 이미 끝난 공지는 건너뛰고, Gemini 하루 한도에 닿으면 저장하고 멈춘다. 다시 실행하면 이어서 한다.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ..agent.item_agent import analyze_item
from ..agent.prompts import ITEM_SYSTEM
from ..config import settings
from ..db import Base, ensure_columns, make_engine
from ..llm.router import LLMRouter, Provider
from ..llm.types import BudgetExceeded, LLMUnavailable
from ..models import Game, GameProfile, ItemStatus, LLMCall, NewsItem, ToolCall
from ..seed import DEFAULT_PROFILE, OFFICIAL_DOMAINS
from ..tools.analysis import quote_found
from ..tools.base import ToolError
from ..tools.cleaner import clean_steam_text
from ..tools.steam import SteamClient
from .dataset import PATCHY_TITLE, ensure_cached
from .prompts_v1 import ITEM_SYSTEM_V1
from .store import eval_dir, load_dataset, load_results, save_results


@dataclass(frozen=True)
class Config:
    description: str
    kind: str  # rule | agent
    rule: Callable[[dict], str] | None = None
    system: str = ITEM_SYSTEM
    check_quotes: bool = True


CONFIGS: dict[str, Config] = {
    "tags_rule": Config("기준선 1: Steam 태그에 patchnotes가 있으면 패치", "rule",
                        rule=lambda c: "patch" if "patchnotes" in c["tags"] else "other"),
    "title_rule": Config("기준선 2: 태그 또는 제목에 patch/update/hotfix 등이 있으면 패치", "rule",
                         rule=lambda c: "patch" if ("patchnotes" in c["tags"] or PATCHY_TITLE.search(c["title"]))
                         else "other"),
    "agent_v1": Config("에이전트 · 개선 전 프롬프트 · 인용 검증 켬", "agent", system=ITEM_SYSTEM_V1),
    "agent_v2": Config("에이전트 · 현재 프롬프트 · 인용 검증 켬 (실제 서비스 설정)", "agent"),
    "agent_v2_noverify": Config("에이전트 · 현재 프롬프트 · 인용 검증 끔 (검증 효과 비교)", "agent",
                                check_quotes=False),
}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _work_db(name: str) -> sessionmaker[Session]:
    path = eval_dir() / "work" / f"{name}.db"
    engine = make_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    ensure_columns(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as s:
        if s.get(GameProfile, 1) is None:
            s.add(GameProfile(id=1, **DEFAULT_PROFILE))
            s.commit()
    return factory


def _prepare_item(factory: sessionmaker[Session], entry: dict, cached: dict) -> None:
    """작업 DB에 공지를 '정제 끝' 상태로 새로 넣는다 (이전 시도의 결과는 지운다)."""
    with factory() as s:
        if s.get(Game, entry["appid"]) is None:
            s.add(Game(appid=entry["appid"], name=entry["game"],
                       official_domains=OFFICIAL_DOMAINS.get(entry["appid"], [])))
        old = s.get(NewsItem, entry["gid"])
        if old is not None:
            s.delete(old)
            s.flush()
        s.add(NewsItem(gid=entry["gid"], appid=entry["appid"], title=entry["title"], url=entry["url"],
                       author="", published_at=datetime.fromtimestamp(entry["date_ts"], UTC).replace(tzinfo=None),
                       tags=entry["tags"], raw_contents=cached["contents"],
                       clean_text=clean_steam_text(cached["contents"]), status=ItemStatus.CLEANED))
        s.commit()


def _max_id(s: Session, model) -> int:
    return s.scalar(select(func.coalesce(func.max(model.id), 0))) or 0


def _collect(factory: sessionmaker[Session], gid: str, outcome_status: str, llm_from: int,
             tool_from: int, seconds: float) -> dict:
    with factory() as s:
        item = s.get(NewsItem, gid)
        source = f"{item.clean_text}\n{item.extra_text}"
        card = item.card or None
        quotes = [{"quote": line["quote"], "found": quote_found(line["quote"], source)}
                  for line in (card or {}).get("summary", [])]
        llm = s.scalars(select(LLMCall).where(LLMCall.item_gid == gid, LLMCall.id > llm_from)).all()
        tools = s.scalars(select(ToolCall).where(ToolCall.item_gid == gid, ToolCall.id > tool_from)).all()
        return {
            "ok": True, "status": outcome_status, "verdict": item.verdict,
            "categories": item.categories or [], "importance": item.importance,
            "card_title": card["title"] if card else None, "quotes": quotes,
            "flag_reason": item.flag_reason,
            "llm_calls": len(llm), "llm_errors": sum(1 for c in llm if not c.ok),
            "input_tokens": sum(c.input_tokens for c in llm), "output_tokens": sum(c.output_tokens for c in llm),
            "tool_calls": [t.tool for t in tools], "tool_errors": sum(1 for t in tools if not t.ok),
            "seconds": round(seconds, 1), "finished_at": _now(),
        }


def run_config(name: str, *, providers: list[Provider] | None = None, steam: SteamClient | None = None,
               http: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep,
               max_calls: int | None = None, limit: int | None = None,
               log: Callable[[str], None] = print) -> dict:
    cfg = CONFIGS[name]
    dataset = load_dataset()
    if not dataset:
        raise SystemExit("데이터셋이 없습니다. 먼저 build를 실행하세요.")
    results = load_results(name)
    results.update(config=name, description=cfg.description)
    items: dict = results.setdefault("items", {})
    http = http or httpx.Client(headers={"User-Agent": "PatchCard/0.1 (course project)"}, follow_redirects=True)
    steam = steam or SteamClient(http)
    summary: dict = {"config": name, "done": 0, "skipped": 0, "errors": 0, "stopped": None}

    if cfg.kind == "rule":
        for e in dataset:
            cached = {"tags": e["tags"], "title": e["title"]}
            items[e["gid"]] = {"ok": True, "status": "judged", "verdict": cfg.rule(cached),
                               "categories": [], "importance": None, "quotes": [], "llm_calls": 0,
                               "input_tokens": 0, "output_tokens": 0, "tool_calls": [], "seconds": 0.0,
                               "finished_at": _now()}
            summary["done"] += 1
        save_results(name, results)
        return summary

    if providers is None:
        from ..web import default_providers
        providers = default_providers(http)
    if not providers:
        raise SystemExit("LLM 키가 없습니다 (.env의 GEMINI_API_KEY).")
    factory = _work_db(name)
    router = LLMRouter(providers, factory, max_calls=max_calls or int(settings.llm_max_calls) * 10, sleep=sleep)
    router.reset(None)
    results["model"] = f"{providers[0].name}/{providers[0].model}"

    todo = [e for e in dataset if not items.get(e["gid"], {}).get("ok")]
    summary["skipped"] = len(dataset) - len(todo)
    for n, e in enumerate(todo[:limit] if limit else todo, 1):
        gid = e["gid"]
        try:
            cached = ensure_cached(steam, e)
        except ToolError as err:
            items[gid] = {"ok": False, "error": f"본문 없음: {err.message}", "finished_at": _now()}
            summary["errors"] += 1
            save_results(name, results)
            continue
        _prepare_item(factory, e, cached)
        with factory() as s:
            llm_from, tool_from = _max_id(s, LLMCall), _max_id(s, ToolCall)
        started = time.perf_counter()
        try:
            outcome = analyze_item(factory, router, http, gid, run_id=None, system=cfg.system,
                                   check_quotes=cfg.check_quotes)
        except (LLMUnavailable, BudgetExceeded) as err:
            # 이 공지는 미완료로 남기고 멈춘다. 다음 실행 때 처음부터 다시 분석한다.
            items[gid] = {"ok": False, "error": str(err)[:300], "finished_at": _now()}
            summary["stopped"] = str(err)[:300]
            save_results(name, results)
            log(f"[{name}] 멈춤: {summary['stopped']}")
            break
        items[gid] = _collect(factory, gid, outcome.status, llm_from, tool_from, time.perf_counter() - started)
        summary["done"] += 1
        save_results(name, results)
        r = items[gid]
        log(f"[{name}] {summary['skipped'] + n}/{len(dataset)} {e['game'][:14]:14} {r['verdict'] or '-':15} "
            f"{r['status']:9} LLM {r['llm_calls']} · {e['title'][:50]}")
    summary["llm_calls_total"] = router.calls
    return summary
