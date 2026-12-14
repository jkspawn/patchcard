"""Steam 공지 본문 정제: BBCode·HTML·이미지 자리표시를 걷어내 LLM이 읽을 텍스트로 만든다."""
from __future__ import annotations

import html
import re

_FLAGS = re.IGNORECASE | re.DOTALL

# 통째로 지울 블록 (이미지, 영상, 링크 카드)
_DROP_BLOCKS = [
    re.compile(r"\[img[^\]]*\].*?\[/img\]", _FLAGS),
    re.compile(r"\[img[^\]]*\]", re.IGNORECASE),
    re.compile(r"\[previewyoutube[^\]]*\].*?\[/previewyoutube\]", _FLAGS),
    re.compile(r"\[video[^\]]*\].*?\[/video\]", _FLAGS),
    re.compile(r"\[dynamiclink[^\]]*\].*?\[/dynamiclink\]", _FLAGS),
    re.compile(r"\{STEAM_[A-Z_]+\}/\S+"),
]
_HEADING = re.compile(r"\[h([1-6])[^\]]*\](.*?)\[/h\1\]", _FLAGS)
_URL = re.compile(r"\[url=[^\]]*\](.*?)\[/url\]", _FLAGS)
_URL_BARE = re.compile(r"\[url\](.*?)\[/url\]", _FLAGS)
_REPLACE = [
    (re.compile(r"\[\*\]", re.IGNORECASE), "\n- "),
    (re.compile(r"\[/\*\]", re.IGNORECASE), ""),
    (re.compile(r"\[/p\]|\[br\]|\[/?(?:list|olist|hr|tr|table)[^\]]*\]", re.IGNORECASE), "\n"),
    (re.compile(r"\[/?t[dh][^\]]*\]", re.IGNORECASE), " | "),
]
# 알려진 서식 태그만 지운다. "[Hero] 변경" 같은 본문 속 대괄호는 남겨야 한다.
_INLINE_TAGS = re.compile(
    r"\[/?(?:p|b|i|u|s|strike|spoiler|quote|code|noparse|c|center|left|right|color|size|"
    r"emoticon|expand|olist|list|th|td|tr|table)(?:[ =][^\]]*)?\]",
    re.IGNORECASE,
)
_HTML_BREAK = re.compile(r"<br\s*/?>|</p>|</li>|</h[1-6]>", re.IGNORECASE)
_HTML_LI = re.compile(r"<li[^>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")


def clean_steam_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    for pat in _DROP_BLOCKS:
        text = pat.sub("", text)
    text = _HEADING.sub(lambda m: f"\n\n{'#' * int(m.group(1))} {m.group(2).strip()}\n", text)
    text = _URL.sub(r"\1", text)
    text = _URL_BARE.sub(r"\1", text)
    for pat, repl in _REPLACE:
        text = pat.sub(repl, text)
    text = _INLINE_TAGS.sub("", text)
    if _HTML_TAG.search(text):
        text = _HTML_LI.sub("\n- ", text)
        text = _HTML_BREAK.sub("\n", text)
        text = _HTML_TAG.sub("", text)
    text = html.unescape(text)

    lines = [ln.strip() for ln in text.split("\n")]
    lines = [ln for ln in lines if ln not in ("-", "|")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunk_text(text: str, max_chars: int = 6000) -> list[str]:
    """긴 패치노트를 문단 경계로 나눈다. 한 문단이 너무 길면 줄, 그다음 글자 단위로 자른다."""
    if len(text) <= max_chars:
        return [text] if text else []
    chunks: list[str] = []
    buf = ""

    def flush() -> None:
        nonlocal buf
        if buf:
            chunks.append(buf)
            buf = ""

    for piece in _pieces(text, max_chars):
        sep = "\n\n" if buf else ""
        if len(buf) + len(sep) + len(piece) <= max_chars:
            buf += sep + piece
        else:
            flush()
            buf = piece
    flush()
    return chunks


def _pieces(text: str, max_chars: int) -> list[str]:
    out: list[str] = []
    for para in text.split("\n\n"):
        if len(para) <= max_chars:
            out.append(para)
            continue
        line_buf = ""
        for line in para.split("\n"):
            while len(line) > max_chars:
                if line_buf:
                    out.append(line_buf)
                    line_buf = ""
                out.append(line[:max_chars])
                line = line[max_chars:]
            if len(line_buf) + len(line) + 1 <= max_chars:
                line_buf = f"{line_buf}\n{line}" if line_buf else line
            else:
                out.append(line_buf)
                line_buf = line
        if line_buf:
            out.append(line_buf)
    return out
