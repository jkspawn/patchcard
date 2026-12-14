from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def normalize_url(url: str) -> str:
    """Neon·Render가 주는 postgres://, postgresql:// 주소를 psycopg 3 드라이버 주소로 바꾼다."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str) -> Engine:
    url = normalize_url(url)
    if url.startswith("sqlite"):
        path = url.removeprefix("sqlite:///")
        if path and path != ":memory:" and not url.startswith("sqlite://:"):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(url, connect_args={"check_same_thread": False})
    # 무료 Postgres(Neon)는 쉬면 연결을 끊으므로 매번 확인하고, 오래된 연결은 버린다
    # prepare_threshold=None: Neon의 풀링 주소(PgBouncer)를 써도 prepared statement 충돌이 나지 않게 한다
    return create_engine(url, pool_pre_ping=True, pool_recycle=300, pool_size=3, max_overflow=2,
                         connect_args={"prepare_threshold": None})


def ensure_columns(engine: Engine) -> list[str]:
    """모델에 새로 생긴 컬럼을 기존 테이블에 추가한다 (nullable 컬럼만).

    본격적인 마이그레이션 도구 대신 쓰는 최소 장치다. 컬럼 삭제·타입 변경은 하지 않는다.
    """
    from sqlalchemy import inspect, text

    from . import models  # noqa: F401  (테이블 정의를 Base.metadata에 등록)

    added: list[str] = []
    insp = inspect(engine)
    existing_tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                if not col.nullable:
                    raise RuntimeError(f"{table.name}.{col.name}: NOT NULL 컬럼은 자동 추가할 수 없습니다")
                ddl_type = col.type.compile(dialect=engine.dialect)
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl_type}'))
                added.append(f"{table.name}.{col.name}")
    return added
