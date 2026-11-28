"""推测“它在做什么”：给每一笔加减仓配一句推测，再给每家基金写几句画像。

这些都是按下面写死的规则推测的，不是基金自己说的，也不是预测股价。每条推测是一个 dict：
  k     类别：BULL 看好加码 / NEWBUY 新买入 / FOLLOW 按比例认购新股 / INVEST 协议认购 / INFLUENCE 想影响公司 /
        DEAL 收购合并 / TRIM 减一些 / BEAR 大幅减 / EXIT 退出 / TAKEOVER 公司被收购 / REBAL 再平衡 /
        FLOW 跟着整体变 / INDEX 跟指数 / PASSIVE 基金没动 / SPLIT 拆股 / ROUTINE 例行 / COMP 获授 /
        CONVERT 行权转换 / OPTION 期权 / OTHER 其他 / UNKNOWN 看不出
  zh    给人看的短标签
  why   为什么这么猜（用申报里的数字说话）
  conf  把握：强（交易本身就说明问题，例如 Form 4 市场买入）/ 中 / 弱（几种可能都说得通）
  tone  up / down / flat / deal，网页上的颜色
网页 index.html 的“怎么推测的”用大白话写了同一套规则，改这里要一起改那边。
"""
from __future__ import annotations

import math
import re
import statistics

INDEX_LIKE_MIN = 300        # 13F 持股 ≥ 300 只：当作“像指数基金一样分散”
MEDIAN_MIN = 30             # 两期都持有的股票 ≥ 30 只才算“整体平均变化”
# 常见的拆股倍数（1 拆 k）；合股（k 合 1）的倍数五花八门，多列一些。
# 少见的拆股倍数（6、8、30、40）不放进来：放了反而会把“1 拆 25 + 基金顺便多买了 15%”错认成 1 拆 30。
SPLIT_FORWARD = (1.5, 2, 3, 4, 5, 10, 15, 20, 25, 50, 100)
SPLIT_REVERSE = (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)
SPLIT_CANDS = tuple(float(k) for k in SPLIT_FORWARD) + tuple(1.0 / k for k in SPLIT_REVERSE)


def _n(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return x if (math.isfinite(x) and abs(x) <= 1e15) else None


def money(v, signed=False) -> str:
    """$1.23亿 / $345万 / $9,800（和网页的 usd() 一样）。"""
    v = _n(v)
    if v is None:
        return "—"
    s = "-" if v < 0 else ("+" if signed and v > 0 else "")
    a = abs(v)
    if a >= 1e8:
        t = f"{a / 1e8:,.{0 if a >= 1e10 else 2}f}亿"
    elif a >= 1e4:
        t = f"{a / 1e4:,.{0 if a >= 1e6 else 1}f}万"
    else:
        t = f"{a:,.0f}"
    return f"{s}${t}"


def shares(v) -> str:
    v = _n(v)
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:,.2f}亿"
    if a >= 1e4:
        return f"{v / 1e4:,.{0 if a >= 1e6 else 1}f}万"
    return f"{v:,.0f}"


def _pc(v, d=2) -> str:
    return f"{v:.{d}f}%"


def g(k, zh, why, conf, tone, **extra) -> dict:
    out = {"k": k, "zh": zh, "why": why.strip(), "conf": conf, "tone": tone}
    out.update({a: b for a, b in extra.items() if b is not None})
    return out


# ======================= 拆股 =======================
def split_factor(share_ratio, tol=0.01):
    """13D/13G 用（没有价格）：股数几乎正好变成常见的 k 倍（±tol）就返回 k，否则 None。

    调用方自己保证持股比例没变（比例不变、股数变了 k 倍才像拆股）。13F 的拆股用 build.detect_splits（所有基金一起看）。
    """
    r = _n(share_ratio)
    if not r or r <= 0:
        return None
    best = None
    for f in SPLIT_CANDS:
        dr = abs(r / f - 1)
        if dr <= tol and (best is None or dr < best[0]):
            best = (dr, f)
    return best[1] if best else None


def split_txt(f) -> str:
    f = _n(f)
    if not f:
        return "拆股/合股"
    return f"1 拆 {f:g}" if f >= 1 else f"{1 / f:g} 合 1"


def looks_like_split(share_ratio, price_ratio, pre_price=None) -> bool:
    """认不准倍数，但股数和每股价格反方向大变：股数 ×1.8 以上、同时价格 ÷2.5 以上（或反过来）。多半是拆股/合股。

    价格门槛 2.5 倍：股价跌一半、基金同时买成 3 倍这种真买卖（UWM、Stride）不会被误当成拆股；
    Texas Pacific Land 这种（基金股数 ×2.0、价格 ÷3.2）说不准是“1 拆 2 再大跌”还是“1 拆 3 再卖掉三分之一”，就标看不准。
    同样的常识：拆之前每股 ≥ $30 才像拆股，≤ $10 才像合股（Sandisk、Bloom Energy 是股价暴涨后基金卖出，不是合股）。
    """
    r, pr, pp = _n(share_ratio), _n(price_ratio), _n(pre_price)
    if not r or not pr:
        return False
    fwd = r >= 1.8 and pr <= 1 / 2.5 and (pp is None or pp >= 30)
    rev = r <= 1 / 1.8 and pr >= 2.5 and (pp is None or pp <= 10)
    return fwd or rev


_SUFFIX = {"INC", "CORP", "CORPORATION", "CO", "COS", "LTD", "LIMITED", "PLC", "HOLDINGS", "HOLDING", "HLDGS", "HLDG",
           "HLDNGS", "NEW", "DEL", "THE", "GROUP", "GRP", "SA", "NV", "AG", "SE", "LLC", "LP", "CL", "CLASS", "COM",
           "ORD", "SHS", "ADR", "SPONSORED", "A", "B", "C"}


def name_key(name) -> str:
    """同一家公司的不同代码/不同类别股票，用名字认出来：去掉标点、空格和 INC / CORP / HOLDINGS / CL A 这类词。

    EXXON MOBIL CORP 和 EXXONMOBIL HOLDINGS CORP → EXXONMOBIL；ALPHABET INC 的 A 股和 C 股 → ALPHABET。
    """
    toks = re.sub(r"[^A-Z0-9 ]", " ", str(name or "").upper()).split()
    return "".join(t for t in toks if t not in _SUFFIX)


# ======================= 13D 第 4 项（交易目的）里的关键词 =======================
_PHRASES = [
    ("deal", "合并协议", r"agreement and plan of merger|merger agreement|plan of merger"),
    ("deal", "要约收购", r"tender offer"),
    ("deal", "私有化", r"going[- ]private|take[- ]private|rule 13e-3"),
    ("deal", "业务合并协议", r"business combination agreement"),
    ("board", "派董事/董事会席位",
     r"board observer|board seat|right to (?:nominate|designate|appoint)"
     r"|(?:nominat|designat|appoint)\w*\s+(?:\S+\s+){0,5}?(?:directors?|members? of the board)\b"),
    ("invest", "认购/投资协议",
     r"subscription agreement|investment agreement|securities purchase agreement|stock purchase agreement"
     r"|share purchase agreement|private placement"),
]
_PHRASES = [(grp, zh, re.compile(p, re.I)) for grp, zh, p in _PHRASES]
_NEG = re.compile(r"\b(?:no|not|none|nor|neither)\b[^.;]{0,80}\b(?:plans?|proposals?|intentions?|agreements?)\b"
                  r"|\bexcept as\b|\bother than as\b", re.I)
# “没有董事席位、只有一个无投票权的观察员”这种不算派董事
_NO_BOARD = re.compile(r"\bno (?:board|director)|\bwithout (?:any )?(?:board|director)|\bnon-voting (?:board )?observer", re.I)
# 合并已经完成（过去式），而不是“预计/将会完成”
_DONE = re.compile(r"\bconsummated\b|\bcompleted the\b|\bmerged with and into\b|\b(?:was|were|has been|have been) completed\b",
                   re.I)
_NOT_YET = re.compile(r"\b(?:expected|anticipated|will|would|shall|intends?)\b")   # 只认小写：May 2 是日期
_SENT = re.compile(r"(?<=[.;])\s+(?=[A-Z(“\"])")


def deal_hits(text) -> list[dict]:
    """在 13D 的交易目的原文里找“收购 / 派董事 / 认购”的说法。否定句（“没有任何计划……”）不算。

    合并协议那句如果是过去式（已经完成），标成“合并已完成”，和“签了合并协议”分开。
    """
    if not isinstance(text, str) or not text.strip():
        return []
    out, seen = [], set()
    for sent in _SENT.split(text):
        if _NEG.search(sent):
            continue
        for grp, zh, rx in _PHRASES:
            m = rx.search(sent)
            if grp == "board" and m and _NO_BOARD.search(sent):
                continue
            if grp == "deal" and m and _DONE.search(sent) and not _NOT_YET.search(sent):
                zh = "合并已完成"
            if m and zh not in seen:
                seen.add(zh)
                s = " ".join(sent.split())
                a = max(0, m.start() - 90)
                out.append({"grp": grp, "zh": zh, "quote": ("…" if a else "") + s[a:a + 240] + ("…" if len(s) > a + 240 else "")})
    return out


# ======================= 基金份额（私募信贷 / BDC）和 ETF =======================
_VEHICLE = re.compile(r"\bBDC\b|PRIVATE CREDIT|DIRECT LENDING|\bLENDING\b|SENIOR CREDIT|INCOME FUND"
                      r"|CREDIT (?:PARTNERS|INCOME|FUND|INVESTMENTS|OPPORTUNITIES|STRATEGIES)|\bFUND\b", re.I)
_ETF = re.compile(r"\b(?:ISHARES|SPDR|VANGUARD|INVESCO QQQ|SELECT SECTOR|PROSHARES|WISDOMTREE|DIREXION|"
                  r"SCHWAB STRATEGIC|GLOBAL X|VANECK|ETF|EXCHANGE TRADED|INDEX FDS)\b", re.I)


def is_etf(name) -> bool:
    return isinstance(name, str) and bool(_ETF.search(name))


def vehicle_reason(name, *nums, pct=None, known=False) -> str | None:
    """被投的“公司”其实是一只基金（私募信贷、BDC）？是的话返回理由。

    依据：名字里有 BDC / Private Credit / Lending 之类；或者在大股东公告里已经认出来（known）；
    或者份额带小数、而且它持有 20% 以上（当基石投资人）。光看小数不够：挪威基金报普通公司的股数也偶尔带小数。
    """
    m = _VEHICLE.search(name) if isinstance(name, str) else None
    if m:
        return f"名字里有“{m.group(0)}”"
    if known:
        return "它的大股东公告里已经认出这是一只基金（份额带小数、它持有一大半）"
    if _n(pct) is not None and pct >= 20 and any((x := _n(v)) is not None and abs(x - round(x)) > 1e-6 for v in nums):
        return f"份额带小数（基金按净值发份额才会这样，上市公司的股票没有小数），而且它持有 {pct:g}%"
    return None


# ======================= 13D / 13G =======================
def guess_13(r: dict, cap_pct=None, prev_hits=()) -> dict:
    """r = build.ownership_rows 的一行（已经和上一份比过）。prev_hits = 上一份 13D 原文里已经出现过的关键词。"""
    kind, dirn = r.get("kind"), r.get("dir")
    prev = r.get("prev") or {}
    sh, pct = _n(r.get("shares")), _n(r.get("pct"))
    psh, ppct = _n(prev.get("shares")), _n(prev.get("pct"))
    d_sh, d_pct = _n(r.get("d_shares")), _n(r.get("d_pct"))
    ratio = (d_sh / psh) if (d_sh is not None and psh) else None
    move = f"（{_pc(ppct)} → {_pc(pct)}）" if (ppct is not None and pct is not None) else ""
    zero = sh == 0 or pct == 0

    if dirn == "SPLIT":
        k = r.get("split") or 0
        res = g("SPLIT", "拆股/合股，不是买卖",
                f"股数变成原来的 {k:g} 倍，比例几乎没变{move}：多半是公司拆股或合股。"
                "也可能是按比例认购了大量新股，金额先不估，请看原文。", "中", "flat")
    elif dirn == "PASSIVE" or (dirn == "BELOW5" and d_sh == 0):
        why_co = "公司回购注销了股票、总股数变少" if (d_pct or 0) > 0 else "公司发了新股、总股数变多，比例被摊薄"
        res = g("PASSIVE", "基金没动（公司股本变化）",
                f"股数没变（{shares(sh)} 股），比例{move}变了：是{why_co}，基金自己没有买卖。"
                + ("降到 5% 以下以后不用再公告。" if dirn == "BELOW5" else ""), "强", "flat")
    elif dirn == "SAME":
        res = g("ROUTINE", "例行更新，没有动作", "股数和比例都和上一份一样：13G 每年至少要更新一次，这是例行申报。", "强", "flat")
    elif dirn == "UNKNOWN":
        res = g("UNKNOWN", "看不出方向",
                "旧式文本申报，数字没读出来，请看原文。" if (sh is None and pct is None)
                else "这是修正申报，但库里没有它的上一份（可能在两年以前），比不出是加还是减。", "—", "flat")
    elif dirn in ("NEW", "UP") and (veh := vehicle_reason((r.get("issuer") or {}).get("name"), sh, psh, pct=pct)):
        if dirn == "NEW":
            res = g("FUNDCALL", "投资一只私募信贷/基金（当大股东）",
                    f"{veh}：这家其实是一只基金（多半是私募信贷 / BDC，专门放贷收利息），它一上来就持有 "
                    f"{_pc(pct) if pct is not None else '—'}，是基石投资人。这是在配置“放贷收利息”这类资产，"
                    "不是看好某一家上市公司。", "中", "up")
        else:
            res = g("FUNDCALL", "向基金按承诺缴款",
                    f"{veh}：这家其实是一只基金（多半是私募信贷 / BDC）。这类基金按约定分批向投资人“要钱”，"
                    f"它按承诺交钱，所以份额越来越多（这次多了 {ratio:.0%}{move}）。"
                    "说明它在持续加码这类资产，不是在市场上挑股票。" if ratio is not None else
                    f"{veh}：这家其实是一只基金，份额增加多半是按承诺分批缴款。", "中", "up")
    elif dirn == "NEW":
        if kind == "13D":
            res = g("INFLUENCE", "新进 5% 以上，想影响公司",
                    "第一次申报就用 13D（不是被动投资者用的 13G）：买进来不只是赚差价，"
                    "可能要派董事、提要求或参与交易。", "中", "up")
        elif str(r.get("rule") or "").endswith("13d-1(d)"):
            res = g("ROUTINE", "上市前就持有",
                    "按 13d-1(d) 申报：这类股东通常是公司上市前就入股的（例如 IPO 前投资），不一定是最近新买的。", "中", "flat")
        else:
            res = g("NEWBUY", "看好（新买入大笔）",
                    f"第一次超过 5%（现在 {_pc(pct) if pct is not None else '—'}）：被动的财务投资，"
                    "愿意买到 5% 以上通常说明看好这家公司。", "中", "up")
    elif dirn == "UP":
        if ratio is not None and ratio >= 0.10 and d_pct is not None and ppct and abs(d_pct) < max(0.5, ppct * 0.05):
            res = g("FOLLOW", "按比例认购新股（支持公司融资）",
                    f"股数多了 {ratio:.0%}，但比例几乎没变{move}：多半是公司发了新股，它跟着按比例买，"
                    "保持原来的持股比例——等于在出钱支持公司融资。"
                    + ("" if kind == "13D" else "也可能是这类股票的总数变了（例如别的类别的股票转换过来），看原文确认。"),
                    "中" if kind == "13D" else "弱", "up")
        elif ratio is not None:
            big = ratio >= 0.5
            res = g("BULL", "大幅加仓（看好）" if big else "加仓（看好）",
                    f"股数多了 {ratio:.0%}{move}：愿意继续加钱，通常是看好。", "中", "up")
        else:
            res = g("BULL", "加仓（看好）", f"比例上升{move}（股数没读出来）。", "弱", "up")
        notes = []
        if ppct is not None and pct is not None:
            if ppct < 10 <= pct:
                notes.append("超过 10%：从此每次买卖都要在 2 个工作日内报 Form 4")
            if ppct < 20 <= pct:
                notes.append("超过 20%：会计上通常算“有重大影响”的联营投资")
            if ppct < 50 <= pct:
                notes.append("超过 50%：控股了")
        if cap_pct and pct is not None and pct >= cap_pct * 0.9:
            notes.append(f"这家基金对单一公司有 {cap_pct:g}% 的上限，已经接近上限")
        if notes:
            res["why"] += " " + "；".join(notes) + "。"
    elif dirn in ("DOWN", "BELOW5"):
        if zero:
            res = g("EXIT", "全部退出",
                    "持股降到 0：要么卖光了，要么公司被收购、股票被换成了现金或别的股票（申报里分不出来，看原文）。",
                    "弱", "down")
        elif dirn == "BELOW5":
            res = g("TRIM", "降到 5% 以下（多半在退出）",
                    f"比例{move}降到 5% 以下：以后再卖就不用公告了，后面的动作只能等 13F 才看得到。"
                    "降到 5% 以下通常是在逐步退出。", "中", "down")
        elif ratio is not None and ratio <= -0.5:
            res = g("BEAR", "大幅减持",
                    f"股数少了 {-ratio:.0%}{move}：看淡了或者获利了结——申报里看不出是哪一种。", "中", "down")
        elif ratio is not None:
            res = g("TRIM", "减持一部分",
                    f"股数少了 {-ratio:.0%}{move}：常见原因是获利了结、控制单一股票的仓位或调仓。", "中", "down")
        else:
            res = g("TRIM", "减持", f"比例下降{move}（股数没读出来）。", "弱", "down")
    else:
        res = g("UNKNOWN", "看不出方向", "", "—", "flat")

    # 13G ↔ 13D 换表：身份变化本身就是信号
    prev_form = str(prev.get("form") or "").upper()
    if kind == "13D" and "13G" in prev_form:
        res.update(k="INFLUENCE", zh="从被动改成积极（13G→13D）")
        res["why"] = ("上一份是被动投资者的 13G，这一份改用 13D：说明它不再只是财务投资，"
                      "可能要派董事、推动交易或参与收购。" + res["why"])
        res["conf"] = "中"
    elif kind == "13G" and "13D" in prev_form:
        res["why"] = "上一份是 13D，这一份改回被动的 13G：不再打算影响公司，回到纯财务投资。" + res["why"]

    # 13D 第 4 项：基金自己写的交易目的
    hits = deal_hits(r.get("purpose")) if kind == "13D" else []
    if hits:
        old = set(prev_hits or ())
        new = [h for h in hits if h["zh"] not in old]
        res["hits"] = hits
        if new:
            grps = {h["grp"] for h in new}
            said = "、".join(h["zh"] for h in new)
            if any(h["zh"] == "合并已完成" for h in new):
                res.update(k="DEAL", zh="收购/合并已完成（股票注销或换成现金）" if (res["tone"] == "down" or zero)
                           else "收购/合并已完成", tone="deal", conf="中")
            elif "deal" in grps:
                lab = ("公司被收购/合并（交出股份）" if res["tone"] == "down" or zero
                       else "参与收购/合并" if res["tone"] == "up" else "和收购/合并有关")
                res.update(k="DEAL", zh=lab, tone="deal", conf="中")
            elif "board" in grps:
                res.update(k="INFLUENCE", zh="要派董事/进董事会", conf="中")
            elif res["tone"] == "up":
                res.update(k="INVEST", zh="直接向公司认购新股", conf="中")
            res["why"] = f"13D 第 4 项（基金自己写的交易目的）提到：{said}。" + res["why"]
        else:
            res["why"] += f" 原文仍提到{'、'.join(h['zh'] for h in hits)}，但上一份也提到过，多半是以前签的协议。"
    return res


# ======================= Form 4 =======================
def guess_f4(r: dict, known_vehicle=False) -> dict:
    codes = {str(c.get("c") or "") for c in r.get("codes") or [] if isinstance(c, dict)}
    net = _n(r.get("net_shares")) or 0
    after = _n(r.get("after"))
    before = (after - net) if after is not None else None
    ratio = (net / before) if before else None
    pr = [(t["shares"], t["price"]) for t in r.get("txs") or []
          if isinstance(t, dict) and t.get("code") in ("P", "S") and _n(t.get("shares")) and _n(t.get("price"))]
    avg = (sum(s * p for s, p in pr) / sum(s for s, _ in pr)) if pr else None
    at = f"，均价约 ${avg:,.2f}" if avg else ""
    veh = vehicle_reason((r.get("issuer") or {}).get("name"), known=known_vehicle)
    if "P" in codes and net > 0 and veh:
        usd = _n(r.get("net_usd"))
        return g("FUNDCALL", "向基金按承诺缴款",
                 f"{veh}：这家其实是一只基金（多半是私募信贷 / BDC）。这次“买入”{money(usd) if usd else ''}"
                 "多半是基金按约定向投资人要钱（capital call），它按承诺交钱——不是在市场上挑股票，"
                 "但说明它在持续往这类资产里放钱。", "中", "up")
    if "P" in codes and net > 0:
        return g("BULL", "自己掏钱买入（看好）",
                 f"交易代码 P：真金白银买入 {shares(net)} 股{at}。这是最直接的看好信号"
                 "（P 也可能是私下直接向公司认购）。", "强", "up")
    if "S" in codes and net < 0:
        if after == 0:
            return g("EXIT", "全部卖光", f"交易代码 S：卖出 {shares(-net)} 股{at}，卖完后持股为 0。", "强", "down")
        part = f"（约占原来持股的 {-ratio:.0%}）" if ratio is not None else ""
        big = ratio is not None and ratio <= -0.5
        return g("BEAR" if big else "TRIM", "大幅卖出" if big else "卖出一部分（套现）",
                 f"交易代码 S：在市场上卖了 {shares(-net)} 股{part}{at}。卖是事实，"
                 "但为什么卖（获利了结、要用钱、看淡）申报里看不出来。", "中", "down")
    if net < 0 and after == 0 and codes and codes <= {"D", "J", "F"}:
        return g("TAKEOVER", "持股归零（多半是公司被收购）",
                 "不是在市场上卖的（交回给公司/其他方式），而且之后持股为 0："
                 "常见于公司被收购、股票按合并协议换成了现金。请看原文脚注确认。", "弱", "down")
    if codes and codes <= {"A"}:
        return g("COMP", "获授股份，不是自己买的", "交易代码 A：公司授予的股份（多半是派驻董事拿的报酬），不算看好或看空。", "中", "flat")
    if codes & {"M", "X", "C"} and not codes & {"P", "S"}:
        return g("CONVERT", "行权/转换", "期权行权或证券转换：只是换个形式持有，不算看好或看空。", "中", "flat")
    if "J" in codes:
        return g("OTHER", "其他方式（看原文）", "交易代码 J：例如基金内部转移、交易安排，要看原文脚注才知道。", "弱", "flat")
    if "G" in codes:
        return g("OTHER", "赠与", "交易代码 G：赠与，不是买卖。", "中", "flat")
    if net > 0:
        return g("OTHER", "股数增加（不是市场买入）", "股数增加了，但不是市场买入，要看原文。", "弱", "flat")
    if net < 0:
        return g("OTHER", "股数减少（不是市场卖出）", "股数减少了，但不是市场卖出，要看原文。", "弱", "flat")
    return g("ROUTINE", "没有净变化", "这份申报里买卖相抵，没有净变化。", "中", "flat")


# ======================= 13F =======================
def quarter_context(prev: dict, curr: dict, splits: dict | None = None) -> dict:
    """一家基金一个季度的“整体”情况：两期都持有的股票股数变化的中位数、分散程度。

    prev / curr = build.effective() 的一期 {(cusip, pc): [name, shares, value]}。
    """
    tot_p = sum(v[2] for k, v in prev.items() if k[1] == "")
    tot_c = sum(v[2] for k, v in curr.items() if k[1] == "")
    chg = []
    for k, (_, sc, vc) in curr.items():
        if k[1] != "" or k not in prev:
            continue
        _, sp, vp = prev[k]
        if sp <= 0 or sc <= 0:
            continue
        f = (splits or {}).get(k[0]) or 1.0
        chg.append((sc - sp * f) / (sp * f) * 100)
    n_pos = sum(1 for k, v in curr.items() if k[1] == "" and v[1] > 0)
    weights = sorted((v[2] / tot_c * 100 for k, v in curr.items() if k[1] == "" and tot_c), reverse=True)
    ctx = {"tot_p": tot_p, "tot_c": tot_c, "n_pos": n_pos, "n_common": len(chg), "median": None, "mad": None,
           "up_share": None, "down_share": None, "index_like": n_pos >= INDEX_LIKE_MIN,
           "top10": round(sum(weights[:10]), 1) if weights else None,
           "top5": round(sum(weights[:5]), 1) if weights else None}
    if len(chg) >= MEDIAN_MIN:
        m = statistics.median(chg)
        ctx.update(median=round(m, 2), mad=round(statistics.median(abs(x - m) for x in chg), 2),
                   up_share=round(sum(1 for x in chg if x > 0.5) / len(chg), 3),
                   down_share=round(sum(1 for x in chg if x < -0.5) / len(chg), 3))
    return ctx


def guess_13f(row: dict, ctx: dict, takeover=False, partial=(False, False), ipo=0) -> dict:
    """row = build.diff() 的一行（pct 已按拆股调整），ctx = quarter_context()。

    takeover = 名单里其他持有它的基金同一季也都清仓了；partial = (上季, 本季) 的 13F 是否有部分持仓申请保密；
    ipo = 名单里同一季第一次报这只股票的基金有几家（之前谁的 13F 里都没有它），≥1 才有意义。
    """
    t, p, w = row.get("t"), _n(row.get("pct")), _n(row.get("w"))
    etf = is_etf(row.get("name"))
    if row.get("pc"):
        return g("OPTION", "期权（不一定代表方向）",
                 "看涨/看跌期权常被用来对冲，13F 里的“市值”是对应股票的市值，不代表它押了多少钱。", "弱", "flat")
    if t == "SPLIT" and not row.get("split"):
        return g("SPLIT", "多半是拆股/合股（倍数看不准）",
                 "股数和每股价格反方向大幅变化（股数多了好几倍、价格少了好几倍，或者反过来）：多半是拆股或合股，"
                 "但倍数说不准，所以加减了多少、金额都不估（宁缺毋错）。", "中", "flat")
    if t == "SPLIT":
        return g("SPLIT", "拆股/合股，不是买卖",
                 f"公司{split_txt(row.get('split'))}（名单里持有它的基金那一季股数都跳了同样的倍数、每股价格跟着反向变）："
                 "股数变了，但基金没有买卖。", "强", "flat")
    wp = (row["prev"] * row["pxp"] / ctx["tot_p"] * 100) if (row.get("pxp") and ctx.get("tot_p")) else None
    m, idx = ctx.get("median"), ctx.get("index_like")
    if t == "EXIT" and partial[1]:
        return g("UNKNOWN", "可能只是没公开",
                 "本季的 13F 有一部分持仓申请了保密、没放进表里：这只“不见了”可能只是没公开，不一定是卖了。", "弱", "flat")
    if t == "NEW" and partial[0]:
        return g("UNKNOWN", "可能早就持有",
                 "上季的 13F 有一部分持仓申请了保密：这只“新出现”可能上季就有，只是没公开。", "弱", "flat")
    if etf and t in ("NEW", "EXIT"):
        return g("ETF", "新买 ETF（整体配置）" if t == "NEW" else "卖光 ETF（整体配置）",
                 "这是 ETF（一篮子股票）：买卖它通常是调整整体仓位或某个板块的比重，不是挑某一家公司。",
                 "中", "up" if t == "NEW" else "down")
    if t == "NEW" and ipo:
        many = f"名单里有 {ipo} 家基金这一季第一次报这只股票，之前谁的 13F 里都没有它" if ipo >= 2 else \
            "之前名单里谁的 13F 里都没有它（连什么都买一点的指数型基金也没有）"
        return g("IPO", "新出现在美股名单里（新上市/改在美国挂牌）",
                 f"{many}：多半是这一季才变成美国上市的股票——新上市的公司，或者外国大公司改成在美国直接挂牌"
                 "（例如阿斯利康、道达尔）。13F 只报美国上市的股票，所以它可能早就持有（上市前投的、或在别的交易所买的），"
                 "现在才出现在 13F 里，不一定是这季新买的。"
                 + (f"现在占组合 {w:.2f}%。" if w is not None else ""), "中", "up")
    if t == "NEW":
        if idx and w is not None and w < 0.05:
            return g("INDEX", "新进的小仓位（多半跟指数）",
                     f"只占组合 {w:.3f}%：像指数基金一样什么都买一点的基金，这种小仓位多半是新上市或新纳入指数的股票，被动买入。",
                     "中", "flat")
        if w is not None and w >= 1:
            return g("NEWBUY", "重仓新买（明显看好）", f"一上来就占组合 {w:.2f}%：不是随便买一点，是认真看好。", "中", "up")
        return g("NEWBUY", "新买入（看好）", f"新建仓，占组合 {w:.2f}%。" if w is not None else "新建仓。", "弱", "up")
    if t == "EXIT":
        if takeover:
            return g("TAKEOVER", "多半是公司被收购/退市",
                     "名单里其他持有它的基金同一季也都清仓了：通常是公司被收购或退市，股票没了，不是看空。", "中", "flat")
        if idx and wp is not None and wp < 0.05:
            return g("INDEX", "清掉小仓位（多半跟指数）",
                     f"上季只占组合 {wp:.3f}%：多半是被剔除出指数或公司被收购，不代表看法。", "弱", "flat")
        if idx and wp is not None and wp >= 0.1:
            return g("EXIT", "整只卖光一家大公司（指数型基金少见）",
                     f"上季还占组合 {wp:.2f}%。什么都买一点的基金很少把一家大公司整个卖光，常见原因是："
                     "被道德/责任投资规则排除（例如挪威基金有道德委员会，会公布排除名单），或者公司被收购、换了代码。值得查一下新闻。",
                     "弱", "down")
        if wp is not None and wp >= 0.5:
            return g("EXIT", "清掉重仓股", f"上季还占组合 {wp:.2f}%，这季全部卖光：不再看好，或者获利了结。", "中", "down")
        return g("EXIT", "清仓", "这季全部卖光（也可能是公司被收购，看新闻确认）。", "弱", "down")
    if p is None:
        return g("UNKNOWN", "看不出", "", "—", "flat")
    rel = (p - m) if m is not None else None
    # “跟着整体走”的范围：中位数上下 2.5 倍 MAD，但最多 ±8 个百分点——这些基金都在主动买卖，
    # 范围放太宽（KIC 某季算出来是 ±50）会把“减掉一半”也说成跟整体走（第二轮审查发现）
    band = min(8.0, max(3.0, 2.5 * (ctx.get("mad") or 0)))
    same_way = max(ctx.get("up_share") or 0, ctx.get("down_share") or 0) >= 0.6
    split_note = f"（已按{split_txt(row['split'])}调整）" if row.get("split") else ""
    if rel is not None and abs(rel) <= band and (idx or same_way):
        return g("FLOW", "跟着整体一起变",
                 f"这只 {p:+.1f}%{split_note}，而这一季它大部分股票的股数都变了约 {m:+.1f}%："
                 "是整体资金进出或按比例调仓，不是专门看好/看淡这只。", "中", "flat")
    if etf:
        return g("ETF", "加仓 ETF（整体配置）" if t == "ADD" else "减仓 ETF（整体配置）",
                 f"股数 {p:+.0f}%。这是 ETF（一篮子股票）：买卖它通常是调整整体仓位或某个板块的比重，不是挑某一家公司。",
                 "中", "up" if t == "ADD" else "down")
    pxc, pxp = _n(row.get("px")), _n(row.get("pxp"))
    pr = (pxc * (row.get("split") or 1) / pxp) if (pxc and pxp) else None   # 拆股后的价格要乘回倍数才能和上季比
    chg = (pr - 1) if (pr and 0.2 <= pr <= 5) else None
    keep = (wp and w is not None and abs(w / wp - 1) <= 0.2)
    rel_txt = f"，比整体多 {rel:+.0f} 个百分点" if rel is not None else ""
    if t == "TRIM" and chg is not None and chg >= 0.2 and keep:
        return g("REBAL", "涨多了卖一点（再平衡）",
                 f"股价涨了 {chg:.0%}，它卖掉 {-p:.0f}%，让这只在组合里的比重保持在约 {w:.2f}%：控制仓位，不一定是看空。",
                 "中", "flat")
    if t == "ADD" and chg is not None and chg <= -0.2 and keep:
        return g("REBAL", "跌多了补一点（再平衡）",
                 f"股价跌了 {-chg:.0%}，它多买 {p:.0f}%，让比重保持在约 {w:.2f}%：按比例补仓/逢低买入。", "中", "up")
    if t == "ADD" and p >= 1000:
        return g("NEWBUY", "从几乎没有到大笔持有（看好）",
                 f"原来只有 {shares(row.get('prev'))} 股，现在 {shares(row.get('curr'))} 股：等于新买了一大笔。", "中", "up")
    if t == "ADD":
        big = p >= 50 or (rel is not None and rel >= 30)
        return g("BULL", "大幅加仓（看好）" if big else "加仓（看好）",
                 f"股数 {p:+.0f}%{split_note}{rel_txt}：专门多买了这只。", "中" if big else "弱", "up")
    if t == "TRIM":
        big = p <= -50
        return g("BEAR" if big else "TRIM", "大幅减仓" if big else "减仓",
                 f"股数 {p:+.0f}%{split_note}{rel_txt}：" + ("看淡了或者获利了结。" if big else "可能是获利了结或调仓。"),
                 "中" if big else "弱", "down")
    return g("UNKNOWN", "看不出", "", "—", "flat")


def apply_swaps(rows: list[dict]) -> int:
    """同一季、同一家公司（名字认）有几行一增一减：多半是换了证券代码（公司重组、合股）或换成另一类股票。

    合起来净额不到最大那一笔的 30%：几行都改成“换代码/换类别”，不当成买卖；否则只在理由里补一句合起来的净额。
    返回改了几行。
    """
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if not r.get("pc") and _n(r.get("est")) is not None and name_key(r.get("name")):
            groups.setdefault(name_key(r.get("name")), []).append(r)
    n = 0
    for grp in groups.values():
        if len(grp) < 2 or not (any(r["est"] > 0 for r in grp) and any(r["est"] < 0 for r in grp)):
            continue
        net = sum(r["est"] for r in grp)
        big = max(abs(r["est"]) for r in grp)
        lines = "、".join(f"{(r.get('name') or '')[:30]}（{r['cusip']}）{money(r['est'], True)}" for r in grp)
        if abs(net) <= 0.3 * big:
            for r in grp:
                r["guess"] = g("SWAP", "换了代码/换了股票类别，不是买卖",
                               f"同一家公司这一季有 {len(grp)} 行一增一减：{lines}，合起来净 {money(net, True)}。"
                               "多半是公司重组、合股换了新代码，或者换成同一家公司的另一类股票（例如 Alphabet 的 A 股和 C 股）。",
                               "中", "flat")
                n += 1
        else:
            for r in grp:
                r["guess"]["why"] += f" 同一家公司还有另一行反方向变了（{lines}），合起来净 {money(net, True)}。"
    return n


NOT_TRADES = ("IPO", "SWAP", "SPLIT", "OPTION", "TAKEOVER")    # 估算金额不代表它这季主动买卖了多少


def excess_usd(row: dict, ctx: dict):
    """比“跟着整体一起变”多买（正）或少买（负）的估算金额：用来找它专门挑出来的股票。"""
    est = _n(row.get("est"))
    if est is None or row.get("pc") or row.get("t") == "SPLIT" or (row.get("guess") or {}).get("k") in NOT_TRADES:
        return None
    m = ctx.get("median")
    if row.get("t") in ("NEW", "EXIT") or m is None or not row.get("prev"):
        return est
    base = row["prev"] * (row.get("split") or 1)
    return round(est - base * m / 100 * (row.get("px") or 0))


def quarter_summary(ctx: dict, rows: list[dict]) -> str:
    """一季一句话：整体是新钱进来还是在撤，净买卖多少，组合市值变化里多少是股价带来的。"""
    stock = [r for r in rows if not r.get("pc")]
    net = sum(r["est"] for r in stock if _n(r.get("est")) is not None and (r.get("guess") or {}).get("k") not in NOT_TRADES)
    newly = sum(r["est"] for r in stock if (r.get("guess") or {}).get("k") == "IPO" and _n(r.get("est")))
    parts = []
    m = ctx.get("median")
    if m is not None and (ctx.get("index_like") or max(ctx.get("up_share") or 0, ctx.get("down_share") or 0) >= 0.6):
        if abs(m) >= 1 and (ctx.get("up_share") or 0) >= 0.6 and m > 0:
            parts.append(f"大部分股票（{ctx['up_share']:.0%}）都同步多买了约 {m:.1f}%，像是有新钱进来、按比例买")
        elif abs(m) >= 1 and (ctx.get("down_share") or 0) >= 0.6 and m < 0:
            parts.append(f"大部分股票（{ctx['down_share']:.0%}）都同步少了约 {-m:.1f}%，像是整体在抽走资金、按比例卖")
        elif abs(m) < 1:
            parts.append(f"大部分股票的股数基本没动（中位数 {m:+.1f}%）")
    if abs(net) < max(1e6, 0.002 * (ctx.get("tot_p") or 0)):
        parts.append("买卖大致相抵")
    else:
        parts.append(f"估算净{'买入' if net > 0 else '卖出'}约 {money(abs(net))}")
    dv = (ctx.get("tot_c") or 0) - (ctx.get("tot_p") or 0)
    if ctx.get("tot_p"):
        parts.append(f"美股组合市值 {money(ctx['tot_p'])} → {money(ctx['tot_c'])}"
                     f"（自己买卖约 {money(net, True)}，股价涨跌约 {money(dv - net - newly, True)}"
                     + (f"，新出现在美股名单里的约 {money(newly)}" if newly else "") + "）")
    return "；".join(parts) + "。"


# ======================= 一家基金的画像 =======================
def fund_story(fund: dict, own: list[dict], ins: list[dict], quarters: list[dict], today, q_latest=None, held=()) -> dict:
    """几句大白话：它是什么风格、最近一年在净买还是净卖、专门加码/减了哪些、有没有收购相关的动作。

    own / ins = 这家基金的 13D/G、Form 4 行（已带 guess）；quarters = 这家基金每季的 13F 对比（旧→新）。
    """
    import datetime as dt
    cutoff = (today - dt.timedelta(days=365)).isoformat()
    points: list[str] = []
    one: list[str] = []
    if quarters:
        last = quarters[-1]
        start = dt.date.fromisoformat(last["period"]) - dt.timedelta(days=366)
        q4 = [q for q in quarters if dt.date.fromisoformat(q["prev"]) >= start] or quarters[-1:]
        days = (dt.date.fromisoformat(last["period"]) - dt.date.fromisoformat(q4[0]["prev"])).days
        span = "最近一年" if days >= 330 else f"最近 {max(1, round(days / 91.3))} 个季度"
        c = last["ctx"]
        pts = f"最新 13F（{last['period']} 季末）：持有 {c['n_pos']} 只美股，市值 {money(c['tot_c'])}"
        if c.get("top10") is not None and c["n_pos"] > 10:
            pts += f"，前十大占 {c['top10']:.0f}%"
        if c["index_like"]:
            pts += "。像指数基金一样分散：单只股票的小幅加减多半是跟着整体走，要看比整体多买/少买得特别多的那些"
        elif (c.get("top5") or 0) >= 60 or c["n_pos"] <= 30:
            pts += "。高度集中：每一笔大动作都是认真的决定，值得细看"
        points.append(pts + "。")
        net = sum(q["net"] for q in q4)
        v0, v1 = q4[0]["ctx"]["tot_p"], q4[-1]["ctx"]["tot_c"]
        points.append(f"{span}（{q4[0]['prev']} → {q4[-1]['period']}）：估算自己净{'买入' if net >= 0 else '卖出'}"
                      f" {money(abs(net))}；美股组合市值 {money(v0)} → {money(v1)}，其余变化来自股价涨跌。")
        idx = last["ctx"]["index_like"]
        agg: dict[str, list] = {}
        etf_net = 0.0
        for q in q4:
            for r in q.get("_rows") or []:
                v = _n(r.get("xs") if idx else r.get("est"))
                if r.get("pc") or not v or (r.get("guess") or {}).get("k") in NOT_TRADES:
                    continue
                if is_etf(r.get("name")):
                    etf_net += _n(r.get("est")) or 0
                    continue
                a = agg.setdefault(name_key(r.get("name")) or r["cusip"], [r.get("name") or r["cusip"], 0])
                a[1] += v
        ranked = sorted(agg.values(), key=lambda x: x[1])
        lab = "比整体多买得最多" if idx else "加得最多"
        ups = [f"{n}（{money(v, True)}）" for n, v in reversed(ranked[-3:]) if v > 0]
        downs = [f"{n}（{money(v, True)}）" for n, v in ranked[:3] if v < 0]
        if ups:
            points.append(f"{lab}：" + "、".join(ups) + "。")
        if downs:
            points.append(("比整体少买/卖得最多：" if idx else "减得最多：") + "、".join(downs) + "。")
        fresh: dict[str, list] = {}
        for q in q4:
            for r in q.get("_rows") or []:
                if (r.get("guess") or {}).get("k") == "IPO" and _n(r.get("value")):
                    fresh.setdefault(name_key(r.get("name")) or r["cusip"], [r.get("name") or r["cusip"], r["value"]])
        if fresh:
            top = sorted(fresh.values(), key=lambda x: -x[1])[:4]
            points.append("新出现在美股名单里（新上市或改在美国挂牌，可能早就持有，不算进上面的买卖）："
                          + "、".join(f"{n}（{money(v)}）" for n, v in top) + "。")
        if abs(etf_net) >= max(1e7, 0.002 * (v1 or 0)):
            points.append(f"另外 ETF（一篮子股票）净{'买入' if etf_net > 0 else '卖出'}约 {money(abs(etf_net))}：这是调整整体仓位，不是挑股票。")
        one.append(f"{span}整体在净{'买入' if net >= 0 else '卖出'}美股（约 {money(abs(net))}）")
        if ups:
            one.append(f"重点加码 {ranked[-1][0]}")
    elif q_latest:
        points.append(f"13F 目前只有一期（{q_latest.get('period')} 季末，{q_latest.get('positions')} 只美股、"
                      f"市值 {money(q_latest.get('value'))}），要等下一期才能比出加减仓。")
    else:
        points.append("这家基金不交 13F（看不到它全部的美股持仓），只能从大股东公告（13D/13G）和 Form 4 看它的大笔动作。")
    if held:
        points.append(f"注意：它有 {len(held)} 个季度的 13F 申请了保密（{'、'.join(h['period'] for h in held)} 季末），"
                      "那几季的持仓表是空的，通常约一年后才补公布；所以季度对比有时是隔半年比的。")

    recent = [r for r in own if (r.get("event_date") or r.get("fd") or "") >= cutoff]
    if recent:
        ups = sum(1 for r in recent if (r.get("guess") or {}).get("tone") == "up"
                  and (r.get("guess") or {}).get("k") != "FUNDCALL")
        dns = sum(1 for r in recent if (r.get("guess") or {}).get("tone") == "down")
        def names(k):
            return list(dict.fromkeys((r.get("issuer") or {}).get("name") or "?"
                                      for r in recent if (r.get("guess") or {}).get("k") == k))[:4]
        deal, infl = names("DEAL"), names("INFLUENCE")
        calls = sum(1 for r in recent if (r.get("guess") or {}).get("k") == "FUNDCALL")
        txt = f"近一年大股东公告 {len(recent)} 份：看好/加码 {ups} 次、减持/退出 {dns} 次" + (f"、投钱进私募信贷/基金 {calls} 次（按承诺出资，不算看好某家公司）" if calls else "")
        if deal:
            txt += f"；{'、'.join(deal)} 的 13D 原文提到收购/合并"
            one.append(f"{deal[0]} 有收购/合并相关的动作")
        if infl:
            txt += f"；对 {'、'.join(infl)} 用了 13D 或提到派董事（想影响公司，不只是财务投资）"
        points.append(txt + "。")
        if not quarters:
            biggest = max(recent, key=lambda r: abs(((r.get("est") or {}).get("usd")) or 0))
            if (biggest.get("est") or {}).get("usd"):
                points.append(f"金额最大的一笔：{(biggest.get('issuer') or {}).get('name')} {biggest['guess']['zh']}"
                              f"（约 {money(biggest['est']['usd'], not biggest['est'].get('whole'))}）。")
            if ups or dns:
                one.append(f"大股东层面{'偏买入' if ups > dns else '偏卖出' if dns > ups else '有买有卖'}（{ups} 次买、{dns} 次卖）")
    r4 = [r for r in ins if (r.get("date") or r.get("fd") or "") >= cutoff]
    if r4:
        buy = sum(1 for r in r4 if (r.get("guess") or {}).get("k") == "BULL")
        sell = sum(1 for r in r4 if (r.get("guess") or {}).get("k") in ("TRIM", "BEAR", "EXIT"))
        calls4 = sum(1 for r in r4 if (r.get("guess") or {}).get("k") == "FUNDCALL")
        points.append(f"近一年 Form 4 {len(r4)} 份：市场买入 {buy} 次、卖出 {sell} 次"
                      + (f"、向私募信贷/基金缴款 {calls4} 次（按承诺出资，不是挑股票）" if calls4 else "") + "。")
    if not one:
        one.append("最近一年没有看到它在美股的大动作" if (own or ins or quarters) else "还没有数据")
    return {"one": "，".join(one) + "。", "points": points}
