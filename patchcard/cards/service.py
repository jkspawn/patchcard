"""카드 렌더링·검토·발송 상태 처리."""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session, sessionmaker

from ..models import Game, GameProfile, ItemStatus, NewsItem, utcnow
from .render import CardRenderer, card_html

REVIEWABLE = {ItemStatus.VERIFIED, ItemStatus.FLAGGED, ItemStatus.RENDERED}


def render_items(session_factory: sessionmaker[Session], renderer: CardRenderer,
                 gids: Iterable[str]) -> dict[str, str | None]:
    """공지들의 카드를 렌더링해 저장한다. 결과: gid → 오류 메시지(성공이면 None)."""
    gids = list(gids)
    if not gids:
        return {}
    with session_factory() as s:
        profile = s.get(GameProfile, 1)
        htmls = []
        for gid in gids:
            item = s.get(NewsItem, gid)
            htmls.append(card_html(item, s.get(Game, item.appid), profile))
    try:
        pngs = renderer.render(htmls)
        errors: dict[str, str | None] = {gid: None for gid in gids}
    except Exception as e:  # 브라우저 실행 실패 등: 공지마다 오류를 남기고 다음 단계로 간다
        pngs = []
        errors = {gid: f"{type(e).__name__}: {e}"[:500] for gid in gids}
    with session_factory() as s:
        for i, gid in enumerate(gids):
            item = s.get(NewsItem, gid)
            if errors[gid] is None:
                item.card_png = pngs[i]
                item.rendered_at = utcnow()
                item.render_error = None
            else:
                item.render_error = errors[gid]
        s.commit()
    return errors


class ReviewError(Exception):
    pass


def _limit(text: str, n: int, what: str) -> str:
    text = text.strip()
    if not text:
        raise ReviewError(f"{what}을(를) 비울 수 없습니다.")
    if len(text) > n:
        raise ReviewError(f"{what}은(는) {n}자 이내여야 합니다 (지금 {len(text)}자).")
    return text


def edit_card(session: Session, gid: str, *, title: str, lines: list[str], implication: str,
              importance: int) -> NewsItem:
    """사람이 카드 문구를 고친다. 근거 인용(quote)은 바꿀 수 없고, 요약 줄 수도 그대로다."""
    item = session.get(NewsItem, gid)
    if item is None or not item.card:
        raise ReviewError("카드가 없는 공지입니다.")
    if item.status in (ItemStatus.SENT, ItemStatus.APPROVED):
        raise ReviewError("승인했거나 발송한 카드는 고칠 수 없습니다. 먼저 승인을 취소하세요.")
    summary = [dict(line) for line in item.card["summary"]]
    if len(lines) != len(summary):
        raise ReviewError("요약 줄 수가 맞지 않습니다.")
    for i, text in enumerate(lines):
        summary[i]["text"] = _limit(text, 120, f"요약 {i + 1}번째 줄")
    if not 1 <= importance <= 5:
        raise ReviewError("중요도는 1~5입니다.")
    item.card = {"title": _limit(title, 40, "제목"), "summary": summary,
                 "implication": _limit(implication, 200, "시사점")}
    item.importance = importance
    item.card_png = None  # 다시 렌더링해야 한다
    item.rendered_at = None
    session.commit()
    return item


def approve(session: Session, gid: str, *, confirmed_flagged: bool, note: str = "") -> NewsItem:
    item = session.get(NewsItem, gid)
    if item is None or not item.card:
        raise ReviewError("카드가 없는 공지입니다.")
    if item.status not in REVIEWABLE:
        raise ReviewError(f"지금 상태({item.status})에서는 승인할 수 없습니다.")
    if item.status == ItemStatus.FLAGGED and not confirmed_flagged:
        raise ReviewError("검증 실패 카드입니다. 원문과 근거를 직접 확인했다고 체크해야 승인할 수 있습니다.")
    if item.card_png is None:
        raise ReviewError("카드 이미지가 아직 없습니다. 먼저 렌더링하세요.")
    item.status = ItemStatus.APPROVED
    item.review_note = note.strip() or None
    item.reviewed_at = utcnow()
    session.commit()
    return item


def reject(session: Session, gid: str, *, note: str = "") -> NewsItem:
    item = session.get(NewsItem, gid)
    if item is None or item.status == ItemStatus.SENT:
        raise ReviewError("반려할 수 없는 공지입니다.")
    item.status = ItemStatus.REJECTED
    item.review_note = note.strip() or None
    item.reviewed_at = utcnow()
    session.commit()
    return item


def reopen(session: Session, gid: str) -> NewsItem:
    """승인·반려를 취소하고 검토 대기로 돌린다. 발송한 카드는 되돌릴 수 없다."""
    item = session.get(NewsItem, gid)
    if item is None or item.status not in (ItemStatus.APPROVED, ItemStatus.REJECTED):
        raise ReviewError("승인 또는 반려한 카드만 되돌릴 수 있습니다.")
    if not item.card:
        item.status = ItemStatus.JUDGED
    else:
        item.status = ItemStatus.FLAGGED if item.flag_reason else ItemStatus.VERIFIED
    item.reviewed_at = None
    session.commit()
    return item
