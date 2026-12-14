"""워치리스트 관리. 게임 추가는 사람이 검색 후보 중 하나를 고른 뒤에만 일어난다 (H1)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Game, NewsItem

MAX_GAMES = 10


class WatchlistError(Exception):
    pass


def list_games(session: Session) -> list[Game]:
    return list(session.scalars(select(Game).where(Game.active.is_(True)).order_by(Game.name)))


def news_counts(session: Session) -> dict[int, int]:
    rows = session.execute(select(NewsItem.appid, func.count()).group_by(NewsItem.appid))
    return {appid: n for appid, n in rows}


def add_game(session: Session, appid: int, name: str) -> Game:
    name = name.strip()
    if appid <= 0:
        raise WatchlistError("appid는 양의 정수여야 합니다.")
    if not name:
        raise WatchlistError("게임 이름을 입력하세요.")
    game = session.get(Game, appid)
    if game is not None and game.active:
        raise WatchlistError(f"이미 등록된 게임입니다: {game.name}")
    active = session.scalar(select(func.count()).select_from(Game).where(Game.active.is_(True)))
    if (active or 0) >= MAX_GAMES:
        raise WatchlistError(f"워치리스트는 최대 {MAX_GAMES}개까지입니다. 먼저 하나를 제거하세요.")
    if game is None:
        game = Game(appid=appid, name=name)
        session.add(game)
    else:
        game.active = True
        game.name = name
    session.commit()
    return game


def remove_game(session: Session, appid: int) -> None:
    game = session.get(Game, appid)
    if game is None or not game.active:
        raise WatchlistError("워치리스트에 없는 게임입니다.")
    game.active = False  # 수집 기록은 남긴다
    session.commit()
