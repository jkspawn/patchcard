"""DB 모델. 시각은 모두 UTC naive datetime으로 저장한다 (화면에서 KST로 변환)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class RunStatus:
    PLANNED = "planned"
    COLLECTING = "collecting"
    ANALYZING = "analyzing"
    RENDERING = "rendering"
    AWAITING_REVIEW = "awaiting_review"
    PUBLISHING = "publishing"
    DONE = "done"
    PARTIAL = "partial"
    FAILED = "failed"


class ItemStatus:
    FETCHED = "fetched"
    CLEANED = "cleaned"
    JUDGED = "judged"
    DRAFTED = "drafted"
    VERIFIED = "verified"
    FLAGGED = "flagged"
    RENDERED = "rendered"
    APPROVED = "approved"
    REJECTED = "rejected"
    SENT = "sent"


class Game(Base):
    """워치리스트에 등록된 경쟁작. 제거하면 active=False로 숨긴다 (수집 기록 보존)."""

    __tablename__ = "games"

    appid: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # fetch_url이 읽어도 되는 공식 사이트 도메인 (Steam 도메인은 항상 허용)
    official_domains: Mapped[list[str]] = mapped_column(JSON, default=list)


class GameProfile(Base):
    """시사점 작성에 쓰는 '우리 게임' 프로필. 한 행만 쓴다 (id=1)."""

    __tablename__ = "game_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    name: Mapped[str] = mapped_column(String(100))
    genre: Mapped[str] = mapped_column(String(100))
    platform: Mapped[str] = mapped_column(String(100))
    bm: Mapped[str] = mapped_column(String(200))
    live_ops: Mapped[str] = mapped_column(String(200))
    pitch: Mapped[str] = mapped_column(String(300))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(String(20))  # manual | cron
    status: Mapped[str] = mapped_column(String(30), default=RunStatus.PLANNED)
    period_start: Mapped[datetime] = mapped_column(DateTime)
    period_end: Mapped[datetime] = mapped_column(DateTime)
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class NewsItem(Base):
    """Steam 공식 공지 1건. gid가 기본 키라 같은 공지를 두 번 저장하지 않는다."""

    __tablename__ = "news_items"

    gid: Mapped[str] = mapped_column(String(40), primary_key=True)
    appid: Mapped[int] = mapped_column(ForeignKey("games.appid"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str] = mapped_column(String(1000))
    author: Mapped[str] = mapped_column(String(200), default="")
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    raw_contents: Mapped[str] = mapped_column(Text)
    clean_text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default=ItemStatus.FETCHED)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # fetch_url로 보충한 본문 (근거 검증에도 쓴다)
    extra_text: Mapped[str] = mapped_column(Text, default="")

    # ---- 분석 결과 (에이전트가 submit_analysis로 제출) ----
    verdict: Mapped[str | None] = mapped_column(String(20), nullable=True)  # patch|event|sale_marketing|other
    verdict_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    importance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    card: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    flag_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    submit_attempts: Mapped[int] = mapped_column(Integer, default=0)
    analyzed_run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), nullable=True)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # ---- 카드 렌더링·검토·발송 (마일스톤 3) ----
    card_png: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    rendered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    render_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    send_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ToolCall(Base):
    """도구 호출 로그. 실행 상세 화면의 타임라인에 쓴다."""

    __tablename__ = "tool_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), nullable=True, index=True)
    item_gid: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tool: Mapped[str] = mapped_column(String(60))
    input: Mapped[dict[str, Any]] = mapped_column(JSON)
    ok: Mapped[bool] = mapped_column(Boolean)
    output_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LLMCall(Base):
    """LLM 호출 로그 (실패·재시도·예비 전환 포함)."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), nullable=True, index=True)
    item_gid: Mapped[str | None] = mapped_column(String(40), nullable=True)
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(80))
    purpose: Mapped[str] = mapped_column(String(30))  # plan | analyze
    ok: Mapped[bool] = mapped_column(Boolean)
    error_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
