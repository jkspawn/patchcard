"""디스코드 웹훅 발송 도구 (위험도: external_send).

에이전트에게는 노출하지 않는다. 사람이 발송 확인 화면에서 버튼을 눌렀을 때만 서버가 부른다.
- 승인(approved)되고 이미지가 있는 카드만 보낸다. 이미 보낸 카드는 건너뛴다 (두 번 보내지 않음).
- 카드 문구의 @everyone 같은 멘션이 동작하지 않도록 allowed_mentions를 비운다.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from ..cards.labels import steam_news_url
from ..models import Game, ItemStatus, NewsItem, utcnow
from .base import Tool, ToolError

Channel = Literal["test", "main"]
MAX_CARDS = 10


class SendDiscordInput(BaseModel):
    gids: list[str] = Field(min_length=1, max_length=MAX_CARDS, description="보낼 카드(공지 gid)")
    channel: Channel = Field(description="test=테스트 채널, main=실제 채널")
    header: str = Field(default="", max_length=1900, description="카드 앞에 보낼 요약 메시지")


class SendDiscordOutput(BaseModel):
    sent: list[str]
    skipped: list[str] = Field(description="승인되지 않았거나 이미 보낸 카드")
    failed: dict[str, str]


def mask_webhook(url: str) -> str:
    parts = url.rstrip("/").split("/")
    if len(parts) >= 2 and "webhooks" in parts:
        wid = parts[parts.index("webhooks") + 1] if parts.index("webhooks") + 1 < len(parts) else ""
        return f"discord.com/api/webhooks/{wid[:6]}…/****"
    return "****"


class DiscordSender:
    def __init__(self, http: httpx.Client, session_factory: sessionmaker[Session],
                 webhooks: dict[str, str], *, timeout: float = 20.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.http = http
        self.session_factory = session_factory
        self.webhooks = {k: v for k, v in webhooks.items() if v}
        self.timeout = timeout
        self.sleep = sleep

    def _post(self, url: str, *, payload: dict, png: bytes | None = None, attempts: int = 3) -> None:
        payload = {**payload, "allowed_mentions": {"parse": []}}
        for attempt in range(1, attempts + 1):
            try:
                if png is None:
                    r = self.http.post(url, params={"wait": "true"}, json=payload, timeout=self.timeout)
                else:
                    r = self.http.post(url, params={"wait": "true"}, timeout=self.timeout,
                                       data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                                       files={"files[0]": ("card.png", png, "image/png")})
            except (httpx.TimeoutException, httpx.TransportError) as e:
                if attempt == attempts:
                    raise ToolError("network", f"디스코드 연결 실패: {e}") from e
                self.sleep(2.0 * attempt)
                continue
            if r.status_code == 429:
                try:
                    wait = float(r.json().get("retry_after", 2.0))
                except ValueError:
                    wait = 2.0
                if attempt == attempts:
                    raise ToolError("rate_limited", "디스코드 요청 한도 초과")
                self.sleep(min(wait, 30.0))
                continue
            if r.status_code >= 500 and attempt < attempts:
                self.sleep(2.0 * attempt)
                continue
            if r.status_code in (401, 403, 404):
                raise ToolError("not_found", f"웹훅이 유효하지 않음 ({r.status_code}). URL을 확인하세요.")
            if r.status_code >= 400:
                raise ToolError("http_error", f"디스코드 오류 {r.status_code}: {r.text[:200]}")
            return

    def send(self, inp: SendDiscordInput) -> SendDiscordOutput:
        url = self.webhooks.get(inp.channel)
        if not url:
            raise ToolError("not_configured", f"{inp.channel} 채널 웹훅이 설정되지 않았습니다.")
        with self.session_factory() as s:
            todo, skipped = [], []
            for gid in dict.fromkeys(inp.gids):
                item = s.get(NewsItem, gid)
                if item is None or item.status != ItemStatus.APPROVED or item.card_png is None:
                    skipped.append(gid)
                else:
                    game = s.get(Game, item.appid)
                    todo.append((gid, game.name if game else str(item.appid), item.card["title"],
                                 steam_news_url(item.appid, gid), item.card_png))
        sent: list[str] = []
        failed: dict[str, str] = {}
        if not todo:
            return SendDiscordOutput(sent=sent, skipped=skipped, failed=failed)
        if inp.header:
            self._post(url, payload={"content": inp.header[:1900]})  # 실패하면 카드도 보내지 않는다
        for gid, game_name, title, link, png in todo:
            try:
                self._post(url, payload={"content": f"**{game_name}** · {title}\n원문: <{link}>"[:1900]}, png=png)
            except ToolError as e:
                failed[gid] = e.message
                with self.session_factory() as s:
                    s.get(NewsItem, gid).send_error = e.message
                    s.commit()
                if e.kind in ("not_found", "not_configured"):
                    for rest_gid, *_ in todo[todo.index((gid, game_name, title, link, png)) + 1:]:
                        failed[rest_gid] = "앞선 카드에서 웹훅 오류가 나서 보내지 않음"
                    break
                continue
            with self.session_factory() as s:
                item = s.get(NewsItem, gid)
                item.status = ItemStatus.SENT
                item.sent_at = utcnow()
                item.send_error = None
                s.commit()
            sent.append(gid)
        return SendDiscordOutput(sent=sent, skipped=skipped, failed=failed)

    def tools(self) -> list[Tool]:
        return [Tool(
            "send_discord",
            "승인된 카드를 디스코드 채널로 보낸다. 사람이 발송 확인 버튼을 눌렀을 때만 서버가 호출한다.",
            SendDiscordInput, SendDiscordOutput, self.send, risk="external_send",
        )]
