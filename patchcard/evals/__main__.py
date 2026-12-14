"""평가 명령.

uv run python -m patchcard.evals build            # 데이터셋 40건 만들기 (본문은 eval/cache)
uv run python -m patchcard.evals status           # 라벨링·실험 진행 상황
uv run python -m patchcard.evals run <config>     # 실험 실행 (끊기면 다시 실행하면 이어서)
uv run python -m patchcard.evals report           # eval/REPORT.md 만들기
"""
from __future__ import annotations

import sys

import httpx

from ..seed import DEFAULT_WATCHLIST
from ..tools.steam import SteamClient
from .store import load_dataset, load_labels


def _steam() -> SteamClient:
    return SteamClient(httpx.Client(headers={"User-Agent": "PatchCard/0.1 (course project)"},
                                    follow_redirects=True))


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "build":
        from .dataset import build
        entries = build(_steam(), DEFAULT_WATCHLIST)
        print(f"데이터셋 {len(entries)}건 저장 (eval/dataset.json, 본문은 eval/cache/)")
        return 0
    if cmd == "status":
        ds, labels = load_dataset(), load_labels()
        done = sum(1 for e in ds if e["gid"] in labels)
        print(f"데이터셋 {len(ds)}건 · 라벨 {done}건")
        from .runner import CONFIGS
        from .store import load_results
        for name in CONFIGS:
            res = load_results(name)["items"]
            print(f"  {name:12} 결과 {sum(1 for r in res.values() if r.get('ok'))}/{len(ds)}")
        return 0
    if cmd == "run":
        from .runner import CONFIGS, run_config
        if len(argv) < 2 or argv[1] not in CONFIGS:
            print(f"사용법: run <{'|'.join(CONFIGS)}>")
            return 2
        summary = run_config(argv[1])
        print(summary)
        return 0 if summary.get("stopped") is None else 1
    if cmd == "report":
        from .report import write_report
        path = write_report()
        print(f"{path} 작성")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
