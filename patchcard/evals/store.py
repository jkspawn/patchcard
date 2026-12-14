"""평가 파일 위치와 읽기·쓰기.

eval/dataset.json   공지 목록 (gid, 제목, 링크, 태그) — 커밋한다
eval/labels.json    사람이 붙인 정답 — 커밋한다
eval/cache/*.json   공지 본문 — 게임사 저작물이라 커밋하지 않는다 (.gitignore)
eval/results/*.json 실험 결과 — 커밋한다 (모델 출력 요약만, 본문 없음)
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def eval_dir() -> Path:
    return Path(os.getenv("EVAL_DIR", "eval"))


def _path(*parts: str) -> Path:
    return eval_dir().joinpath(*parts)


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    """임시 파일에 쓴 뒤 바꿔치기한다 (쓰다 끊겨도 파일이 깨지지 않게)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def load_dataset() -> list[dict]:
    return read_json(_path("dataset.json"), [])


def save_dataset(entries: list[dict]) -> None:
    write_json(_path("dataset.json"), entries)


def load_cached(gid: str) -> dict | None:
    return read_json(_path("cache", f"{gid}.json"), None)


def save_cached(gid: str, data: dict) -> None:
    write_json(_path("cache", f"{gid}.json"), data)


def load_labels() -> dict[str, dict]:
    return read_json(_path("labels.json"), {})


def save_label(gid: str, label: dict) -> None:
    labels = load_labels()
    labels[gid] = label
    write_json(_path("labels.json"), dict(sorted(labels.items())))


def results_path(config: str) -> Path:
    return _path("results", f"{config}.json")


def load_results(config: str) -> dict:
    return read_json(results_path(config), {"config": config, "items": {}})


def save_results(config: str, data: dict) -> None:
    write_json(results_path(config), data)
