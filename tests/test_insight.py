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


# ---------- 第三轮（真实数据）发现的情况
def test_confidential_13f_quarter_is_not_a_sellout():
    """挪威基金第 1、3 季度：整张持仓表申请保密，只有一行占位 → 不能当成全部卖光。"""
    line = ["A", "APPLE", "COM", "", "SH", 100.0, 1000.0]
    filings = {
        "q2": {"period": "2026-06-30", "fd": "2026-08-12", "lines": [line]},
        "q3": {"period": "2026-09-30", "fd": "2026-11-13", "lines": [], "conf": True, "skipped": 1},
        "q1": {"period": "2026-03-31", "fd": "2026-05-11", "lines": [], "conf": True},
        "q1x": {"period": "2026-03-31", "fd": "2027-05-10", "amend_type": "NEW HOLDINGS", "lines": [line]},
    }
    eff = build.effective(filings)
    assert sorted(eff) == ["2026-03-31", "2026-06-30"]            # 9 月那期看不到，不放进来
    info = build.period_info(filings)
    assert info["2026-09-30"]["withheld"] and info["2026-03-31"]["released"] == "2027-05-10"
    held = build.withheld_quarters({"N": {"filings": filings}}, "N")
    assert [h["period"] for h in held] == ["2026-09-30"] and "不是全卖了" in held[0]["one"]


def test_partial_confidential_exit_is_not_trusted():
    row = {"t": "EXIT", "pct": -100.0, "prev": 10.0, "pxp": 5.0, "name": "X"}
    g = insight.guess_13f(row, {"tot_p": 100.0}, partial=(False, True))
    assert g["k"] == "UNKNOWN" and "保密" in g["why"]


def test_private_credit_fund_calls_are_not_stock_picks():
    r = own(kind="13D", issuer={"name": "West Bay BDC LLC"}, shares=11487948.71, pct=97.08,
            prev=prev(9946940.54, 97.08, "SCHEDULE 13D/A"), d_shares=1541008.17, d_pct=0.0)
    g = insight.guess_13(r)
    assert g["k"] == "FUNDCALL" and "BDC" in g["why"]
    r2 = own(kind="13D", issuer={"name": "Overland Advantage"}, shares=17750646.43, pct=55.9,
             prev=prev(16817729.67, 56.8, "SCHEDULE 13D/A"), d_shares=932916.76, d_pct=-0.9)
    assert insight.guess_13(r2)["k"] == "FUNDCALL"                 # 名字看不出，靠份额带小数
    f = {"codes": [{"c": "P"}], "net_shares": 1541914.372, "after": 17668436.252, "net_usd": 27_000_000,
         "issuer": {"name": "West Bay BDC LLC"}, "txs": [{"code": "P", "shares": 1541914.372, "price": 17.51}]}
    assert insight.guess_f4(f)["k"] == "FUNDCALL"
    assert insight.guess_13(own(issuer={"name": "Apple Inc."}, shares=7e6, pct=7.0, prev=prev(6e6, 6.0),
                                d_shares=1e6, d_pct=1.0))["k"] == "BULL"


def test_merger_completed_and_no_board_seat():
    done = ("On September 29, 2026, Parent, Merger Sub, completed the previously announced transactions contemplated "
            "by that certain Agreement and Plan of Merger, dated as of May 2, 2026 (the \"Merger Agreement\").")
    assert [h["zh"] for h in insight.deal_hits(done)] == ["合并已完成"]
    ea = ("Pursuant to the Merger Agreement and upon the terms and subject to the conditions set forth therein, on the "
          "Closing Date, Merger Sub merged with and into the Issuer.")
    assert insight.deal_hits(ea)[0]["zh"] == "合并已完成"
    future = "The Merger is expected to be consummated in the first quarter of 2027 under the Merger Agreement."
    assert insight.deal_hits(future)[0]["zh"] == "合并协议"
    r = own(kind="13D", dir="BELOW5", shares=0, pct=0, prev=prev(8.7e7, 16.8, "SCHEDULE 13D/A"), d_shares=-8.7e7,
            d_pct=-16.8, purpose=done)
    g = insight.guess_13(r, prev_hits=["合并协议"])
    assert g["k"] == "DEAL" and g["zh"].startswith("收购/合并已完成")
    nob = "QIA will have minority protections, with no board seats (and only one non-voting board observer seat)."
    assert insight.deal_hits(nob) == []


def test_new_listing_swap_and_etf_in_13f():
    ctx = {"tot_p": 1e6, "tot_c": 1e6, "index_like": False}
    ipo = insight.guess_13f({"t": "NEW", "w": 5.0, "name": "SPACE EXPLORATION TECHN CORP"}, ctx, ipo=3)
    assert ipo["k"] == "IPO" and "不一定是这季新买的" in ipo["why"]
    assert insight.guess_13f({"t": "ADD", "pct": 20.0, "w": 1.0, "name": "ISHARES TR", "prev": 1, "pxp": 1}, ctx)["k"] == "ETF"
    assert insight.name_key("EXXON MOBIL CORP") == insight.name_key("EXXONMOBIL HOLDINGS CORP") == "EXXONMOBIL"
    rows = [{"cusip": "OLD", "name": "EXXON MOBIL CORP", "pc": "", "t": "EXIT", "est": -341_504_548,
             "guess": {"k": "EXIT", "why": ""}},
            {"cusip": "NEW", "name": "EXXONMOBIL HOLDINGS CORP", "pc": "", "t": "NEW", "est": 448_429_307,
             "guess": {"k": "NEWBUY", "why": ""}}]
    assert insight.apply_swaps(rows) == 2 and all(r["guess"]["k"] == "SWAP" for r in rows)
    assert "SWAP" in insight.NOT_TRADES and "IPO" in insight.NOT_TRADES


def test_split_rules_on_real_cases():
    assert insight.split_factor(7.961, 0.248) == 8          # KLA：股数正好 8 倍，股价同期翻倍
    assert insight.split_factor(28.62, 0.042) == 25         # Booking：1 拆 25，基金顺便多买了 14%
    assert insight.split_factor(20.357, 0.033) == 25        # 同一次拆股，隔半年、基金卖了一些
    assert insight.split_factor(18.87, 1.205) is None       # 真买入（价格没跟着变）
    assert insight.looks_like_split(9.0, 0.2) and not insight.looks_like_split(4.1, 2.9)
    prev = {("K", ""): ["KLA", 1000.0, 1_000_000.0]}
    curr = {("K", ""): ["KLA", 7000.0, 2_100_000.0]}         # 股数 ×7、价格 ÷3.3：像拆股，但哪个倍数都对不上
    r = build.diff(prev, curr)[0]
    assert r["t"] == "SPLIT" and r["est"] is None and r["pct"] is None and r["split"] is None


def test_form4_after_only_when_one_holding_chain():
    """GIC 卖 Medline 的 Form 4：两个持股主体交错，最后一行不是总持股 → 不给“之后持股”。"""
    two = [{"shares": 2570999, "ad": "D", "after": 20231483}, {"shares": 7146941, "ad": "D", "after": 84408506},
           {"shares": 1688690, "ad": "D", "after": 18542793}, {"shares": 7183013, "ad": "D", "after": 77225493}]
    assert build.chain_after(two) is None
    one = [{"shares": 100, "ad": "A", "after": 1100}, {"shares": 50, "ad": "D", "after": 1050}]
    assert build.chain_after(one) == 1050
    f = {"codes": [{"c": "S"}], "net_shares": -18589643, "after": None, "issuer": {"name": "Medline Inc."}, "txs": []}
    g = insight.guess_f4(f)
    assert g["k"] == "TRIM" and "约占原来持股" not in g["why"]
