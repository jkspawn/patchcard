"""비밀번호 하나로 지키는 간단한 인증.

- APP_PASSWORD가 있으면 /login 에서 로그인해야 화면을 쓸 수 있다.
- 세션은 HMAC으로 서명한 쿠키 (HttpOnly, SameSite=Lax, https면 Secure). 7일 뒤 만료.
  비밀번호를 바꾸면 기존 쿠키는 모두 무효가 된다 (서명 키에 비밀번호가 섞여 있음).
- 로그인 실패가 IP당 10분에 5번을 넘으면 10분 동안 막는다.
- 예외 경로: /login, /healthz, /api/runs (cron 토큰으로 따로 보호)
"""
from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

COOKIE = "pc_session"
MAX_AGE = 7 * 24 * 3600
PUBLIC_PATHS = {"/login", "/healthz", "/api/runs"}
MAX_FAILURES = 5
WINDOW = 600


class Auth:
    def __init__(self, password: str, secret: str = "", *, now: Callable[[], float] = time.time) -> None:
        self.password = password
        self.enabled = bool(password)
        self._key = hashlib.sha256(f"{secret}\x00{password}".encode()).digest()
        self.now = now
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    # --- 토큰
    def issue(self) -> str:
        ts = str(int(self.now()))
        return f"{ts}.{self._sign(ts)}"

    def _sign(self, ts: str) -> str:
        return hmac.new(self._key, ts.encode(), hashlib.sha256).hexdigest()

    def valid(self, token: str | None) -> bool:
        if not self.enabled:
            return True
        if not token or "." not in token:
            return False
        ts, sig = token.split(".", 1)
        if not ts.isdigit() or not hmac.compare_digest(sig, self._sign(ts)):
            return False
        return 0 <= self.now() - int(ts) <= MAX_AGE

    # --- 로그인 시도
    def blocked(self, ip: str) -> bool:
        q = self._failures[ip]
        while q and self.now() - q[0] > WINDOW:
            q.popleft()
        return len(q) >= MAX_FAILURES

    def check_password(self, ip: str, given: str) -> bool:
        if self.blocked(ip):
            return False
        ok = hmac.compare_digest(given.encode(), self.password.encode())
        if ok:
            self._failures.pop(ip, None)
        else:
            self._failures[ip].append(self.now())
        return ok


def client_ip(request: Request) -> str:
    """로그인 잠금에 쓰는 IP. X-Forwarded-For의 맨 앞 값은 클라이언트가 마음대로 넣을 수 있으므로,
    배포 환경의 프록시가 덧붙인 맨 뒤 값을 쓴다."""
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[-1].strip()
    return request.client.host if request.client else "?"


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"


def set_session_cookie(response: Response, auth: Auth, request: Request) -> None:
    response.set_cookie(COOKIE, auth.issue(), max_age=MAX_AGE, httponly=True, samesite="lax",
                        secure=is_https(request), path="/")


class AuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, auth: Auth) -> None:
        super().__init__(app)
        self.auth = auth

    async def dispatch(self, request: Request,
                       call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if (not self.auth.enabled or request.url.path in PUBLIC_PATHS
                or self.auth.valid(request.cookies.get(COOKIE))):
            return await call_next(request)
        if request.headers.get("hx-request"):
            # HTMX 요청은 리다이렉트 대신 HX-Redirect로 화면 전체를 로그인으로 보낸다
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        if request.method == "GET":
            nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?next={nxt}", status_code=303)
        return Response("로그인이 필요합니다.", status_code=401)
