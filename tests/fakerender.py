import struct
import zlib


def tiny_png(w: int = 1080, h: int = 1350) -> bytes:
    """크기 정보만 맞는 작은 PNG (1행만 실제 데이터)."""
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00" * (w + 1))) + chunk(b"IEND", b"")


class FakeRenderer:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.htmls: list[str] = []

    def render(self, htmls: list[str]) -> list[bytes]:
        if self.fail:
            raise RuntimeError("browser missing")
        self.htmls.extend(htmls)
        return [tiny_png() for _ in htmls]
