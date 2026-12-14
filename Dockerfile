# Playwright 공식 이미지: Chromium과 필요한 시스템 라이브러리가 들어 있다.
# 태그의 버전은 uv.lock의 playwright 버전(1.66.0)과 맞춰야 한다.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# 카드의 한글 글꼴 (card.html의 "Noto Sans CJK KR"). 리눅스 컨테이너에는 맑은 고딕이 없다.
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 의존성 먼저 (코드만 바뀌면 이 층은 캐시를 쓴다)
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project --python python3

COPY patchcard ./patchcard
COPY eval ./eval
RUN uv sync --frozen --no-dev --python python3

# root로 돌리지 않는다
RUN useradd --create-home app && chown -R app /app
USER app

EXPOSE 8000
# 시작할 때마다 테이블 생성·컬럼 추가·워치리스트 시드(멱등) 후 서버를 띄운다.
# --proxy-headers: Render 프록시 뒤에서 https 여부와 클라이언트 IP를 읽는다.
CMD ["sh", "-c", "python -m patchcard.seed && exec uvicorn patchcard.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
