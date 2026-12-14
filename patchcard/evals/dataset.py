"""평가 데이터셋 만들기: 게임마다 공지 5건을 패치·비패치가 섞이도록 고른다."""
from __future__ import annotations

import random
import re
import time
from datetime import UTC, datetime

from ..tools.base import ToolError
from ..tools.steam import NEWS_URL, OFFICIAL_FEED, SteamClient
from .store import load_cached, save_cached, save_dataset

PATCHY_TITLE = re.compile(r"patch|hotfix|update|balance|changelog|fixes", re.IGNORECASE)


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def select(items: list, n: int, rng: random.Random) -> list:
    """태그 붙은 패치 1건, 태그 없는 '패치 같은 제목' 1건, 나머지는 그 밖에서 고르고, 모자라면 아무거나로 채운다.

    정답은 사람이 붙이므로 여기서의 분류는 고르는 데만 쓴다.
    """
    tagged = [i for i in items if "patchnotes" in i.tags]
    untagged_patchy = [i for i in items if "patchnotes" not in i.tags and PATCHY_TITLE.search(i.title)]
    others = [i for i in items if i not in tagged and i not in untagged_patchy]
    picked: list = []

    def take(pool: list, k: int) -> None:
        pool = [i for i in pool if i not in picked]
        picked.extend(rng.sample(pool, min(k, len(pool))))

    take(tagged, 1)
    take(untagged_patchy, 1 if tagged else 2)
    take(others, n - len(picked))
    take(items, n - len(picked))
    return sorted(picked, key=lambda i: i.date, reverse=True)


def build(steam: SteamClient, games: list[tuple[int, str]], *, per_game: int = 5, days: int = 180,
          seed: int = 7, max_pages: int = 5) -> list[dict]:
    since = int(time.time()) - days * 86400
    entries: list[dict] = []
    for appid, name in games:
        items, _ = steam.collect(appid, since, max_pages=max_pages)
        for it in select(items, per_game, random.Random(seed * 1_000_003 + appid)):
            entries.append({"gid": it.gid, "appid": appid, "game": name, "title": it.title,
                            "url": f"https://store.steampowered.com/news/app/{appid}/view/{it.gid}",
                            "published_at": _iso(it.date), "date_ts": it.date, "tags": it.tags})
            save_cached(it.gid, {"gid": it.gid, "appid": appid, "title": it.title, "date_ts": it.date,
                                 "tags": it.tags, "contents": it.contents})
    save_dataset(entries)
    return entries


def ensure_cached(steam: SteamClient, entry: dict) -> dict:
    """캐시에 본문이 없으면 게시 시각을 enddate로 걸어 같은 공지를 다시 받아 온다 (저장소를 새로 받은 경우)."""
    cached = load_cached(entry["gid"])
    if cached is not None:
        return cached
    data = steam._get_json(NEWS_URL, {"appid": entry["appid"], "count": 5, "maxlength": 0,
                                      "feeds": OFFICIAL_FEED, "format": "json",
                                      "enddate": entry["date_ts"]})
    for it in data.get("appnews", {}).get("newsitems", []):
        if str(it.get("gid")) == entry["gid"]:
            cached = {"gid": entry["gid"], "appid": entry["appid"], "title": it.get("title", ""),
                      "date_ts": it.get("date"), "tags": it.get("tags", []), "contents": it.get("contents", "")}
            save_cached(entry["gid"], cached)
            return cached
    raise ToolError("not_found", f"공지 {entry['gid']}를 다시 찾지 못했습니다")
