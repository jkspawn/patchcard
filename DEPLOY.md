# 배포 가이드 (무료)

| 역할 | 서비스 | 무료 조건 (작성 시점, 바뀔 수 있음) |
|---|---|---|
| 웹 서버 (FastAPI + Chromium) | **Render** 무료 웹 서비스, Docker | 15분 동안 요청이 없으면 잠듦 → 다음 요청 때 깨어나는 데 1분 안팎 |
| DB | **Neon** 무료 Postgres | 저장 공간 0.5GB (카드 PNG 1장 ≈ 130KB) |
| 매주 월요일 09:00 정기 실행 | **GitHub Actions** cron | 공개 저장소는 무료 |
| LLM | Gemini 무료 티어 | 하루 500회 (정기 실행 1회 ≈ 30~60회) |

구성 파일: [`Dockerfile`](Dockerfile), [`render.yaml`](render.yaml), [`.github/workflows/weekly-run.yml`](.github/workflows/weekly-run.yml), [`.github/workflows/ci.yml`](.github/workflows/ci.yml)

## 0. 준비: 비밀 값 만들기
로컬에서 두 번 실행해 하나는 `APP_PASSWORD`, 하나는 `CRON_TOKEN`으로 쓴다. 어디에도 커밋하지 않는다.
```
uv run python -c "import secrets; print(secrets.token_urlsafe(24))"
```

## 1. GitHub에 올리기
저장소를 만들고 푸시한다. 푸시하면 `ci` 워크플로가 테스트(실제 Postgres 포함)와 Docker 이미지 빌드·기동·한글 카드 렌더링을 확인한다.
**ci가 초록색인지 먼저 확인**하고 다음 단계로 간다.

## 2. Neon에서 DB 만들기
1. neon.tech 가입 → New project. 지역은 Render와 가까운 **AWS Asia Pacific (Singapore)**.
2. Connection string을 복사한다 (`postgresql://...?sslmode=require`). 그대로 `DATABASE_URL`에 넣으면 된다.
   앱이 `postgresql+psycopg://`로 바꿔 쓴다. 테이블은 서버가 처음 뜰 때 자동으로 만든다.

## 3. Render에 배포
1. render.com 가입 → **New → Blueprint** → 1단계의 저장소 선택. `render.yaml`을 읽어 `patchcard` 서비스를 만든다.
2. 값 입력 화면에서 채운다:
   - `DATABASE_URL`: 2단계 주소
   - `APP_PASSWORD`: 0단계 값 (화면 로그인 비밀번호)
   - `CRON_TOKEN`: 0단계의 다른 값
   - `GEMINI_API_KEY`: 로컬 `.env`와 같은 키
   - `DISCORD_TEST_WEBHOOK_URL` / `DISCORD_WEBHOOK_URL`: 필요한 것만
   - `SESSION_SECRET`은 Render가 자동 생성, `REQUIRE_AUTH=1`은 이미 들어 있다.
     **`APP_PASSWORD`를 비우면 서버가 일부러 뜨지 않는다** (인증 없이 공개되는 사고 방지).
3. 첫 빌드는 Playwright 이미지라 5~10분 걸린다. 끝나면 `https://<서비스이름>.onrender.com/healthz`가 `{"ok":true}`.
4. 주소로 들어가 로그인 → 워치리스트 8개 게임이 보이면 성공 (시작할 때 시드가 자동으로 들어간다).

## 4. 매주 정기 실행 연결
1. GitHub 저장소 → Settings → Secrets and variables → Actions → New repository secret:
   - `PATCHCARD_URL` = `https://<서비스이름>.onrender.com` (끝에 / 없이)
   - `CRON_TOKEN` = 3단계와 같은 값
2. Actions 탭 → `weekly-run` → **Run workflow**로 한 번 수동 실행해 본다.
   서비스를 깨운 뒤 `/api/runs`를 부르고, 응답 202 + `run_id`가 나오면 성공.
3. 이후 매주 월요일 00:00 UTC(= 09:00 KST)에 자동 실행된다. GitHub 예약 실행은 몇 분~수십 분 늦을 수 있다.
4. 실행은 **검토 대기**에서 멈춘다. 디스코드 발송은 사람이 검토 화면에서 승인하고 발송 확인을 눌러야만 일어난다.

## 알아둘 점
- **잠듦**: 무료 인스턴스는 15분 동안 요청이 없으면 잠든다. 실행 중(분석은 몇 분)에는 내부 작업만 돌기 때문에,
  드물게 실행 도중 잠들어 멈출 수 있다. 이 경우 실행 화면의 **이어서 실행**으로 재개한다 (체크포인트에서 이어짐).
- **파일은 사라진다**: 컨테이너 디스크는 재배포마다 초기화된다. 데이터는 모두 Neon에 있으므로 문제없지만,
  서버의 평가 탭에서 정답을 고치면 사라진다. 평가 라벨링은 로컬에서 하고 커밋한다.
  (서버 이미지에는 공지 본문 캐시가 없어 평가 탭 본문이 비어 보인다.)
- **로그인 잠금**: IP당 10분에 5번 실패하면 10분 잠긴다. Render 프록시가 붙인 IP를 쓴다.
- **비용 0원 유지**: Render 서비스 플랜이 `free`인지, Neon 프로젝트가 Free plan인지 확인한다.
