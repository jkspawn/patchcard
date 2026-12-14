"""PRD 13장의 기본 워치리스트와 가상 '우리 게임' 프로필을 넣는다. 여러 번 실행해도 안전하다.

실행: uv run python -m patchcard.seed
"""
from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .db import Base, ensure_columns, make_engine
from .models import Game, GameProfile

DEFAULT_WATCHLIST: list[tuple[int, str]] = [
    (570, "Dota 2"),
    (730, "Counter-Strike 2"),
    (578080, "PUBG: BATTLEGROUNDS"),
    (1172470, "Apex Legends"),
    (2694490, "Path of Exile 2"),
    (230410, "Warframe"),
    (2767030, "Marvel Rivals"),
    (252490, "Rust"),
]

OFFICIAL_DOMAINS: dict[int, list[str]] = {
    570: ["dota2.com"],
    730: ["counter-strike.net"],
    578080: ["pubg.com"],
    1172470: ["ea.com"],
    2694490: ["pathofexile.com"],
    230410: ["warframe.com"],
    2767030: ["marvelrivals.com"],
    252490: ["rust.facepunch.com"],
}

DEFAULT_PROFILE = dict(
    name="Project Ember (가칭)",
    genre="5대5 히어로 슈터",
    platform="PC (Steam)",
    bm="부분 유료화. 시즌 배틀패스, 캐릭터 스킨 상점",
    live_ops="8주 시즌, 2주마다 밸런스 패치",
    pitch="짧은 교전과 스킬 조합이 핵심인 팀 슈터",
)


def seed(session: Session) -> tuple[int, bool]:
    added = 0
    for appid, name in DEFAULT_WATCHLIST:
        game = session.get(Game, appid)
        if game is None:
            session.add(Game(appid=appid, name=name, official_domains=OFFICIAL_DOMAINS.get(appid, [])))
            added += 1
        elif not game.official_domains:
            game.official_domains = OFFICIAL_DOMAINS.get(appid, [])
    profile_created = session.get(GameProfile, 1) is None
    if profile_created:
        session.add(GameProfile(id=1, **DEFAULT_PROFILE))
    session.commit()
    return added, profile_created


def main() -> None:
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    ensure_columns(engine)
    with sessionmaker(engine)() as s:
        added, created = seed(s)
    print(f"게임 {added}개 추가, 프로필 {'생성' if created else '유지'}")


if __name__ == "__main__":
    main()
