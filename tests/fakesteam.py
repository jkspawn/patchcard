"""테스트용 가짜 Steam 서버 (httpx.MockTransport)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx

DAY = 86400


def ts(y: int, m: int, d: int, h: int = 12) -> int:
    return int(datetime(y, m, d, h, tzinfo=UTC).timestamp())


def news_item(gid: str, date: int, *, title: str = "Update", contents: str = "[p]Hello[/p]",
              tags: list[str] | None = None, feedname: str = "steam_community_announcements") -> dict:
    item = {"gid": gid, "title": title, "url": f"https://example.test/{gid}", "author": "dev",
            "contents": contents, "date": date, "feedname": feedname, "feed_type": 1}
    if tags:
        item["tags"] = tags
    return item


class FakeSteam:
    """appid별 공지 목록을 들고, enddate/count를 Steam처럼 처리한다."""

    def __init__(self) -> None:
        self.news: dict[int, list[dict]] = {}
        self.search_items: list[dict] = []
        self.requests: list[httpx.Request] = []
        # 경로별로 앞으로 돌려줄 강제 응답 (실패 주입용)
        self.forced: dict[str, list[Callable[[httpx.Request], httpx.Response]]] = {}
        # 디스코드 웹훅 흉내
        self.discord_requests: list[httpx.Request] = []
        self.discord_queue: list[httpx.Response] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport())

    def fail_next(self, path_part: str, response: Callable[[httpx.Request], httpx.Response]) -> None:
        self.forced.setdefault(path_part, []).append(response)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "discord.com":
            request.read()
            self.discord_requests.append(request)
            if self.discord_queue:
                return self.discord_queue.pop(0)
            return httpx.Response(200, json={"id": str(len(self.discord_requests))})
        self.requests.append(request)
        for part, queue in self.forced.items():
            if part in request.url.path and queue:
                return queue.pop(0)(request)
        if "storesearch" in request.url.path:
            return httpx.Response(200, json={"total": len(self.search_items), "items": self.search_items})
        if "GetNewsForApp" in request.url.path:
            appid = int(request.url.params["appid"])
            count = int(request.url.params.get("count", 20))
            enddate = request.url.params.get("enddate")
            items = sorted(self.news.get(appid, []), key=lambda i: i["date"], reverse=True)
            if enddate is not None:
                items = [i for i in items if i["date"] <= int(enddate)]
            return httpx.Response(200, json={"appnews": {"appid": appid, "newsitems": items[:count],
                                                         "count": len(items)}})
        return httpx.Response(404)
