# PatchCard

경쟁작 업데이트·패치노트를 모아 카드뉴스로 만들어 주는 에이전트입니다. 기획 문서는 [PRD.md](PRD.md)에 있습니다.

## 마일스톤 1 (완료)
- Steam 도구 2종: `steam_search_app`, `steam_fetch_news` (API 키 필요 없음)
- 도구 공통 처리: 입력 검증, 실패 분류, 지수 백오프 재시도, 호출 로그 (`patchcard/tools/base.py`)
- 공지 본문 정제(BBCode·HTML·이미지 제거)와 긴 글 나누기 (`patchcard/tools/cleaner.py`)
- DB 모델: 게임, 우리 게임 프로필, 실행, 공지, 도구 호출 로그
- 워치리스트 화면: 검색 → 사람이 후보 선택(H1) → 추가/제거, 게임별 최근 7일 공지 수집

## 마일스톤 2 (완료): 에이전트 루프
- LLM 어댑터: Gemini generateContent(기본), OpenAI 호환 Groq(예비). 재시도 → 예비 전환 → 실행당 호출 상한 → 호출 로그 (`patchcard/llm/`)
- 계획: 목표 → 대상 게임·기간·초점 (`make_plan` 강제 호출, 실패하면 기본 계획)
- 공지 1건 분석 루프 (`patchcard/agent/item_agent.py`): LLM이 도구를 골라 부르고 결과를 보고 다음 행동을 정한다
  - 도구: `read_item_text`, `fetch_url`(허용 도메인만, 리다이렉트도 검사), `verify_quotes`, `submit_analysis`
  - 제출할 때 근거 인용을 코드가 원문과 대조한다. 실패하면 다시 쓰기 2번, 그래도 실패하면 `flagged`
  - 텍스트로만 답하면 2번 재촉, 6단계 안에 제출 못 하면 `flagged`
- 실행 파이프라인 (`patchcard/agent/pipeline.py`): planned → collecting → analyzing → awaiting_review
  - 게임 단위·공지 단위 체크포인트. LLM 상한이나 장애면 `partial`, 화면의 "이어서 실행"으로 남은 것부터 다시 한다
- 화면: 실행 목록, 실행 상세(계획, 분석 결과, LLM·도구 타임라인, 2초마다 자동 갱신)
- `POST /api/runs`: cron용. `X-Cron-Token` 헤더가 `CRON_TOKEN`과 같아야 한다

## 실행
```powershell
uv sync
uv run python -m patchcard.seed      # 기본 워치리스트 8종 + 가상 프로필
uv run uvicorn patchcard.main:app --reload
```
브라우저에서 http://localhost:8000 을 엽니다. 에이전트를 돌리려면 `.env`에 `GEMINI_API_KEY`를 넣고 서버를 다시 시작하세요.

DB 구조가 바뀌면 개발용 DB(`data/patchcard.db`)를 지우고 seed를 다시 실행합니다. (마이그레이션 도구는 배포 마일스톤에서 검토)

## 테스트
```powershell
uv run pytest -q
```
테스트는 가짜 Steam 서버(`tests/fakesteam.py`)와 가짜 LLM(`tests/fakellm.py`)을 써서 네트워크와 API 키 없이 돌아갑니다.

## 설정
`.env.example`을 `.env`로 복사해 고칩니다. 배포 때는 `DATABASE_URL`을 Neon Postgres로 바꿉니다 (Postgres 드라이버는 배포 마일스톤에서 추가).
