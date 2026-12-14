"""라벨링 화면 (/eval). 모델의 판단은 보여 주지 않는다 (정답이 모델 쪽으로 끌려가지 않게)."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from ..models import utcnow
from ..tools.cleaner import clean_steam_text
from .store import load_cached, load_dataset, load_labels, save_label

VERDICTS = ["patch", "event", "sale_marketing", "other"]
CATEGORIES = ["balance", "content", "bm_shop", "system_qol", "bugfix", "other"]


class LabelError(Exception):
    pass


def reviewed(label: dict | None) -> bool:
    """사람이 확인한 정답인지. Claude가 먼저 채운 초안(source=claude_draft)은 아직 아니다."""
    return bool(label) and label.get("source", "human") != "claude_draft"


def review_label(new: dict, old: dict | None) -> dict:
    """사람이 저장한 정답. 초안이 있었으면 고쳤는지와 원래 초안을 남긴다 (리포트에 쓴다)."""
    new = dict(new, source="human")
    if old and old.get("source") == "claude_draft":
        keys = ("verdict", "categories", "importance")
        draft = {k: old.get(k) for k in keys}
        new["draft"] = draft
        new["changed_from_draft"] = any(
            (sorted(new[k]) if k == "categories" else new[k]) != (sorted(draft[k] or []) if k == "categories" else draft[k])
            for k in keys)
    elif old and "draft" in old:  # 이미 검토한 것을 다시 고친 경우: 처음 초안 정보를 유지
        new["draft"] = old["draft"]
        new["changed_from_draft"] = any(
            (sorted(new[k]) if k == "categories" else new[k]) != (sorted(old["draft"][k] or []) if k == "categories" else old["draft"][k])
            for k in ("verdict", "categories", "importance"))
    return new


def validate_label(form: dict) -> dict:
    verdict = form.get("verdict", "")
    if verdict not in VERDICTS:
        raise LabelError("판단(verdict)을 고르세요.")
    cats = [c for c in form.get("categories", []) if c in CATEGORIES]
    if verdict == "patch" and not cats:
        raise LabelError("patch이면 변경 분류를 하나 이상 고르세요.")
    if verdict != "patch":
        cats = []
    imp_raw = form.get("importance", "")
    importance = None
    if imp_raw:
        if not imp_raw.isdigit() or not 1 <= int(imp_raw) <= 5:
            raise LabelError("중요도는 1~5입니다.")
        importance = int(imp_raw)
    return {"verdict": verdict, "categories": cats, "importance": importance,
            "note": form.get("note", "").strip()[:300],
            "labeled_at": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}


def register(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/eval", response_class=HTMLResponse)
    def eval_index(request: Request) -> HTMLResponse:
        ds, labels = load_dataset(), load_labels()
        return templates.TemplateResponse(request, "eval_index.html", {
            "entries": ds, "labels": labels, "done": sum(1 for e in ds if reviewed(labels.get(e["gid"]))),
            "drafts": sum(1 for e in ds if e["gid"] in labels and not reviewed(labels[e["gid"]])),
            "first_todo": next((e["gid"] for e in ds if not reviewed(labels.get(e["gid"]))), None),
            "nav": "eval"})

    def _neighbors(ds: list[dict], gid: str) -> tuple[str | None, str | None, str | None]:
        gids = [e["gid"] for e in ds]
        i = gids.index(gid)
        labels = load_labels()
        nxt_unlabeled = next((g for g in gids[i + 1:] + gids[:i] if not reviewed(labels.get(g))), None)
        return (gids[i - 1] if i > 0 else None, gids[i + 1] if i + 1 < len(gids) else None, nxt_unlabeled)

    def _page(request: Request, gid: str, *, error: str | None = None, form: dict | None = None,
              status_code: int = 200) -> Response:
        ds = load_dataset()
        entry = next((e for e in ds if e["gid"] == gid), None)
        if entry is None:
            return HTMLResponse("데이터셋에 없는 공지입니다.", status_code=404)
        cached = load_cached(gid)
        text = clean_steam_text(cached["contents"]) if cached else None
        prev_gid, next_gid, _ = _neighbors(ds, gid)
        stored = load_labels().get(gid)
        label = form or stored
        return templates.TemplateResponse(request, "eval_label.html", {
            "e": entry, "text": text, "label": label, "error": error,
            "is_draft": bool(stored) and not reviewed(stored), "prev_gid": prev_gid,
            "next_gid": next_gid, "index": [x["gid"] for x in ds].index(gid) + 1, "total": len(ds),
            "verdicts": VERDICTS, "categories": CATEGORIES, "nav": "eval"}, status_code=status_code)

    @app.get("/eval/{gid}", response_class=HTMLResponse)
    def eval_label_page(request: Request, gid: str) -> Response:
        return _page(request, gid)

    @app.post("/eval/{gid}")
    async def eval_label_save(request: Request, gid: str) -> Response:
        raw = await request.form()
        form = {"verdict": raw.get("verdict", ""), "categories": raw.getlist("categories"),
                "importance": raw.get("importance", ""), "note": raw.get("note", "")}
        if not any(e["gid"] == gid for e in load_dataset()):
            return HTMLResponse("데이터셋에 없는 공지입니다.", status_code=404)
        try:
            label = validate_label(form)
        except LabelError as e:
            return _page(request, gid, error=str(e), form=form, status_code=400)
        save_label(gid, review_label(label, load_labels().get(gid)))
        _, _, nxt = _neighbors(load_dataset(), gid)
        return RedirectResponse(f"/eval/{nxt}" if nxt else "/eval", status_code=303)
