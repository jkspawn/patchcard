# PatchCard

경쟁작 업데이트·패치노트를 모아 카드뉴스로 만들어 주는 에이전트입니다. 기획 문서는 [PRD.md](PRD.md)에 있습니다.

## 현재 상태: 마일스톤 1
- Steam 도구 2종: `steam_search_app`, `steam_fetch_news` (API 키 필요 없음)
- 도구 공통 처리: 입력 검증, 실패 분류, 지수 백오프 재시도, 호출 로그 (`patchcard/tools/base.py`)
- 공지 본문 정제(BBCode·HTML·이미지 제거)와 긴 글 나누기 (`patchcard/tools/cleaner.py`)
- DB 모델: 게임, 우리 게임 프로필, 실행, 공지, 도구 호출 로그
- 워치리스트 화면: 검색 → 사람이 후보 선택(H1) → 추가/제거, 게임별 최근 7일 공지 수집

## 실행
```powershell
uv sync
uv run python -m patchcard.seed      # 기본 워치리스트 8종 + 가상 프로필
uv run uvicorn patchcard.main:app --reload
```
브라우저에서 http://localhost:8000 을 엽니다.

## 테스트
```powershell
uv run pytest -q
```
테스트는 가짜 Steam 서버(`tests/fakesteam.py`)를 써서 네트워크 없이 돌아갑니다.

## 설정
`.env.example`을 `.env`로 복사해 고칩니다. 배포 때는 `DATABASE_URL`을 Neon Postgres로 바꿉니다 (Postgres 드라이버는 배포 마일스톤에서 추가).
