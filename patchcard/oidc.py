"""GitHub Actions OIDC 토큰 검증: 공유 비밀 값 없이 '이 저장소의 이 워크플로'가 보낸 요청인지 확인한다.

워크플로가 GitHub에 서명된 JWT를 받아(Authorization: Bearer) 보내면, 서버는 GitHub 공개키(JWKS)로 서명을 검증하고
발급자·대상(aud)·저장소·브랜치·워크플로 파일을 확인한다. 누구도 비밀 값을 붙여 넣을 필요가 없다.
"""
from __future__ import annotations

import time
from collections.abc import Callable

import httpx
import jwt

ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = f"{ISSUER}/.well-known/jwks"
AUDIENCE = "patchcard"
WORKFLOW_FILE = ".github/workflows/weekly-run.yml"


class OIDCError(Exception):
    pass


class GitHubOIDCVerifier:
    def __init__(self, repo: str, *, branch: str = "main", fetch_jwks: Callable[[], dict] | None = None,
                 cache_seconds: int = 3600, now: Callable[[], float] = time.time) -> None:
        self.repo = repo
        self.branch = branch
        self._fetch = fetch_jwks or (lambda: httpx.get(JWKS_URL, timeout=10).raise_for_status().json())
        self.cache_seconds = cache_seconds
        self.now = now
        self._jwks: dict | None = None
        self._fetched_at = 0.0

    def _key(self, kid: str):
        for attempt in range(2):
            if self._jwks is None or attempt == 1 or self.now() - self._fetched_at > self.cache_seconds:
                self._jwks, self._fetched_at = self._fetch(), self.now()
            for k in self._jwks.get("keys", []):
                if k.get("kid") == kid:
                    return jwt.PyJWK(k).key
        raise OIDCError("알 수 없는 서명 키")

    def verify(self, token: str) -> dict:
        if not self.repo:
            raise OIDCError("허용 저장소(GITHUB_OIDC_REPO)가 설정되지 않음")
        try:
            kid = jwt.get_unverified_header(token).get("kid", "")
            claims = jwt.decode(token, self._key(kid), algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER,
                                options={"require": ["exp", "iat", "iss", "aud", "repository", "ref"]})
        except jwt.PyJWTError as e:
            raise OIDCError(f"토큰 검증 실패: {e}") from e
        if claims.get("repository") != self.repo:
            raise OIDCError("허용되지 않은 저장소")
        if claims.get("ref") != f"refs/heads/{self.branch}":
            raise OIDCError("허용되지 않은 브랜치")
        wf = claims.get("workflow_ref", "")
        if not wf.startswith(f"{self.repo}/{WORKFLOW_FILE}@"):
            raise OIDCError("허용되지 않은 워크플로")
        return claims
