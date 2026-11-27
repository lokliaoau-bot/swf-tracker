import datetime as dt
import json

import pytest

import build
import run
import schedule13
from conftest import QIA, make_sec, subs
from sec import Budget, Sec, SecBlocked

TODAY = dt.date(2026, 11, 27)


def go(repo, fake, **kw):
    return run.run(repo, sec=make_sec(fake, **kw), today=TODAY)


def test_full_run(repo, fake, read):
    v = go(repo, fake)
    lr = v["last_run"]
    assert lr["ok"] and lr["new"] == 7 and lr["failed"] == 0, lr
    ev = {r["acc"]: r for r in v["events"]}

    a = ev["0001140361-26-000100"]
    assert a["dir"] == "NEW" and a["pct"] == 6.1 and a["issuer"]["ticker"] == "EXRB"
    b = ev["0001140361-26-000200"]
    assert b["dir"] == "UP" and b["d_shares"] == 2_500_000 and b["d_pct"] == 2.5
    assert b["prev"]["shares"] == 6_000_000
    # 估算：Δ250万股 × PIF 2026-06-30 13F 里这只股票的季末价（2.25亿 / 750万 = 30）
    assert b["est"]["usd"] == 75_000_000 and b["est"]["period"] == "2026-06-30" and b["est"]["src"] == "沙特公共投资基金"
    assert a["est"]["whole"] is True                         # 首次申报：估的是整个持仓

    d = ev["0001011438-26-000003"]
    assert d["kind"] == "13D" and d["shares"] == 9946940.54 and "Investment purposes" in d["purpose"]
    legacy = ev["0001011438-25-000009"]
    assert legacy["structured"] is False and legacy["pct"] == 7.3
    assert legacy["issuer"]["name"] == "EXAMPLE LEGACY CORP"   # 从申报头信息里补的公司名

    f4 = v["insider"][0]
    assert f4["dir"] == "UP" and f4["net_usd"] == 25_500_000 and f4["codes"][0]["zh"] == "市场买入"

    pif = next(f for f in v["funds"] if f["code"] == "PIF")
    q = pif["q"]
    assert q["period"] == "2026-06-30" and q["prev"] == "2026-03-31"
    assert q["counts"] == {"NEW": 1, "ADD": 1, "TRIM": 1, "EXIT": 1}
    assert q["top"][0]["cusip"] == "44444D104" and q["top"][0]["est"] == 700_000_000
    full = read("data/q/PIF.json")
    exit_row = next(r for r in full["rows"] if r["t"] == "EXIT")
    assert exit_row["est"] == -80_000_000                     # 清仓用上季度价估
    hk = next(f for f in v["funds"] if f["code"] == "HKMA")
    assert hk["tracked"] is False and hk["ciks"] == []

    # 网页文件能被浏览器读（没有 NaN）
    json.loads((repo / "data" / "view.json").read_text(), parse_constant=lambda c: pytest.fail(c))


def test_second_run_reads_nothing_new(repo, fake):
    go(repo, fake)
    fake.calls.clear()
    v = go(repo, fake)
    assert v["last_run"]["new"] == 0
    # 第二次只请求申报列表和代码表，不再下载任何原文
    assert all("submissions" in u or "company_tickers" in u for u in fake.calls), fake.calls


def test_wrong_cik_is_not_tracked(repo, fake):
    fake.add(f"https://data.sec.gov/submissions/CIK{QIA}.json",
             subs(QIA, "Some Listed Company Inc", [("0001140361-26-000100", "SCHEDULE 13G", "2026-03-24", "", "primary_doc.xml")]))
    v = go(repo, fake)
    assert any("和名单不符" in e for e in v["last_run"]["errors"])
    assert not any(r["fund"] == "QIA" for r in v["events"])


def test_cik_that_files_10k_is_rejected():
    ok, why = run.verify_cik(subs("0001494562", "China Investment Corp", [], forms_extra=["10-K"]),
                             "CHINA INVESTMENT CORP")
    assert not ok and "10-K" in why


def test_form4_owner_mismatch_fails_and_is_not_shown(repo, fake):
    from conftest import B, fx
    fake.add(f"{B}/1441449/000114036126000150/form4.xml", fx("form4_wrong_owner.xml"))
    v = go(repo, fake)
    assert not v["insider"]
    f = json.loads((repo / "data" / "filings.json").read_text())["0001140361-26-000150"]
    assert f["status"] == "failed" and f["tries"] == 1 and "不是这家基金" in f["err"]


def test_failed_parse_retried_max_3_times(repo, fake):
    from conftest import B
    url = f"{B}/1441449/000114036126000100/primary_doc.xml"
    fake.add(url, "<broken")
    fake.add(f"{B}/1441449/000114036126000100/index.json", {"directory": {"item": [{"name": "primary_doc.xml"}]}})
    for _ in range(4):
        go(repo, fake)
    f = json.loads((repo / "data" / "filings.json").read_text())["0001140361-26-000100"]
    assert f["status"] == "failed" and f["tries"] == 3
    v = json.loads((repo / "data" / "view.json").read_text())
    assert any("000114036126000100" in s.replace("-", "") or "0001140361-26-000100" in s for s in v["last_run"]["gave_up"])
    # 13G/A 还在，只是缺上一份 → 看不出方向
    r = next(x for x in v["events"] if x["acc"] == "0001140361-26-000200")
    assert r["dir"] == "UNKNOWN"


def test_network_error_does_not_burn_tries(repo, fake):
    from conftest import B
    url = f"{B}/1441449/000114036126000100/primary_doc.xml"
    fake.inject[url] = [(503, {"Retry-After": "0"})] * 5
    go(repo, fake)
    f = json.loads((repo / "data" / "filings.json").read_text())["0001140361-26-000100"]
    assert f["status"] == "failed" and int(f.get("tries") or 0) == 0
    v = go(repo, fake)                     # 下次自己补上
    assert any(r["acc"] == "0001140361-26-000100" and r["dir"] == "NEW" for r in v["events"])


def test_403_stops_run_but_keeps_data(repo, fake):
    go(repo, fake)
    fake.inject[f"https://data.sec.gov/submissions/CIK{QIA}.json"] = [(403, {})]
    v = go(repo, fake)
    assert v["last_run"]["ok"] is False and "403" in v["last_run"]["errors"][0]
    assert len(v["events"]) == 4               # 之前的数据还在
    assert v["last_success_at"]                 # 上次成功的时间保留


def test_budget_leaves_rest_for_next_run(repo, fake):
    v = go(repo, fake, budget=Budget(3600, 6))
    assert v["last_run"]["pending"] > 0 and any("再点一次" in e for e in v["last_run"]["errors"])
    v2 = go(repo, fake)
    assert v2["last_run"]["new"] + v["last_run"]["new"] == 7


def test_backfill_window(repo, fake):
    v = run.run(repo, sec=make_sec(fake), today=dt.date(2027, 6, 1))   # 2025-03 的旧 13G 超过两年
    assert not any(r["acc"] == "0001011438-25-000009" for r in v["events"])


def test_older_submission_pages_fetched_once(repo, fake):
    js = subs(QIA, "Qatar Investment Authority", [("0001140361-26-000200", "SCHEDULE 13G/A", "2026-08-14", "",
                                                   "primary_doc.xml")],
              files=[{"name": "CIK0001441449-submissions-001.json", "filingFrom": "2010-01-01", "filingTo": "2026-01-01"}])
    fake.add(f"https://data.sec.gov/submissions/CIK{QIA}.json", js)
    page = subs(QIA, "x", [("0001140361-26-000100", "SCHEDULE 13G", "2025-12-24", "", "primary_doc.xml")])["filings"]["recent"]
    fake.add("https://data.sec.gov/submissions/CIK0001441449-submissions-001.json", page)
    v = go(repo, fake)
    r = next(x for x in v["events"] if x["acc"] == "0001140361-26-000200")
    assert r["dir"] == "UP"                      # 原件来自分页文件
    fake.calls.clear()
    go(repo, fake)
    assert not any("submissions-001" in u for u in fake.calls)


def test_missing_user_agent(repo, monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    v = run.run(repo, today=TODAY)
    assert v["last_run"]["ok"] is False and "SEC_USER_AGENT" in v["last_run"]["errors"][0]
    with pytest.raises(RuntimeError):
        Sec(user_agent="python-requests")


def test_sec_client_rules(fake):
    s = make_sec(fake)
    url = f"https://data.sec.gov/submissions/CIK{QIA}.json"
    fake.inject[url] = [(429, {"Retry-After": "0"}), (503, {})]
    assert s.json(url)["cik"] == "1441449" and fake.calls.count(url) == 3
    fake.inject[url] = [(403, {})]
    with pytest.raises(SecBlocked):
        s.json(url)
    with pytest.raises(ValueError):
        s.get("https://example.com/")


def test_classify_cases():
    c = build.classify
    assert c(6e6, 6.1, None, None, False)[0] == "NEW"
    assert c(6e6, 6.1, None, None, True)[0] == "UNKNOWN"
    assert c(4e6, 4.2, 6e6, 6.1, True)[0] == "BELOW5"
    assert c(5e6, 5.5, 6e6, 6.1, True)[0] == "DOWN"
    assert c(6e6, 5.6, 6e6, 6.1, True)[0] == "PASSIVE"      # 股数没变，公司增发摊薄
    assert c(None, 7.0, None, 6.1, True)[0] == "UP"
    assert c(6e6, 6.1, 6e6, 6.1, True)[0] == "SAME"


def test_13f_new_holdings_amendment():
    base = {"period": "2026-06-30", "fd": "2026-08-14", "amend_type": None,
            "lines": [["12345A101", "A", "COM", "", "SH", 100, 1000]]}
    add = {"period": "2026-06-30", "fd": "2026-09-01", "amend_type": "NEW HOLDINGS",
           "lines": [["66666F106", "B", "COM", "", "SH", 10, 50]]}
    restate = {"period": "2026-06-30", "fd": "2026-10-01", "amend_type": "RESTATEMENT",
               "lines": [["12345A101", "A", "COM", "", "SH", 200, 2000]]}
    e = build.effective({"a": base, "b": add})["2026-06-30"]
    assert set(e) == {("12345A101", ""), ("66666F106", "")}
    e2 = build.effective({"a": base, "b": add, "c": restate})["2026-06-30"]
    assert set(e2) == {("12345A101", "")} and e2[("12345A101", "")][1] == 200


def test_legacy_regex_skips_row_reference():
    p = schedule13.parse_legacy_13("(11) Percent of Class Represented by Amount in Row (9) 7.3%", "SC 13G")
    assert float(p.persons[0].pct) == 7.3


def test_raw_doc_path():
    assert run.raw_doc("xslSCHEDULE_13G_X01/primary_doc.xml") == "primary_doc.xml"
    assert run.raw_doc("legacy.htm") == "legacy.htm"
