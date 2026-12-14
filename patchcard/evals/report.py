"""정답(labels.json)과 실험 결과(results/*.json)를 비교해 eval/REPORT.md를 만든다 (자동 생성 파일)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .runner import CONFIGS
from .store import eval_dir, load_dataset, load_labels, load_results, write_json

VERDICTS = ["patch", "event", "sale_marketing", "other"]


def _prf(tp: int, fp: int, fn: int) -> tuple[float | None, float | None, float | None]:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)
    return p, r, f


def score(config: str, dataset: list[dict], labels: dict[str, dict]) -> dict:
    res = load_results(config)["items"]
    pairs = [(e, labels[e["gid"]], res[e["gid"]]) for e in dataset
             if e["gid"] in labels and res.get(e["gid"], {}).get("ok")]
    m: dict = {"config": config, "n": len(pairs)}
    if not pairs:
        return m
    gold = [l["verdict"] for _, l, _ in pairs]
    pred = [r["verdict"] or "other" for _, _, r in pairs]
    m["accuracy"] = sum(g == p for g, p in zip(gold, pred)) / len(pairs)
    tp = sum(g == "patch" and p == "patch" for g, p in zip(gold, pred))
    fp = sum(g != "patch" and p == "patch" for g, p in zip(gold, pred))
    fn = sum(g == "patch" and p != "patch" for g, p in zip(gold, pred))
    m["patch_precision"], m["patch_recall"], m["patch_f1"] = _prf(tp, fp, fn)
    m["confusion"] = {g: {p: sum(1 for a, b in zip(gold, pred) if a == g and b == p) for p in VERDICTS}
                      for g in VERDICTS}
    m["mistakes"] = [{"gid": e["gid"], "game": e["game"], "title": e["title"], "gold": l["verdict"],
                      "pred": r["verdict"] or "other"} for e, l, r in pairs if l["verdict"] != (r["verdict"] or "other")]

    # 분류: 둘 다 patch인 공지에서 변경 분류 집합 비교 (micro)
    ctp = cfp = cfn = 0
    for _, l, r in pairs:
        if l["verdict"] == "patch" and r["verdict"] == "patch":
            g, p = set(l["categories"]), set(r["categories"])
            ctp, cfp, cfn = ctp + len(g & p), cfp + len(p - g), cfn + len(g - p)
    m["category_precision"], m["category_recall"], m["category_f1"] = _prf(ctp, cfp, cfn)

    imp = [(l["importance"], r["importance"]) for _, l, r in pairs
           if l.get("importance") and r.get("importance") and l["verdict"] == "patch"]
    m["importance_mae"] = sum(abs(a - b) for a, b in imp) / len(imp) if imp else None
    m["importance_n"] = len(imp)

    # 카드는 패치로 판단한 공지만 센다 (수정 전 실행에서는 패치가 아닌 공지에도 카드가 붙은 적이 있음)
    pairs_c = [(e, l, r) for e, l, r in pairs if r["verdict"] == "patch"]
    m["non_patch_cards"] = sum(1 for _, _, r in pairs if r["verdict"] != "patch" and r.get("quotes"))
    quotes = [q for _, _, r in pairs_c for q in r.get("quotes", [])]
    m["quotes"] = len(quotes)
    m["quote_grounded"] = sum(q["found"] for q in quotes) / len(quotes) if quotes else None
    m["cards"] = sum(1 for _, _, r in pairs_c if r.get("quotes"))
    m["cards_with_bad_quote"] = sum(1 for _, _, r in pairs_c if any(not q["found"] for q in r.get("quotes", [])))
    m["status"] = dict(Counter(r["status"] for _, _, r in pairs))
    m["avg_llm_calls"] = sum(r["llm_calls"] for _, _, r in pairs) / len(pairs)
    m["avg_tokens"] = sum(r["input_tokens"] + r["output_tokens"] for _, _, r in pairs) / len(pairs)
    m["avg_seconds"] = sum(r["seconds"] for _, _, r in pairs) / len(pairs)
    m["tool_errors"] = sum(r.get("tool_errors", 0) for _, _, r in pairs)
    m["tool_usage"] = dict(Counter(t for _, _, r in pairs for t in r.get("tool_calls", [])))
    return m


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


def _num(x: float | None, d: int = 1) -> str:
    return "-" if x is None else f"{x:.{d}f}"


def _provenance(dataset: list[dict], labels: dict[str, dict]) -> str:
    ls = [labels[e["gid"]] for e in dataset if e["gid"] in labels]
    drafts = sum(1 for l in ls if l.get("source") == "claude_draft")
    from_draft = [l for l in ls if l.get("source") != "claude_draft" and "draft" in l]
    changed = sum(1 for l in from_draft if l.get("changed_from_draft"))
    verdict_changed = sum(1 for l in from_draft if l["draft"]["verdict"] != l["verdict"])
    own = len(ls) - drafts - len(from_draft)
    list_accept = sum(1 for l in from_draft if l.get("review_mode") == "list_accept")
    text = (f"- 정답 출처: 사람이 직접 {own}건 · Claude 초안을 사람이 검토 {len(from_draft)}건 "
            f"(그중 고침 {changed}건, 판단 자체를 고침 {verdict_changed}건"
            + (f", 공지별로 열지 않고 목록에서 일괄 승인 {list_accept}건" if list_accept else "")
            + f") · 검토 안 된 초안 {drafts}건")
    if drafts or from_draft:
        text += ("\n- 주의: 초안은 Claude가 붙였습니다. 평가 대상 모델(Gemini)과는 다르지만 LLM 정답이라 "
                 "LLM에 유리하게 기울 수 있습니다. 검토 안 된 초안이 남아 있으면 결과는 잠정치입니다.")
    return text


def write_report() -> Path:
    dataset, labels = load_dataset(), load_labels()
    scores = [score(c, dataset, labels) for c in CONFIGS]
    write_json(eval_dir() / "results" / "summary.json", scores)
    gold = Counter(labels[e["gid"]]["verdict"] for e in dataset if e["gid"] in labels)
    lines = [
        "# PatchCard 평가 리포트 (자동 생성)",
        "",
        "`uv run python -m patchcard.evals report`로 만든 파일입니다. 손으로 고치지 마세요. 해석은 `eval/ANALYSIS.md`에 씁니다.",
        "",
        f"- 데이터셋: 공지 {len(dataset)}건 (게임 8개 × 5건, 최근 180일, `eval/dataset.json`)",
        f"- 정답: {sum(1 for e in dataset if e['gid'] in labels)}건 라벨 · "
        + ", ".join(f"{v} {gold.get(v, 0)}" for v in VERDICTS),
        "",
        _provenance(dataset, labels),
        "",
        "## 1. 패치 공지 찾기",
        "",
        "| 설정 | 설명 | n | 4분류 정확도 | 패치 정밀도 | 패치 재현율 | 패치 F1 |",
        "|---|---|---|---|---|---|---|",
    ]
    for m in scores:
        lines.append(f"| `{m['config']}` | {CONFIGS[m['config']].description} | {m['n']} | {_pct(m.get('accuracy'))} | "
                     f"{_pct(m.get('patch_precision'))} | {_pct(m.get('patch_recall'))} | {_pct(m.get('patch_f1'))} |")
    lines += ["", "규칙 기준선은 patch / other 두 가지로만 답하므로 4분류 정확도는 참고용입니다.", "",
              "## 2. 카드 품질 (에이전트)", "",
              "| 설정 | 카드 | 인용 수 | 원문에 있는 인용 | 틀린 인용이 있는 카드 | 패치 아닌데 카드 | 분류 F1 | 중요도 오차(MAE) | 상태 |",
              "|---|---|---|---|---|---|---|---|---|"]
    for m in scores:
        if CONFIGS[m["config"]].kind != "agent" or not m["n"]:
            continue
        lines.append(f"| `{m['config']}` | {m['cards']} | {m['quotes']} | {_pct(m['quote_grounded'])} | "
                     f"{m['cards_with_bad_quote']} | {m['non_patch_cards']} | {_pct(m['category_f1'])} | "
                     f"{_num(m['importance_mae'], 2)} (n={m['importance_n']}) | "
                     + ", ".join(f"{k} {v}" for k, v in sorted(m["status"].items())) + " |")
    lines += ["", "'원문에 있는 인용'은 실행이 끝난 뒤 정규화한 원문과 다시 대조한 값입니다. "
              "인용 검증을 끈 설정에서 이 값이 낮으면 검증 단계가 막아 준 만큼입니다.", "",
              "## 3. 비용 (에이전트, 공지 1건 평균)", "",
              "| 설정 | LLM 호출 | 토큰 | 걸린 시간(초) | 도구 오류 | 도구 사용 |", "|---|---|---|---|---|---|"]
    for m in scores:
        if CONFIGS[m["config"]].kind != "agent" or not m["n"]:
            continue
        usage = ", ".join(f"{k} {v}" for k, v in sorted(m["tool_usage"].items()))
        lines.append(f"| `{m['config']}` | {_num(m['avg_llm_calls'])} | {_num(m['avg_tokens'], 0)} | "
                     f"{_num(m['avg_seconds'])} | {m['tool_errors']} | {usage} |")
    lines += ["", "## 4. 틀린 공지", ""]
    for m in scores:
        if not m.get("mistakes"):
            continue
        lines += [f"### `{m['config']}` ({len(m['mistakes'])}건)", "", "| 게임 | 제목 | 정답 | 예측 |", "|---|---|---|---|"]
        lines += [f"| {x['game']} | {x['title'].replace('|', '/')} | {x['gold']} | {x['pred']} |" for x in m["mistakes"]]
        lines.append("")
    path = eval_dir() / "REPORT.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
