VERDICT_LABELS = {"patch": "패치", "event": "이벤트", "sale_marketing": "홍보·할인", "other": "기타"}
CATEGORY_LABELS = {"balance": "밸런스", "content": "콘텐츠", "bm_shop": "BM·상점",
                   "system_qol": "시스템·QoL", "bugfix": "버그 수정", "other": "기타"}


def steam_news_url(appid: int, gid: str) -> str:
    """사람이 열기 좋은 Steam 공지 주소 (API가 주는 akamai 주소 대신)."""
    return f"https://store.steampowered.com/news/app/{appid}/view/{gid}"
