"""Steam 도구: 게임 검색, 공식 공지 수집. 둘 다 읽기 전용이고 API 키가 필요 없다.

- 공지: ISteamNews/GetNewsForApp/v2 (공식 Web API)
- 검색: store.steampowered.com/api/storesearch (비공식 엔드포인트 → 실패하면 appid 직접 입력으로 대체)
"""
from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError

from .base import Tool, ToolError

SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
NEWS_URL = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
OFFICIAL_FEED = "steam_community_announcements"
PAGE_SIZE = 20
_SOUNDTRACK = re.compile(r"\b(soundtrack|OST)\b", re.IGNORECASE)


# ---------- 입력·출력 스키마 ----------

class SearchAppInput(BaseModel):
    term: str = Field(min_length=1, max_length=100, description="찾을 게임 이름 (영문 권장)")


class AppCandidate(BaseModel):
    appid: int
    name: str


class SearchAppOutput(BaseModel):
    candidates: list[AppCandidate] = Field(description="최대 5개. 비어 있으면 일치하는 게임 없음")


class FetchNewsInput(BaseModel):
    appid: int = Field(gt=0, description="Steam appid")
    since: date = Field(description="이 날짜(UTC 00:00) 이후에 올라온 공지만 가져온다")
    limit: int = Field(default=10, ge=1, le=20, description="가져올 최대 공지 수")


class NewsEntry(BaseModel):
    gid: str
    title: str
    url: str
    author: str = ""
    published_at: datetime = Field(description="UTC")
    tags: list[str] = Field(default_factory=list)
    contents: str = Field(description="원문 (BBCode 포함, 정제 전)")


class FetchNewsOutput(BaseModel):
    appid: int
    items: list[NewsEntry] = Field(description="최신순")
    truncated: bool = Field(description="limit이나 페이지 상한 때문에 덜 가져온 공지가 더 있을 수 있음")


# ---------- Steam 응답 형식 (검증용) ----------

class _RawNewsItem(BaseModel):
    gid: str
    title: str
    url: str
    author: str = ""
    contents: str = ""
    date: int
    feedname: str = ""
    tags: list[str] = Field(default_factory=list)


class _RawAppNews(BaseModel):
    appid: int
    newsitems: list[_RawNewsItem] = Field(default_factory=list)


class _RawNewsResponse(BaseModel):
    appnews: _RawAppNews


def _ts_to_utc(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, UTC).replace(tzinfo=None)


class SteamClient:
    def __init__(self, http: httpx.Client, *, country: str = "KR", timeout: float = 15.0,
                 max_pages: int = 3) -> None:
        self.http = http
        self.country = country
        self.timeout = timeout
        self.max_pages = max_pages

    def _get_json(self, url: str, params: dict[str, Any]) -> Any:
        try:
            r = self.http.get(url, params=params, timeout=self.timeout)
        except httpx.TimeoutException as e:
            raise ToolError("timeout", f"{url} 응답 시간 초과", retryable=True) from e
        except httpx.TransportError as e:
            raise ToolError("network", f"{url} 연결 실패: {e}", retryable=True) from e
        if r.status_code == 429:
            raise ToolError("rate_limited", "Steam 요청 한도 초과", retryable=True)
        if r.status_code >= 500:
            raise ToolError("http_error", f"Steam 서버 오류 {r.status_code}", retryable=True)
        if r.status_code in (400, 403, 404):
            raise ToolError("not_found", f"Steam이 {r.status_code}을 돌려줌 (appid 확인 필요)")
        if r.status_code >= 400:
            raise ToolError("http_error", f"Steam 요청 실패 {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise ToolError("bad_response", "Steam 응답이 JSON이 아님", retryable=True) from e

    def search_app(self, inp: SearchAppInput) -> SearchAppOutput:
        data = self._get_json(SEARCH_URL, {"term": inp.term, "cc": self.country, "l": "english"})
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ToolError("bad_response", "검색 응답에 items 목록이 없음", retryable=True)
        candidates = []
        for it in items:
            if not isinstance(it, dict) or it.get("type") != "app":
                continue
            # 사운드트랙 DLC도 type=app으로 온다. 워치리스트 대상이 아니므로 뺀다.
            if _SOUNDTRACK.search(str(it.get("name", ""))):
                continue
            try:
                candidates.append(AppCandidate(appid=int(it["id"]), name=str(it["name"])))
            except (KeyError, TypeError, ValueError):
                continue
        return SearchAppOutput(candidates=candidates[:5])

    def collect(self, appid: int, since_ts: int, *, max_pages: int | None = None) -> tuple[list[_RawNewsItem], bool]:
        """since_ts 이후 공식 공지를 최신순으로 모은다. (목록, 페이지 상한에 닿았는지)"""
        collected: dict[str, _RawNewsItem] = {}
        enddate: int | None = None
        hit_page_cap = True
        for _ in range(max_pages or self.max_pages):
            params: dict[str, Any] = {
                "appid": appid, "count": PAGE_SIZE, "maxlength": 0,
                "feeds": OFFICIAL_FEED, "format": "json",
            }
            if enddate is not None:
                params["enddate"] = enddate
            try:
                page = _RawNewsResponse.model_validate(self._get_json(NEWS_URL, params))
            except ValidationError as e:
                raise ToolError("bad_response", "공지 응답 형식이 예상과 다름", retryable=True) from e
            items = page.appnews.newsitems
            if not items:
                hit_page_cap = False
                break
            for it in items:
                # feeds 필터를 걸었지만, 외부 언론 피드가 섞여 들어오는 경우를 한 번 더 막는다.
                if it.feedname and it.feedname != OFFICIAL_FEED:
                    continue
                if it.date >= since_ts:
                    collected.setdefault(it.gid, it)
            oldest = min(it.date for it in items)
            if oldest < since_ts or len(items) < PAGE_SIZE:
                hit_page_cap = False
                break
            enddate = oldest - 1
        return sorted(collected.values(), key=lambda it: it.date, reverse=True), hit_page_cap

    def fetch_news(self, inp: FetchNewsInput) -> FetchNewsOutput:
        since_ts = int(datetime.combine(inp.since, time.min, tzinfo=UTC).timestamp())
        ordered, hit_page_cap = self.collect(inp.appid, since_ts)
        truncated = hit_page_cap or len(ordered) > inp.limit
        entries = [
            NewsEntry(gid=it.gid, title=it.title, url=it.url, author=it.author,
                      published_at=_ts_to_utc(it.date), tags=it.tags, contents=it.contents)
            for it in ordered[: inp.limit]
        ]
        return FetchNewsOutput(appid=inp.appid, items=entries, truncated=truncated)

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="steam_search_app",
                description=(
                    "게임 이름으로 Steam 앱 후보(appid, 이름)를 최대 5개 찾는다. "
                    "워치리스트에 새 게임을 추가할 때만 쓴다. 결과는 반드시 사람이 골라야 한다 "
                    "(비슷한 이름의 게임이 많음). 이미 appid를 알면 쓰지 않는다."
                ),
                input_model=SearchAppInput, output_model=SearchAppOutput,
                func=self.search_app,
            ),
            Tool(
                name="steam_fetch_news",
                description=(
                    "Steam 공식 공지(steam_community_announcements)만 기간을 정해 가져온다. "
                    "언론 기사는 포함하지 않는다. 결과의 tags에 'patchnotes'가 없어도 패치일 수 있으니 "
                    "패치 여부는 본문을 보고 판단한다. truncated가 true면 limit을 늘리거나 기간을 줄여 다시 부른다."
                ),
                input_model=FetchNewsInput, output_model=FetchNewsOutput,
                func=self.fetch_news,
            ),
        ]
