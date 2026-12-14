import json
import random
import time

import pytest
from fastapi.testclient import TestClient

from patchcard.evals import store
from patchcard.evals.dataset import build, ensure_cached, select
from patchcard.evals.labeling import LabelError, validate_label
from patchcard.evals.report import score, write_report
from patchcard.evals.runner import run_config
from patchcard.llm.types import LLMError
from patchcard.tools.steam import SteamClient
from patchcard.web import create_app
from tests.fakellm import ScriptedProvider, SmartProvider, call
from tests.fakerender import FakeRenderer
from tests.fakesteam import FakeSteam, news_item

NOW = int(time.time())
BODY = "[p]Hero damage reduced from 50 to 40 for balance.[/p][p]Second line of notes here.[/p]"


@pytest.fixture
def evaldir(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_DIR", str(tmp_path / "eval"))
    return tmp_path / "eval"


def fake_steam() -> FakeSteam:
    fs = FakeSteam()
    fs.news[570] = [
        news_item("1", NOW - 86400, title="Gameplay Patch 7.40", contents=BODY, tags=["patchnotes"]),
        news_item("2", NOW - 2 * 86400, title="Hotfix Update", contents=BODY),
        news_item("3", NOW - 3 * 86400, title="Winter Event", contents="[p]Snow event all week long.[/p]"),
        news_item("4", NOW - 4 * 86400, title="Store Sale", contents="[p]Half price bundles this week.[/p]"),
    ]
    return fs


def test_select_mixes_tagged_untagged_and_others():
    class I:
        def __init__(self, gid, tags, title, date):
            self.gid, self.tags, self.title, self.date = gid, tags, title, date
    items = [I("a", ["patchnotes"], "x", 5), I("b", [], "Hotfix", 4), I("c", [], "Event", 3),
             I("d", [], "Sale", 2), I("e", [], "Trailer", 1), I("f", [], "Update 2", 0)]
    picked = select(items, 4, random.Random(1))
    gids = {i.gid for i in picked}
    assert len(picked) == 4 and "a" in gids and gids & {"b", "f"}
    assert len(select(items[:2], 5, random.Random(1))) == 2  # 모자라면 있는 만큼


def test_build_writes_dataset_without_bodies_and_cache_separately(evaldir):
    fs = fake_steam()
    entries = build(SteamClient(fs.client()), [(570, "Dota 2")], per_game=3)
    assert len(entries) == 3
    ds = json.loads((evaldir / "dataset.json").read_text(encoding="utf-8"))
    assert all("contents" not in e for e in ds)  # 저작물 본문은 커밋 대상 파일에 넣지 않는다
    assert all((evaldir / "cache" / f"{e['gid']}.json").exists() for e in ds)


def test_ensure_cached_refetches_by_enddate(evaldir):
    fs = fake_steam()
    entry = {"gid": "3", "appid": 570, "date_ts": NOW - 3 * 86400}
    got = ensure_cached(SteamClient(fs.client()), entry)
    assert "Snow event" in got["contents"]
    assert fs.requests[-1].url.params["enddate"] == str(NOW - 3 * 86400)
    assert store.load_cached("3") is not None


def test_validate_label():
    assert validate_label({"verdict": "patch", "categories": ["balance", "nope"], "importance": "4"})["categories"] == ["balance"]
    assert validate_label({"verdict": "event", "categories": ["balance"]})["categories"] == []
    with pytest.raises(LabelError):
        validate_label({"verdict": "patch", "categories": []})
    with pytest.raises(LabelError):
        validate_label({"verdict": "maybe"})
    with pytest.raises(LabelError):
        validate_label({"verdict": "other", "importance": "9"})


def test_labeling_screen_saves_and_moves_to_next_unlabeled(evaldir, tmp_path):
    build(SteamClient(fake_steam().client()), [(570, "Dota 2")], per_game=3)
    app = create_app(database_url=f"sqlite:///{tmp_path / 'w.db'}", http_client=FakeSteam().client(),
                     sleep=lambda s: None, providers=[], run_executor=lambda fn: fn(),
                     renderer=FakeRenderer(), webhooks={}, auth_password="")
    c = TestClient(app, follow_redirects=False)
    ds = store.load_dataset()
    assert "0 / 3건" in c.get("/eval").text
    page = c.get(f"/eval/{ds[0]['gid']}").text
    assert ds[0]["title"] in page and "submit_analysis" not in page
    r = c.post(f"/eval/{ds[0]['gid']}", data={"verdict": "patch"})
    assert r.status_code == 400 and "변경 분류" in r.text
    r = c.post(f"/eval/{ds[0]['gid']}", data={"verdict": "patch", "categories": ["balance", "bugfix"],
                                               "importance": "3", "note": "ok"})
    assert r.status_code == 303 and r.headers["location"] == f"/eval/{ds[1]['gid']}"
    assert store.load_labels()[ds[0]["gid"]]["categories"] == ["balance", "bugfix"]
    assert c.get("/eval/nope").status_code == 404


def _setup(evaldir):
    build(SteamClient(fake_steam().client()), [(570, "Dota 2")], per_game=4)
    for e in store.load_dataset():
        patch = "Patch" in e["title"] or "Hotfix" in e["title"]
        store.save_label(e["gid"], {"verdict": "patch" if patch else "event",
                                    "categories": ["balance"] if patch else [], "importance": 4 if patch else None})


def test_rule_and_agent_configs_and_report(evaldir):
    _setup(evaldir)
    fs = fake_steam()
    assert run_config("tags_rule", steam=SteamClient(fs.client()), log=lambda m: None)["done"] == 4
    s = run_config("agent_v2", providers=[SmartProvider()], steam=SteamClient(fs.client()),
                   http=fs.client(), sleep=lambda x: None, log=lambda m: None)
    assert s["done"] == 4 and s["stopped"] is None
    res = store.load_results("agent_v2")["items"]
    patch = next(r for r in res.values() if r["verdict"] == "patch")
    assert patch["status"] == "verified" and patch["quotes"][0]["found"] and patch["llm_calls"] == 1

    m = score("agent_v2", store.load_dataset(), store.load_labels())
    # SmartProvider는 제목에 'Patch'가 있을 때만 patch라고 하므로 Hotfix를 놓친다
    assert m["patch_precision"] == 1.0 and m["patch_recall"] == 0.5
    assert m["quote_grounded"] == 1.0
    t = score("tags_rule", store.load_dataset(), store.load_labels())
    assert t["patch_recall"] == 0.5
    text = write_report().read_text(encoding="utf-8")
    assert "`agent_v2`" in text and "Hotfix Update" in text


def test_agent_run_stops_on_daily_quota_and_resumes(evaldir):
    _setup(evaldir)
    fs = fake_steam()
    quota = LLMError("quota_daily", "하루 한도 소진")
    first = ScriptedProvider([call("submit_analysis", {"verdict": "event", "reason": "r", "importance": 1}), quota])
    s = run_config("agent_v2", providers=[first], steam=SteamClient(fs.client()), http=fs.client(),
                   sleep=lambda x: None, log=lambda m: None)
    assert s["done"] == 1 and "하루 한도" in s["stopped"]
    s2 = run_config("agent_v2", providers=[SmartProvider()], steam=SteamClient(fs.client()), http=fs.client(),
                    sleep=lambda x: None, log=lambda m: None)
    assert s2["skipped"] == 1 and s2["done"] == 3
    assert all(r["ok"] for r in store.load_results("agent_v2")["items"].values())


def test_noverify_config_accepts_made_up_quotes(evaldir):
    _setup(evaldir)
    fs = fake_steam()
    fake_card = {"verdict": "patch", "reason": "r", "categories": ["balance"], "importance": 3,
                 "card": {"title": "t", "summary": [{"text": "x", "quote": "This sentence is not in the source"}],
                          "implication": "i"}}
    other = {"verdict": "event", "reason": "r", "importance": 1}
    p = ScriptedProvider([call("submit_analysis", fake_card), call("submit_analysis", other),
                          call("submit_analysis", other), call("submit_analysis", other)])
    run_config("agent_v2_noverify", providers=[p], steam=SteamClient(fs.client()), http=fs.client(),
               sleep=lambda x: None, log=lambda m: None)
    res = store.load_results("agent_v2_noverify")["items"]
    bad = [r for r in res.values() if r["quotes"]]
    assert bad[0]["status"] == "verified" and not bad[0]["quotes"][0]["found"]


def test_draft_labels_review_flow(evaldir, tmp_path):
    from patchcard.evals.labeling import reviewed
    build(SteamClient(fake_steam().client()), [(570, "Dota 2")], per_game=2)
    ds = store.load_dataset()
    for e in ds:
        store.save_label(e["gid"], {"verdict": "event", "categories": [], "importance": None, "source": "claude_draft"})
    app = create_app(database_url=f"sqlite:///{tmp_path / 'w.db'}", http_client=FakeSteam().client(),
                     sleep=lambda s: None, providers=[], run_executor=lambda fn: fn(),
                     renderer=FakeRenderer(), webhooks={}, auth_password="")
    c = TestClient(app, follow_redirects=False)
    assert "검토 0 / 2건" in c.get("/eval").text and "초안 2건" in c.get("/eval").text
    assert "초안" in c.get(f"/eval/{ds[0]['gid']}").text
    # 그대로 확인
    c.post(f"/eval/{ds[0]['gid']}", data={"verdict": "event"})
    # 고쳐서 저장
    r = c.post(f"/eval/{ds[1]['gid']}", data={"verdict": "patch", "categories": ["balance"], "importance": "2"})
    assert r.headers["location"] == "/eval"
    labels = store.load_labels()
    a, b = labels[ds[0]["gid"]], labels[ds[1]["gid"]]
    assert reviewed(a) and a["changed_from_draft"] is False
    assert b["changed_from_draft"] is True and b["draft"]["verdict"] == "event"
    text = write_report().read_text(encoding="utf-8")
    assert "Claude 초안을 사람이 검토 2건 (그중 고침 1건, 판단 자체를 고침 1건)" in text
