"""제출용 화면 스크린샷을 자동으로 찍는다.

실제 DB(data/patchcard.db)의 사본으로 로컬 서버를 띄우고, 이번 실행에만 쓰는 임시 비밀번호로 로그인해 주요 화면을 PNG로 저장한다.
사용: uv run python scripts/screenshots.py [출력 폴더, 기본 docs/screenshots]
"""
from __future__ import annotations

import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "screenshots"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="pc-shots-"))
    db = tmp / "patchcard.db"
    shutil.copy(ROOT / "data" / "patchcard.db", db)
    con = sqlite3.connect(db)
    run_id = con.execute("select id from runs order by (status='awaiting_review') desc, id desc limit 1").fetchone()[0]
    card_gid = con.execute("select gid from news_items where card_png is not null and run_id=? order by sent_at is not null desc limit 1",
                           (run_id,)).fetchone()[0]
    con.close()
    eval_gid = __import__("json").loads((ROOT / "eval" / "dataset.json").read_text(encoding="utf-8"))[0]["gid"]

    password = secrets.token_urlsafe(16)  # 이번 로컬 실행에만 쓰는 임시 값
    port = free_port()
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db.as_posix()}", "APP_PASSWORD": password,
           "SESSION_SECRET": secrets.token_hex(16), "REQUIRE_AUTH": "1", "GEMINI_API_KEY": "", "GROQ_API_KEY": "",
           "DISCORD_WEBHOOK_URL": "", "DISCORD_TEST_WEBHOOK_URL": "https://discord.invalid/test", "PYTHONUTF8": "1"}
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "patchcard.main:app", "--port", str(port)],
                           cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                if httpx.get(f"{base}/healthz", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        shots = [
            ("01_login", "/login", False),
            ("02_watchlist", "/watchlist", True),
            ("03_runs", "/runs", True),
            ("04_run_detail_timeline", f"/runs/{run_id}", True),
            ("05_card_review", f"/runs/{run_id}/review", True),
            ("06_publish", f"/runs/{run_id}/publish", True),
            ("07_card_png", f"/cards/{card_gid}.png", True),
            ("08_eval_index", "/eval", True),
            ("09_eval_label", f"/eval/{eval_gid}", True),
        ]
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            logged_in = False
            for name, path, needs_login in shots:
                if needs_login and not logged_in:
                    page.goto(f"{base}/login")
                    page.fill("input[name=password]", password)
                    with page.expect_navigation():
                        page.click("form:has(input[name=password]) button")
                    if "/login" in page.url:
                        raise SystemExit("로그인 실패")
                    logged_in = True
                page.goto(f"{base}{path}")
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(400)
                page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
                print("saved", name, page.url)
            b.close()
    finally:
        srv.terminate()
        srv.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
