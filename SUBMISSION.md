# Main Quest 5 제출 자료 — PatchCard

경쟁작 게임의 Steam 공식 공지를 모아 **진짜 패치만 골라 카드뉴스로 만들고**, 사람이 승인하면 디스코드로 보내는 에이전틱 워크플로 서비스.

| 항목 | 링크 |
|---|---|
| GitHub 저장소 | https://github.com/jkspawn/patchcard |
| 배포 주소 | https://patchcard.onrender.com (비밀번호 로그인, 무료 인스턴스라 첫 접속에 최대 1분 걸림) |
| PRD | [PRD.md](PRD.md) (v0.3, §14 구현 결과) |
| 평가 보고서 | [eval/REPORT.md](eval/REPORT.md), [eval/ANALYSIS.md](eval/ANALYSIS.md) |
| 배포 안내 | [DEPLOY.md](DEPLOY.md) |
| 스크린샷 | [docs/screenshots/](docs/screenshots/) (로컬 화면은 `uv run python scripts/screenshots.py`로 다시 찍을 수 있음) |

---

## 과제 조건별 근거

| 조건 | 구현 | 코드·자료 | 스크린샷 |
|---|---|---|---|
| PRD | 문제, 사용자, 워크플로, 도구, HITL, 평가, 위험, 구현 결과 | `PRD.md` | — |
| 도구 2개 이상 + 입출력 스키마 + 실패 규칙 | 7개 도구: `steam_search_app`, `steam_fetch_news`, `read_item_text`, `fetch_url`, `verify_quotes`, `submit_analysis`, `send_discord`. 모두 pydantic 입력/출력 모델과 실패 종류(`not_allowed`, `invalid_input`, `rate_limited` 등), 재시도 여부를 가짐 | `patchcard/tools/` (`base.py`의 `Tool`·`ToolRunner`) | 04 (타임라인의 `not_allowed`, `invalid_input` 실패 기록) |
| 위험한 도구: 최소 권한 + 확인 | `fetch_url`은 Steam·게임 공식 도메인만 허용. `send_discord`는 사람만 호출(에이전트 도구 목록에 없음), 승인된 카드만 보내고, 테스트 채널이 기본 선택이며, 확인 체크 없이는 보내지 않고, 멘션은 막음. 의심 표시(flagged) 카드는 승인할 때 한 번 더 확인 | `tools/analysis.py`, `tools/discord.py`, `web.py` 발송 경로 | 05 (승인/반려), 06 (발송 확인) |
| 에이전트 루프 | 계획(planner) → 공지별 분석 루프(도구 호출 → 결과 확인 → 다음 행동) → 인용 검증 → 제출. 호출 상한, 하루 한도 처리 | `patchcard/agent/` | 04 (LLM·도구 호출 타임라인) |
| 재개 가능한 상태 | 공지마다 상태(`fetched → cleaned → verified/flagged/skipped → approved/rejected → sent`)를 DB에 저장. 한도에 걸리면 `partial`로 멈추고 다음 실행에서 이어감 | `agent/pipeline.py`, `models.py` | 04 (16:16 한도 초과 → 17:01 이어하기) |
| 평가 | 실제 공지 40건 정답 라벨, 5개 구성 비교(규칙 2 + 에이전트 3). 현재 에이전트 패치 판단 100%, 인용 검증을 끄면 원문에 없는 인용이 카드에 들어감 | `patchcard/evals/`, `eval/` | 08, 09 |
| 배포 | Render 무료(Docker) + Render Postgres, GitHub Actions CI(테스트 + Postgres + Docker 빌드·한글 렌더 확인), 매주 월요일 09:00 KST 정기 실행(GitHub OIDC 인증) | `Dockerfile`, `render.yaml`, `.github/workflows/` | 10, 11, 12, 13 |

## 스크린샷 목록

| 파일 | 내용 |
|---|---|
| `01_login.png` | 로그인 화면 |
| `02_watchlist.png` | 워치리스트 (라이브 서비스 게임 8종) |
| `03_runs.png` | 실행 목록과 새 실행 |
| `04_run_detail_timeline.png` | 실행 상세: 공지별 판단·카드와 LLM/도구 호출 타임라인 (실패·재시도·이어하기 포함) |
| `05_card_review.png` | 카드 검토: 근거 인용과 함께 문구 수정, 승인/반려 |
| `06_publish.png` | 발송 확인 화면 |
| `07_card_png.png` | 생성된 카드 PNG (1080×1350) |
| `08_eval_index.png` | 평가 데이터셋 목록 |
| `09_eval_label.png` | 정답 라벨 화면 |
| `10_live_login.png` | 배포된 서비스 (로그인으로 보호됨) |
| `11_github_ci.png` | GitHub Actions CI 성공 |
| `12_github_weekly_run.png` | 정기 실행 워크플로 성공 |
| `13_render_live.jpg` | Render 서비스 Live |

## 비용
전부 무료: Gemini API 무료 티어(`gemini-3.5-flash-lite`), Render 무료 웹 서비스·Postgres, GitHub Actions, Discord 웹훅.
