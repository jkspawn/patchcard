import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from patchcard.oidc import AUDIENCE, ISSUER, GitHubOIDCVerifier, OIDCError
from patchcard.web import create_app
from tests.fakerender import FakeRenderer
from tests.fakesteam import FakeSteam

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
REPO = "jkspawn/patchcard"


def jwks(key=KEY, kid="k1"):
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {"keys": [{**jwk, "kid": kid, "alg": "RS256", "use": "sig"}]}


def token(key=KEY, kid="k1", **over):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 300, "repository": REPO,
              "ref": "refs/heads/main", "workflow_ref": f"{REPO}/.github/workflows/weekly-run.yml@refs/heads/main"}
    claims.update(over)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


def verifier():
    return GitHubOIDCVerifier(REPO, fetch_jwks=lambda: jwks())


def test_valid_token():
    assert verifier().verify(token())["repository"] == REPO


@pytest.mark.parametrize("bad", [
    {"repository": "evil/patchcard"},
    {"ref": "refs/heads/feature"},
    {"workflow_ref": f"{REPO}/.github/workflows/ci.yml@refs/heads/main"},
    {"aud": "someone-else"},
    {"iss": "https://example.test"},
    {"exp": int(time.time()) - 10},
])
def test_rejects_wrong_claims(bad):
    with pytest.raises(OIDCError):
        verifier().verify(token(**bad))


def test_rejects_forged_signature_and_unknown_key():
    with pytest.raises(OIDCError):
        verifier().verify(token(key=OTHER))  # 같은 kid로 다른 키 서명
    with pytest.raises(OIDCError):
        verifier().verify(token(kid="nope"))
    with pytest.raises(OIDCError):
        GitHubOIDCVerifier("", fetch_jwks=lambda: jwks()).verify(token())


def test_refetches_jwks_on_key_rotation():
    calls = []
    sets = [jwks(OTHER, "old"), jwks(KEY, "k1")]
    v = GitHubOIDCVerifier(REPO, fetch_jwks=lambda: (calls.append(1), sets[min(len(calls) - 1, 1)])[1])
    assert v.verify(token())  # 첫 JWKS에 없으면 한 번 더 받아 온다
    assert len(calls) == 2


def make(tmp_path):
    from patchcard.config import settings
    object.__setattr__(settings, "github_oidc_repo", REPO)
    app = create_app(database_url=f"sqlite:///{tmp_path / 't.db'}", http_client=FakeSteam().client(),
                     sleep=lambda s: None, providers=[], run_executor=lambda fn: None,
                     renderer=FakeRenderer(), webhooks={}, auth_password="pw", oidc_verifier=verifier())
    return TestClient(app)


def test_api_runs_accepts_oidc_without_any_secret(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/runs", json={"goal": "x"}, headers={"Authorization": f"Bearer {token()}"})
    assert r.status_code == 202 and r.json()["run_id"] == 1
    assert c.post("/api/runs", json={}, headers={"Authorization": f"Bearer {token(repository='a/b')}"}).status_code == 403
    assert c.post("/api/runs", json={}).status_code == 403
    assert c.post("/api/runs", json={}, headers={"X-Cron-Token": "guess"}).status_code == 403  # CRON_TOKEN 미설정
