"""第二轮审查：坏数据、坏输入、各种异常。"""
import copy
import datetime as dt
import json
import random

import build
import run
from conftest import QIA, make_sec, subs

TODAY = dt.date(2026, 11, 27)
WEIRD = [None, "", "x", 0, -1, 1.5, 1e308, True, [], {}, [1, "a"], {"a": 1}, "2026-13-45", float("nan")]


def mutate(obj, rng, rate=0.15):
    if isinstance(obj, dict):
        for k in list(obj):
            if rng.random() < rate:
                obj[k] = copy.deepcopy(rng.choice(WEIRD))
            else:
                mutate(obj[k], rng, rate)
    elif isinstance(obj, list):
        for i in range(len(obj)):
            if rng.random() < rate:
                obj[i] = copy.deepcopy(rng.choice(WEIRD))
            else:
                mutate(obj[i], rng, rate)


def strict_load(path):
    text = path.read_text()

    def bad(c):
        i = text.find(c)
        raise ValueError(f"{path.name} 里有 {c}：…{text[max(0, i - 150):i + 20]}…")
    return json.loads(text, parse_constant=bad)


def test_random_corruption_never_crashes(repo, fake):
    run.run(repo, sec=make_sec(fake), today=TODAY)
    good = {p: p.read_text() for p in (repo / "data").rglob("*.json")}
    rng = random.Random(7)
    for i in range(150):
        for p, text in good.items():
            p.write_text(text)
        for p in good:
            if rng.random() < 0.6:
                js = json.loads(good[p])
                mutate(js, rng, rate=rng.choice([0.05, 0.2, 0.5]))
                p.write_text(json.dumps(js))            # 会写出 NaN：模拟别处写坏的文件
        if rng.random() < 0.1:
            next(iter(good)).write_text("{not json")    # 整个文件坏掉
        v = run.run(repo, sec=make_sec(fake), today=TODAY)
        strict_load(repo / "data" / "view.json")        # 浏览器能读
        for q in (repo / "data" / "q").glob("*.json"):
            strict_load(q)
        assert isinstance(v["events"], list)
    # 修好以后再跑一次：数据能恢复（被丢掉的申报会被重新读）
    for p in (repo / "data").rglob("*.json"):
        if p.name.endswith(".bad.json"):
            p.unlink()
    for p, text in good.items():
        p.write_text(text)
    v = run.run(repo, sec=make_sec(fake), today=TODAY)
    assert len(v["events"]) == 4 and len(v["insider"]) == 1


def test_broken_file_saved_aside_not_overwritten(repo, fake):
    run.run(repo, sec=make_sec(fake), today=TODAY)
    (repo / "data" / "events.json").write_text("{broken")
    v = run.run(repo, sec=make_sec(fake), today=TODAY)
    assert (repo / "data" / "events.bad.json").read_text() == "{broken"
    assert any("events.json 读不出来" in e for e in v["last_run"]["errors"])


def test_build_ignores_garbage_events():
    ev = {"a": {"kind": "13G", "issuer": "notadict", "persons": "x"}, "b": 5,
          "c": {"kind": "F4", "txs": [{"shares": "x"}, {"shares": 10, "ad": "A", "price": float("inf")}], "issuer": {}}}
    rows = build.ownership_rows(ev, {}, {}, {})
    ins = build.insider_rows(ev, {})
    assert len(rows) == 1 and rows[0]["dir"] in ("NEW", "UNKNOWN")
    assert ins[0]["net_shares"] == 10 and ins[0]["net_usd"] is None


def test_cusip_links_old_and_new_filings():
    ev = {
        "x1": {"kind": "13G", "fund": "QIA", "fd": "2024-03-05", "event_date": "2024-03-01",
               "issuer": {"cik": None, "cusip": "12345A101"}, "persons": [{"shares": 5e6, "pct": 5.5}]},
        "x2": {"kind": "13G", "fund": "QIA", "fd": "2026-03-24", "event_date": "2026-03-20", "amend": True,
               "issuer": {"cik": "0009999999", "cusip": "12345A101"}, "persons": [{"shares": 6e6, "pct": 6.1}]},
    }
    rows = {r["acc"]: r for r in build.ownership_rows(ev, {}, {}, {})}
    assert rows["x2"]["dir"] == "UP" and rows["x2"]["d_shares"] == 1e6


def test_joint_filing_listed_under_two_ciks_counted_once(repo, fake):
    """同一份申报同时出现在两家名单基金的列表里：只读一次、只显示一次。"""
    cfg = json.loads((repo / "scraper" / "funds.json").read_text())
    cfg["funds"].append({"code": "QIA2", "zh": "测试子公司", "ciks": {"0001441450": "QATAR HOLDING"}})
    (repo / "scraper" / "funds.json").write_text(json.dumps(cfg, ensure_ascii=False))
    fake.add("https://data.sec.gov/submissions/CIK0001441450.json", subs("0001441450", "Qatar Holding LLC", [
        ("0001140361-26-000100", "SCHEDULE 13G", "2026-03-24", "", "primary_doc.xml")]))
    v = run.run(repo, sec=make_sec(fake), today=TODAY)
    assert sum(1 for r in v["events"] if r["acc"] == "0001140361-26-000100") == 1
    assert sum(1 for u in fake.calls if u.endswith("000114036126000100/primary_doc.xml")) == 1


def test_funds_json_garbage_entries(repo, fake):
    cfg = json.loads((repo / "scraper" / "funds.json").read_text())
    cfg["funds"] += [5, {"zh": "没有代码"}, {"code": "X", "ciks": "notadict"}]
    (repo / "scraper" / "funds.json").write_text(json.dumps(cfg))
    v = run.run(repo, sec=make_sec(fake), today=TODAY)
    assert v["last_run"]["new"] == 7


def test_submissions_garbage(repo, fake):
    js = subs(QIA, "Qatar Investment Authority", [])
    js["filings"]["recent"] = {"accessionNumber": ["bad", None, 5], "form": ["4"], "filingDate": None}
    fake.add(f"https://data.sec.gov/submissions/CIK{QIA}.json", js)
    v = run.run(repo, sec=make_sec(fake), today=TODAY)
    assert v["last_run"]["ok"]


def test_sec_maintenance_page_does_not_crash(repo, fake):
    fake.add(f"https://data.sec.gov/submissions/CIK{QIA}.json", "<html>We are performing maintenance</html>")
    v = run.run(repo, sec=make_sec(fake), today=TODAY)
    assert v["last_run"]["ok"] and any("没取到" in e for e in v["last_run"]["errors"])
    assert any(r["fund"] == "PIF" for r in v["events"])           # 别的基金照常


def test_index_json_maintenance_does_not_burn_tries(repo, fake):
    from conftest import B
    fake.add(f"{B}/1767640/000101143826000002/index.json", "<html>maintenance</html>")
    run.run(repo, sec=make_sec(fake), today=TODAY)
    f = json.loads((repo / "data" / "filings.json").read_text())["0001011438-26-000002"]
    assert f["status"] == "failed" and f["tries"] == 0
