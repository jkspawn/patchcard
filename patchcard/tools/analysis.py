"""공지 1건을 분석하는 에이전트가 쓰는 도구 묶음.

- read_item_text: 긴 본문의 다른 조각 읽기 (읽기 전용)
- fetch_url: 허용된 공식 도메인만 읽기 (읽기 전용)
- verify_quotes: 인용이 원문에 그대로 있는지 확인 (결정적, LLM 미사용)
- submit_analysis: 결과 제출 (자기 DB에만 쓰기). 제출 시 근거 검증을 코드가 강제한다.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from ..models import Game, ItemStatus, NewsItem, utcnow
from .base import Tool, ToolError
from .cleaner import chunk_text, clean_steam_text

STEAM_DOMAINS = ["store.steampowered.com", "steamcommunity.com"]
MAX_REWRITES = 2          # 근거 검증 실패 후 다시 쓰기 허용 횟수
FETCH_MAX_CHARS = 8000
CHUNK_CHARS = 15000  # 긴 패치노트도 1~2번에 읽게 (6000이면 호출이 5~6번으로 늘었음)
MIN_QUOTE_CHARS = 8

Verdict = Literal["patch", "event", "sale_marketing", "other"]
Category = Literal["balance", "content", "bm_shop", "system_qol", "bugfix", "other"]


# ---------- 스키마 ----------

class ReadItemTextInput(BaseModel):
    chunk: int = Field(ge=1, description="읽을 조각 번호 (1부터)")


class ReadItemTextOutput(BaseModel):
    chunk: int
    total_chunks: int
    text: str


class FetchUrlInput(BaseModel):
    url: str = Field(max_length=1000, description="https 공식 페이지 URL")


class FetchUrlOutput(BaseModel):
    url: str
    text: str
    truncated: bool


class VerifyQuotesInput(BaseModel):
    quotes: list[str] = Field(min_length=1, max_length=10, description="원문에서 그대로 복사한 구절들")


class QuoteCheck(BaseModel):
    quote: str
    found: bool


class VerifyQuotesOutput(BaseModel):
    results: list[QuoteCheck]


class SummaryLine(BaseModel):
    text: str = Field(min_length=1, max_length=120, description="한국어 요약 한 줄")
    quote: str = Field(min_length=1, max_length=300,
                       description="이 줄의 근거. 원문에서 그대로 복사한 구절 (번역·수정 금지, 8자 이상)")


class CardDraft(BaseModel):
    title: str = Field(min_length=1, max_length=40, description="카드 제목 (한국어)")
    summary: list[SummaryLine] = Field(min_length=1, max_length=3, description="핵심 변경 1~3줄")
    implication: str = Field(min_length=1, max_length=200,
                             description="우리 게임 프로필 기준 시사점 1~2문장 (한국어)")


class SubmitAnalysisInput(BaseModel):
    verdict: Verdict = Field(description="patch=게임이 실제로 바뀜 / event / sale_marketing / other")
    reason: str = Field(min_length=1, max_length=300, description="판단 이유 한 문장 (한국어)")
    categories: list[Category] = Field(default_factory=list, description="patch일 때 해당하는 변경 분류")
    importance: int = Field(default=1, ge=1, le=5, description="우리 게임에 주는 의미 1~5")
    card: CardDraft | None = Field(default=None, description="patch이면 필수")


class SubmitAnalysisOutput(BaseModel):
    accepted: bool
    status: str = Field(description="verified | judged | flagged | retry")
    unverified_quotes: list[str] = Field(default_factory=list)
    message: str


# ---------- 근거 대조 ----------

_QUOTE_CHARS = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                              "–": "-", "—": "-", " ": " "})


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS).lower()
    text = re.sub(r"\s+", " ", text)
    return text.strip(" \"'.,;:!?…-")


def quote_found(quote: str, source: str) -> bool:
    q = normalize(quote)
    return len(q) >= MIN_QUOTE_CHARS and q in normalize(source)


# ---------- 도구 묶음 ----------

class ItemToolkit:
    """공지 1건에 묶인 도구들. 에이전트 루프가 끝나면 finished/outcome을 본다."""

    def __init__(self, session_factory: sessionmaker[Session], gid: str, http: httpx.Client, *,
                 timeout: float = 15.0, check_quotes: bool = True) -> None:
        self.session_factory = session_factory
        self.gid = gid
        self.http = http
        self.timeout = timeout
        self.finished = False
        self.outcome: str | None = None
        # False면 인용 검증을 끈다 (평가의 비교 실험용. 실제 실행에서는 항상 켠다)
        self.check_quotes = check_quotes
        with session_factory() as s:
            item = s.get(NewsItem, gid)
            if item is None:
                raise ValueError(f"없는 공지: {gid}")
            game = s.get(Game, item.appid)
            self.chunks = chunk_text(item.clean_text, CHUNK_CHARS) or [""]
            self.allowed_domains = STEAM_DOMAINS + list(game.official_domains if game else [])

    # --- read_item_text
    def read_item_text(self, inp: ReadItemTextInput) -> ReadItemTextOutput:
        if inp.chunk > len(self.chunks):
            raise ToolError("invalid_input", f"조각은 1~{len(self.chunks)}번까지 있습니다")
        return ReadItemTextOutput(chunk=inp.chunk, total_chunks=len(self.chunks),
                                  text=self.chunks[inp.chunk - 1])

    # --- fetch_url
    def _allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and any(
            host == d or host.endswith("." + d) for d in self.allowed_domains)

    def fetch_url(self, inp: FetchUrlInput) -> FetchUrlOutput:
        if not self._allowed(inp.url):
            raise ToolError("not_allowed",
                            f"허용되지 않은 주소입니다. 허용 도메인: {', '.join(self.allowed_domains)}")
        try:
            r = self.http.get(inp.url, timeout=self.timeout)
        except httpx.TimeoutException as e:
            raise ToolError("timeout", "페이지 응답 시간 초과", retryable=True) from e
        except httpx.TransportError as e:
            raise ToolError("network", f"페이지 연결 실패: {e}", retryable=True) from e
        if not self._allowed(str(r.url)):  # 리다이렉트로 허용 밖으로 나간 경우
            raise ToolError("not_allowed", f"허용 밖 주소로 이동됨: {r.url.host}")
        if r.status_code >= 500 or r.status_code == 429:
            raise ToolError("http_error", f"페이지 오류 {r.status_code}", retryable=True)
        if r.status_code >= 400:
            raise ToolError("not_found", f"페이지를 읽을 수 없음 {r.status_code}")
        raw = r.content[:2_000_000].decode(r.encoding or "utf-8", errors="replace")
        raw = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
        text = clean_steam_text(raw)
        truncated = len(text) > FETCH_MAX_CHARS
        text = text[:FETCH_MAX_CHARS]
        with self.session_factory() as s:
            item = s.get(NewsItem, self.gid)
            item.extra_text = (item.extra_text + f"\n\n[출처 {inp.url}]\n" + text).strip()
            s.commit()
        return FetchUrlOutput(url=inp.url, text=text, truncated=truncated)

    # --- verify_quotes
    def _source(self, s: Session) -> str:
        item = s.get(NewsItem, self.gid)
        return f"{item.clean_text}\n{item.extra_text}"

    def verify_quotes(self, inp: VerifyQuotesInput) -> VerifyQuotesOutput:
        with self.session_factory() as s:
            source = self._source(s)
        return VerifyQuotesOutput(results=[QuoteCheck(quote=q, found=quote_found(q, source))
                                           for q in inp.quotes])

    # --- submit_analysis
    def submit_analysis(self, inp: SubmitAnalysisInput) -> SubmitAnalysisOutput:
        if self.finished:
            raise ToolError("invalid_input", "이미 제출을 마쳤습니다")
        if inp.verdict == "patch" and (inp.card is None or not inp.categories):
            return SubmitAnalysisOutput(
                accepted=False, status="retry",
                message="verdict가 patch이면 card와 categories가 필요합니다. 채워서 다시 제출하세요.")
        if inp.verdict != "patch" and inp.card is not None:
            # 카드는 패치 공지만 만든다. 패치가 아닌데 카드가 오면 버린다 (검토 대기열에 잘못 올라가지 않게).
            inp = inp.model_copy(update={"card": None})
        with self.session_factory() as s:
            item = s.get(NewsItem, self.gid)
            source = f"{item.clean_text}\n{item.extra_text}"
            unverified = [line.quote for line in (inp.card.summary if inp.card else [])
                          if self.check_quotes and not quote_found(line.quote, source)]
            if unverified and item.submit_attempts < MAX_REWRITES:
                item.submit_attempts += 1
                s.commit()
                return SubmitAnalysisOutput(
                    accepted=False, status="retry", unverified_quotes=unverified,
                    message=(f"인용 {len(unverified)}개가 원문에 없습니다. 번역하거나 고치지 말고 원문 구절을 "
                             f"그대로 복사해 다시 제출하세요. (남은 기회 {MAX_REWRITES - item.submit_attempts}번)"))
            item.verdict = inp.verdict
            item.verdict_reason = inp.reason
            item.categories = list(inp.categories)
            item.importance = inp.importance
            item.card = inp.card.model_dump() if inp.card else None
            item.analyzed_at = utcnow()
            if unverified:
                item.status = ItemStatus.FLAGGED
                item.flag_reason = f"근거 검증 실패: 원문에 없는 인용 {len(unverified)}개"
                status = "flagged"
            else:
                item.status = ItemStatus.VERIFIED if inp.card else ItemStatus.JUDGED
                item.flag_reason = None
                status = "verified" if inp.card else "judged"
            s.commit()
        self.finished = True
        self.outcome = status
        return SubmitAnalysisOutput(accepted=True, status=status, unverified_quotes=unverified,
                                    message="제출 완료. 더 할 일이 없습니다.")

    def tools(self) -> list[Tool]:
        tools = self._all_tools()
        return tools if self.check_quotes else [t for t in tools if t.name != "verify_quotes"]

    def _all_tools(self) -> list[Tool]:
        return [
            Tool("read_item_text",
                 "공지 본문이 여러 조각으로 나뉘어 있을 때 다른 조각을 읽는다. 1번 조각은 이미 받았다.",
                 ReadItemTextInput, ReadItemTextOutput, self.read_item_text),
            Tool("fetch_url",
                 "본문이 잘렸거나 '전체 패치노트는 링크 참고'처럼 공식 페이지로 넘길 때만 쓴다. "
                 "Steam과 이 게임의 공식 도메인만 읽을 수 있다. 본문이 충분하면 쓰지 않는다.",
                 FetchUrlInput, FetchUrlOutput, self.fetch_url),
            Tool("verify_quotes",
                 "카드 요약의 근거 인용이 원문에 그대로 있는지 제출 전에 확인한다.",
                 VerifyQuotesInput, VerifyQuotesOutput, self.verify_quotes),
            Tool("submit_analysis",
                 "분석 결과를 제출한다. 공지 1건당 마지막에 한 번 부른다. accepted=false면 message대로 고쳐 다시 제출한다.",
                 SubmitAnalysisInput, SubmitAnalysisOutput, self.submit_analysis, risk="write_internal"),
        ]
