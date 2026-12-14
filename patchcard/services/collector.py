"""공지 수집 단계: 도구로 가져오고 → 이미 본 공지는 건너뛰고 → 정제해서 저장한다.

같은 기간으로 다시 돌려도 gid 기준으로 중복 저장하지 않는다 (멱등).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Game, ItemStatus, NewsItem, utcnow
from ..tools.base import ToolRunner
from ..tools.cleaner import clean_steam_text
from ..tools.steam import FetchNewsOutput


@dataclass
class CollectResult:
    appid: int
    fetched: int
    new: int
    skipped_existing: int
    truncated: bool


def collect_game_news(session: Session, runner: ToolRunner, game: Game, since: date, *,
                      run_id: int | None = None, limit: int = 10) -> CollectResult:
    out = runner.call("steam_fetch_news", {"appid": game.appid, "since": since, "limit": limit})
    assert isinstance(out, FetchNewsOutput)
    gids = [e.gid for e in out.items]
    existing = set(session.scalars(select(NewsItem.gid).where(NewsItem.gid.in_(gids)))) if gids else set()
    new = 0
    for e in out.items:
        if e.gid in existing:
            continue
        session.add(NewsItem(
            gid=e.gid, appid=game.appid, run_id=run_id, title=e.title, url=e.url,
            author=e.author, published_at=e.published_at, tags=e.tags,
            raw_contents=e.contents, clean_text=clean_steam_text(e.contents),
            status=ItemStatus.CLEANED,
        ))
        new += 1
    game.last_fetched_at = utcnow()
    session.commit()
    return CollectResult(appid=game.appid, fetched=len(out.items), new=new,
                         skipped_existing=len(out.items) - new, truncated=out.truncated)
