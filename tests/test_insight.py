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
    # 13D/13G（没有价格）：股数几乎正好是常见倍数才算（比例不变由调用方保证）
    assert insight.split_factor(3.0) == 3 and insight.split_factor(1.5) == 1.5 and insight.split_factor(0.1) == 0.1
    assert insight.split_factor(1.25) is None and insight.split_factor(8.0) is None      # 1 拆 8 很少见，不认
    assert insight.split_txt(10) == "1 拆 10" and insight.split_txt(0.1) == "10 合 1"
    assert insight.looks_like_split(9.0, 0.2) and not insight.looks_like_split(6.9, 0.52)  # UWM：股价跌一半时真买了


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


def _eff(rows):
    """{期: (股数, 每股价)} → 一只股票（CUSIP 记作 X）的 effective() 格式。"""
    return {p: {("X", ""): ["X", s, s * px]} for p, (s, px) in rows.items()}


def test_split_rules_on_real_cases():
    """2026 年真实数字（KLA 6 月 1 拆 10、Booking 4 月 1 拆 25、CrowdStrike 7 月 1 拆 4，都查过公司公告）。"""
    kla = {"KIC": _eff({"2026-03-31": (94663, 1472.41), "2026-06-30": (933224, 301.71)}),
           "TEMASEK": _eff({"2026-03-31": (32387, 1472.41), "2026-06-30": (323870, 301.71)}),
           "NBIM": _eff({"2025-12-31": (2457794, 1215.08), "2026-06-30": (19565355, 301.71)})}
    sp = build.detect_splits(kla)
    assert sp["X"] == [("2026-03-31", "2026-06-30", 10.0)]      # 那一季股价还翻了一倍，单看价格会猜成 1 拆 5 或 8
    f = build.pair_splits(sp, "2025-12-31", "2026-06-30")
    r = build.diff(kla["NBIM"]["2025-12-31"], kla["NBIM"]["2026-06-30"], f)[0]
    assert r["t"] == "TRIM" and r["pct"] == -20.4                 # 挪威其实卖了两成，不是“加仓 696%”
    bk = {"KIC": _eff({"2026-03-31": (20338, 4210.32), "2026-06-30": (582061, 178.24)}),
          "TEMASEK": _eff({"2026-03-31": (56071, 4210.32), "2026-06-30": (1710363, 178.24)})}
    assert build.detect_splits(bk)["X"][0][2] == 25.0             # 不是 30：两家都顺便多买了一些
    crwd = {"KIC": _eff({"2026-06-30": (173241, 763.14), "2026-09-30": (695596, 264.75)})}
    assert build.detect_splits(crwd)["X"][0][2] == 4.0            # 只有一家持有也认得出
    # 刚好卖掉一半 / 买成两倍、但股价没跳：是真买卖，不是拆股
    vail = {"NBIM": _eff({"2025-12-31": (309531, 132.80), "2026-06-30": (155358, 136.15)})}
    three_m = {"KIC": _eff({"2026-06-30": (199959, 161.91), "2026-09-30": (401788, 164.15)})}
    assert build.detect_splits(vail) == {} and build.detect_splits(three_m) == {}
    r = build.diff(three_m["KIC"]["2026-06-30"], three_m["KIC"]["2026-09-30"])[0]
    assert r["t"] == "ADD" and r["est"] > 0
    prev = {("K", ""): ["K", 1000.0, 1_000_000.0]}
    curr = {("K", ""): ["K", 7000.0, 2_100_000.0]}                # 股数 ×7、价格 ÷3.3：像拆股，但常见倍数都对不上
    r = build.diff(prev, curr)[0]
    assert r["t"] == "SPLIT" and r["est"] is None and r["pct"] is None and r["split"] is None
    # Amphenol 2026 年 9 月 1 拆 2：只有韩国 KIC 一家，股数 ×1.95、价格 ×0.48 → 认得出
    aph = {"KIC": _eff({"2026-06-30": (100000, 160.0), "2026-09-30": (195100, 76.5)})}
    assert build.detect_splits(aph)["X"][0][2] == 2.0
    # Texas Pacific Land 2025 年 12 月 1 拆 3，但 KIC 股数正好 ×2.0：分不出“1 拆 2”还是“1 拆 3 再卖三分之一” → 看不准，不估金额
    tpl = {"KIC": _eff({"2025-09-30": (1000, 933.64), "2025-12-31": (2000, 287.6)})}
    assert build.detect_splits(tpl) == {}
    r = build.diff(tpl["KIC"]["2025-09-30"], tpl["KIC"]["2025-12-31"])[0]
    assert r["t"] == "SPLIT" and r["split"] is None and r["est"] is None
    # 股价暴涨后基金高位卖出（Sandisk、Bloom Energy）：不是合股
    snd = {"T": _eff({"2026-03-31": (100000, 60.0), "2026-06-30": (43000, 214.7)})}
    assert build.detect_splits(snd) == {}
    assert build.diff(snd["T"]["2026-03-31"], snd["T"]["2026-06-30"])[0]["t"] == "TRIM"
    # 软件股大跌、几家基金顺势加仓约一半：不是 3 股变 2 股
    wday = {"A": _eff({"2025-12-31": (1000, 240.0), "2026-03-31": (1430, 140.0)}),
            "B": _eff({"2025-12-31": (2000, 240.0), "2026-03-31": (3300, 140.0)})}
    assert build.detect_splits(wday) == {}


def test_review2_13d_order_when_cusip_and_vehicle():
    """第二轮自我审查：按申报先后比较、老事件日不进时间线的老位置、不同 CUSIP 不互相比、小数份额要持股 ≥20%。"""
    def e(fd, ev, sh, pct, cusip="C1", form="SCHEDULE 13G/A", name="X CORP"):
        return {"kind": "13G", "fund": "KIA", "form": form, "fd": fd, "event_date": ev, "amend": form.endswith("/A"),
                "issuer": {"cik": "1", "cusip": cusip, "name": name}, "persons": [{"name": "K", "shares": sh, "pct": pct}]}
    ev = {"a": e("2025-02-10", "2024-12-31", 6e6, 6.0, form="SCHEDULE 13G"),
          "b": e("2026-01-21", "2022-07-29", 4e6, 4.0)}            # 事件日写成几年前
    rows = {r["acc"]: r for r in build.ownership_rows(ev, {}, {}, {})}
    assert rows["b"]["dir"] == "BELOW5" and rows["b"]["prev"]["shares"] == 6e6
    assert rows["b"]["when"] == "2026-01-21" and rows["a"]["when"] == "2024-12-31"
    ev2 = {"a": e("2025-02-10", "2024-12-31", 6e6, 6.0, form="SCHEDULE 13G"),
           "b": e("2025-08-10", "2025-06-30", 9e6, 7.0, cusip="C2")}  # 另一类股票
    rows2 = {r["acc"]: r for r in build.ownership_rows(ev2, {}, {}, {})}
    assert rows2["b"]["prev"] is None and rows2["b"]["dir"] == "UNKNOWN"
    rogers = own(issuer={"name": "Rogers Corp"}, shares=1234567.5, pct=6.1, prev=prev(1e6, 5.2), d_shares=234567.5,
                 d_pct=0.9)
    assert insight.guess_13(rogers)["k"] == "BULL"                # 普通公司：股数带小数也不当成基金
    f4 = {"codes": [{"c": "P"}], "net_shares": 1000.5, "after": 50000.5, "issuer": {"name": "Overland Advantage"},
          "txs": []}
    assert insight.guess_f4(f4)["k"] == "BULL" and insight.guess_f4(f4, known_vehicle=True)["k"] == "FUNDCALL"


def test_review2_ref_price_and_rebalance_after_split():
    idx = {"C": [(dt.date(2026, 3, 31), 1472.41, "KIC"), (dt.date(2026, 6, 30), 301.71, "KIC")]}
    steps = [("2026-03-31", "2026-06-30", 10.0)]
    assert build.ref_price(idx, "C", dt.date(2026, 5, 1), steps) is None          # 中间隔着拆股：不估
    assert build.ref_price(idx, "C", dt.date(2026, 7, 10), steps)[1] == 301.71
    assert build.ref_price(idx, "C", dt.date(2026, 12, 1), steps) is None         # 超过 100 天：不估
    # 拆股后顺便卖了一些：价格要乘回倍数才能判断“涨多了卖一点”
    row = {"t": "TRIM", "pct": -20.4, "w": 2.0, "prev": 2457794, "pxp": 1215.08, "px": 301.71, "split": 10.0,
           "name": "KLA CORP"}
    ctx = {"tot_p": 2457794 * 1215.08 / 0.02, "median": None, "index_like": False}
    g = insight.guess_13f(row, ctx)
    assert g["k"] == "REBAL" and "涨了 148%" in g["why"]           # 1215 → 3017（拆股前口径），不是“跌了 75%”


def test_review2_form4_amendment_supersedes_original():
    base = {"kind": "F4", "fund": "GIC", "form": "4", "fd": "2026-10-06", "period": "2026-10-02",
            "issuer": {"cik": "9", "name": "Medline Inc."},
            "txs": [{"date": "2026-10-02", "code": "S", "ad": "D", "shares": 100.0, "price": 35.0, "after": 900.0}]}
    amend = dict(base, form="4/A", fd="2026-10-20",
                 txs=[{"date": "2026-10-02", "code": "S", "ad": "D", "shares": 120.0, "price": 35.0, "after": 880.0}])
    rows = build.insider_rows({"o": base, "a": amend}, {})
    assert [r["acc"] for r in rows] == ["a"] and rows[0]["net_shares"] == -120.0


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


def test_review2_flow_band_is_capped():
    """KIC 某季股数变化很分散（MAD≈20）：减持一半不能算“跟着整体一起变”。"""
    ctx = {"tot_p": 1e6, "median": -2.0, "mad": 20.0, "index_like": True, "up_share": 0.35, "down_share": 0.58}
    row = {"t": "TRIM", "pct": -33.0, "w": 2.0, "prev": 100, "pxp": 100.0, "px": 100.0, "name": "MICRON"}
    assert insight.guess_13f(row, ctx)["k"] == "TRIM"
    row2 = dict(row, pct=-6.0)
    assert insight.guess_13f(row2, ctx)["k"] == "FLOW"
