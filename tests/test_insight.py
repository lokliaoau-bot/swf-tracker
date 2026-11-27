"""推测规则（scraper/insight.py）和它在 build.py 里的接法。全部离线。"""
import datetime as dt

import build
import insight


def own(**kw):
    r = {"kind": "13G", "dir": "UP", "shares": None, "pct": None, "prev": None, "d_shares": None, "d_pct": None,
         "rule": None, "purpose": None}
    r.update(kw)
    return r


def prev(shares, pct, form="SCHEDULE 13G"):
    return {"shares": shares, "pct": pct, "fd": "2026-01-01", "form": form}


# ---------- 13D / 13G
def test_up_is_bullish_and_size_matters():
    g = insight.guess_13(own(shares=8.5e6, pct=8.6, prev=prev(6e6, 6.1), d_shares=2.5e6, d_pct=2.5))
    assert g["k"] == "BULL" and g["tone"] == "up" and "42%" in g["why"]
    g = insight.guess_13(own(shares=1.2e7, pct=12.0, prev=prev(6e6, 6.0), d_shares=6e6, d_pct=6.0))
    assert g["zh"].startswith("大幅加仓") and "超过 10%" in g["why"]


def test_follow_on_offering_keeps_stake():
    # 股数 +25%，比例几乎没变：公司增发，基金按比例认购
    g = insight.guess_13(own(shares=1.25e9, pct=60.2, prev=prev(1e9, 60.1), d_shares=2.5e8, d_pct=0.1))
    assert g["k"] == "FOLLOW" and "支持公司融资" in g["zh"]


def test_passive_change_is_not_an_action():
    up = insight.guess_13(own(dir="PASSIVE", shares=6e6, pct=6.4, prev=prev(6e6, 6.1), d_shares=0, d_pct=0.3))
    dn = insight.guess_13(own(dir="PASSIVE", shares=6e6, pct=5.6, prev=prev(6e6, 6.1), d_shares=0, d_pct=-0.5))
    assert up["k"] == dn["k"] == "PASSIVE" and "回购" in up["why"] and "新股" in dn["why"] and up["conf"] == "强"
    # 股数没变、被摊薄到 5% 以下：也不是卖出
    b5 = insight.guess_13(own(dir="BELOW5", shares=6e6, pct=4.9, prev=prev(6e6, 5.1), d_shares=0, d_pct=-0.2))
    assert b5["k"] == "PASSIVE" and b5["tone"] == "flat"


def test_down_and_exit():
    g = insight.guess_13(own(dir="DOWN", shares=2e6, pct=5.5, prev=prev(6e6, 8.0), d_shares=-4e6, d_pct=-2.5))
    assert g["k"] == "BEAR" and g["tone"] == "down"
    g = insight.guess_13(own(dir="BELOW5", shares=0, pct=0, prev=prev(6e6, 6.1), d_shares=-6e6, d_pct=-6.1))
    assert g["k"] == "EXIT" and "被收购" in g["why"] and g["conf"] == "弱"


def test_new_13g_13d_and_pre_ipo():
    assert insight.guess_13(own(dir="NEW", shares=6e6, pct=6.1))["k"] == "NEWBUY"
    assert insight.guess_13(own(dir="NEW", kind="13D", shares=6e6, pct=6.1))["k"] == "INFLUENCE"
    assert insight.guess_13(own(dir="NEW", shares=6e6, pct=6.1, rule="Rule 13d-1(d)"))["zh"] == "上市前就持有"


def test_switch_13g_to_13d_is_a_signal():
    g = insight.guess_13(own(kind="13D", shares=7e6, pct=7.0, prev=prev(6e6, 6.0, "SCHEDULE 13G/A"), d_shares=1e6, d_pct=1.0))
    assert g["k"] == "INFLUENCE" and "13G" in g["why"]


def test_13d_purpose_merger_ignores_negatives():
    boiler = ("The Reporting Person acquired the shares for investment purposes. Except as set forth herein, the "
              "Reporting Person has no plans or proposals relating to any merger agreement or tender offer.")
    assert insight.deal_hits(boiler) == []
    real = boiler + (" On September 28, 2025, the Issuer entered into an Agreement and Plan of Merger with Parent, "
                     "pursuant to which the Issuer will be taken private.")
    hits = insight.deal_hits(real)
    assert [h["zh"] for h in hits] == ["合并协议"] and "Plan of Merger" in hits[0]["quote"]
    g = insight.guess_13(own(kind="13D", dir="SAME", shares=6e6, pct=6.0, prev=prev(6e6, 6.0, "SCHEDULE 13D"),
                             d_shares=0, d_pct=0, purpose=real))
    assert g["k"] == "DEAL" and g["tone"] == "deal" and "合并协议" in g["why"]
    # 上一份已经提到过同一份协议：不再当成新信号
    g2 = insight.guess_13(own(kind="13D", dir="SAME", shares=6e6, pct=6.0, prev=prev(6e6, 6.0, "SCHEDULE 13D"),
                              d_shares=0, d_pct=0, purpose=real), prev_hits=["合并协议"])
    assert g2["k"] == "ROUTINE" and "上一份也提到过" in g2["why"]


def test_board_and_subscription_phrases():
    assert insight.deal_hits("The Investor has the right to designate one director to the Board.")[0]["grp"] == "board"
    h = insight.deal_hits("The Fund purchased the Shares pursuant to a Subscription Agreement dated May 1, 2026.")
    assert h[0]["grp"] == "invest"


def test_nbim_cap_note():
    g = insight.guess_13(own(shares=9.5e6, pct=9.5, prev=prev(8e6, 8.0), d_shares=1.5e6, d_pct=1.5), cap_pct=10)
    assert "10% 的上限" in g["why"]


# ---------- Form 4
def f4(codes, net, after, txs=()):
    return {"codes": [{"c": c} for c in codes], "net_shares": net, "after": after, "txs": list(txs)}


def test_form4_codes():
    g = insight.guess_f4(f4("P", 1e6, 5e6, [{"code": "P", "shares": 1e6, "price": 25.5}]))
    assert g["k"] == "BULL" and g["conf"] == "强" and "$25.50" in g["why"]
    assert insight.guess_f4(f4("S", -4e6, 1e6))["k"] == "BEAR"           # 卖掉八成
    assert insight.guess_f4(f4("S", -1e6, 9e6))["k"] == "TRIM"
    assert insight.guess_f4(f4("S", -1e6, 0))["k"] == "EXIT"
    assert insight.guess_f4(f4("D", -5e6, 0))["k"] == "TAKEOVER"
    assert insight.guess_f4(f4("A", 1e4, 2e4))["k"] == "COMP"
    assert insight.guess_f4(f4("M", 0, 1e6))["k"] == "CONVERT"


# ---------- 拆股
def test_split_detection():
    assert insight.split_factor(10.0, 0.1) == 10
    assert insight.split_factor(10.3, 0.105) == 10                      # 拆股 + 顺便多买了 3%
    assert insight.split_factor(1.6, 0.75) is None                      # 真加仓 60%、股价跌 25%：不是拆股
    assert insight.split_factor(0.1, 10.5) == 0.1                       # 1 合 10
    assert insight.split_factor(3.0, None, tol=0.01) == 3
    assert insight.split_factor(1.25, None, tol=0.01) is None


def test_13f_split_is_not_a_trade():
    prev = {("A", ""): ["NVIDIA", 1_000_000.0, 1_200_000_000.0]}
    curr = {("A", ""): ["NVIDIA", 10_000_000.0, 1_300_000_000.0]}       # 1 拆 10，股价同时涨了一点
    r = build.diff(prev, curr)[0]
    assert r["t"] == "SPLIT" and r["est"] is None and r["split"] == 10
    curr2 = {("A", ""): ["NVIDIA", 10_500_000.0, 1_365_000_000.0]}     # 拆股 + 多买 5%
    r2 = build.diff(prev, curr2)[0]
    assert r2["t"] == "ADD" and r2["pct"] == 5.0 and r2["est"] == round(500_000 * 130)


def test_13d_split_is_not_a_buy(tmp_path):
    ev = {
        "a1": {"kind": "13G", "fund": "QIA", "form": "SCHEDULE 13G", "fd": "2026-01-10", "event_date": "2026-01-05",
               "issuer": {"cik": "1", "cusip": "C1", "name": "X"}, "persons": [{"name": "Q", "shares": 6e6, "pct": 6.0}]},
        "a2": {"kind": "13G", "fd": "2026-06-10", "fund": "QIA", "form": "SCHEDULE 13G/A", "amend": True,
               "event_date": "2026-06-05", "issuer": {"cik": "1", "cusip": "C1", "name": "X"},
               "persons": [{"name": "Q", "shares": 6e7, "pct": 6.0}]},
    }
    rows = build.ownership_rows(ev, {}, {}, {})
    r = next(x for x in rows if x["acc"] == "a2")
    assert r["dir"] == "SPLIT" and r["est"] is None and r["guess"]["k"] == "SPLIT"


# ---------- 13F 整体对比
def index_fund(n=400, flow=0.03):
    """一家像指数基金的：n 只股票，每只都按 flow 多买；另外放几只特别的。"""
    prev, curr = {}, {}
    for i in range(n):
        k = (f"C{i:05d}", "")
        prev[k] = [f"CO{i}", 1000.0, 100_000.0]
        curr[k] = [f"CO{i}", 1000.0 * (1 + flow), 100_000.0 * (1 + flow)]
    prev[("BIG", "")] = ["BIG BET", 1000.0, 100_000.0]
    curr[("BIG", "")] = ["BIG BET", 1500.0, 150_000.0]                  # +50%：专门加码
    prev[("HOT", "")] = ["HOT STOCK", 1000.0, 1_000_000.0]
    curr[("HOT", "")] = ["HOT STOCK", 770.0, 1_001_000.0]               # 涨 30% 后卖 23%：比重几乎不变
    prev[("GONE", "")] = ["ACQUIRED CO", 1000.0, 100_000.0]
    return prev, curr


def test_index_like_fund_flow_vs_bets():
    prev, curr = index_fund()
    ctx = insight.quarter_context(prev, curr)
    assert ctx["index_like"] and abs(ctx["median"] - 3.0) < 0.01 and ctx["up_share"] > 0.9
    rows = {r["cusip"]: r for r in build.diff(prev, curr)}
    assert insight.guess_13f(rows["C00001"], ctx)["k"] == "FLOW"
    big = insight.guess_13f(rows["BIG"], ctx)
    assert big["k"] == "BULL" and big["zh"].startswith("大幅")
    assert insight.excess_usd(rows["BIG"], ctx) == round(500 * 100 - 1000 * 0.03 * 100)
    assert insight.guess_13f(rows["HOT"], ctx)["k"] == "REBAL"
    assert insight.guess_13f(rows["GONE"], ctx, takeover=True)["k"] == "TAKEOVER"
    assert "新钱进来" in insight.quarter_summary(ctx, list(rows.values()))


def test_quarter_history_takeover_needs_other_holders():
    p0, p1 = "2026-03-31", "2026-06-30"
    a0 = {("T", ""): ["TARGET", 100.0, 1000.0], ("K", ""): ["KEEP", 100.0, 1000.0]}
    a1 = {("K", ""): ["KEEP", 100.0, 1000.0]}
    b0 = {("T", ""): ["TARGET", 50.0, 500.0]}
    b1 = {("Z", ""): ["OTHER", 10.0, 100.0]}
    cfg = [{"code": "A"}, {"code": "B"}]
    hist = build.quarter_history(cfg, {}, {"A": {p0: a0, p1: a1}, "B": {p0: b0, p1: b1}})
    mv = next(m for m in hist["A"][0]["_rows"] if m["cusip"] == "T")
    assert mv["guess"]["k"] == "TAKEOVER"
    hist2 = build.quarter_history(cfg, {}, {"A": {p0: a0, p1: a1}, "B": {p0: a0, p1: a0}})   # B 还拿着
    mv2 = next(m for m in hist2["A"][0]["_rows"] if m["cusip"] == "T")
    assert mv2["guess"]["k"] == "EXIT"


def test_story_for_index_like_fund():
    prev, curr = index_fund()
    eff = {"2026-03-31": prev, "2026-06-30": curr}
    hist = build.quarter_history([{"code": "N"}], {}, {"N": eff})
    s = insight.fund_story({"code": "N"}, [], [], hist["N"], dt.date(2026, 11, 27))
    assert "像指数基金一样分散" in s["points"][0]
    assert "比整体多买得最多：BIG BET" in " ".join(s["points"])
    assert s["one"].startswith("最近 1 个季度整体在净买入美股")


def test_view_has_story_and_timeline_fields(repo, fake):
    from test_run import go
    v = go(repo, fake)
    assert v["schema"] == 2
    pif = next(f for f in v["funds"] if f["code"] == "PIF")
    assert pif["short"] == "沙特 PIF" and pif["story"]["one"] and pif["quarters"][0]["period"] == "2026-06-30"
    assert all("guess" in r for r in v["events"]) and all("guess" in r for r in v["insider"])
    assert "_rows" not in pif["quarters"][0]
    hk = next(f for f in v["funds"] if f["code"] == "HKMA")
    assert hk["story"]["points"] == [] and hk["quarters"] == []
