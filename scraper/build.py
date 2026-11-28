"""用全部存储重新算网页要显示的东西（每次运行都从头算，不依赖处理顺序）。

  * 13D / 13G：同一基金、同一家公司，按申报先后排好，和上一份比 → 新进 / 增持 / 减持 / 降到 5% 以下 / 被动变化
  * Form 4：每份申报的买卖合计
  * 13F：每家基金最近两期“最终有效”的持仓对比 → 新建 / 加仓 / 减仓 / 清仓，估算交易额
  * 估算金额：Δ股数 × 参考价。参考价 = 名单里任何一家基金 13F 里这只股票的季末价（市值 ÷ 股数），
    取离事件日最近、相差不超过 100 天的那一期；中间隔着拆股/合股的不用；没有就不估（宁缺毋错）。
"""
from __future__ import annotations

import datetime as dt
import math
import statistics

import insight
import store

DIR_ZH = {
    "NEW": "新进（首次超过5%）", "UP": "增持", "DOWN": "减持", "BELOW5": "降到5%以下（不再是大股东）",
    "PASSIVE": "股数没变，比例变了（公司股本变化）", "SAME": "持股不变（例行更新）", "UNKNOWN": "看不出方向（缺上一份）",
    "SPLIT": "拆股/合股（股数变了，比例没变）",
}
TONE = {"NEW": "up", "UP": "up", "DOWN": "down", "BELOW5": "down"}
F4_CODES = {
    "P": "市场买入", "S": "市场卖出", "A": "获授/奖励", "M": "期权行权", "X": "期权行权", "C": "转换",
    "F": "扣股缴税", "G": "赠与", "D": "退回给公司", "J": "其他", "I": "酌情交易", "W": "继承", "Z": "信托",
}
PRICE_WINDOW_DAYS = 100
CHANGE_TYPES = ("NEW", "ADD", "TRIM", "EXIT")
CT_ZH = {"NEW": "新建仓", "ADD": "加仓", "TRIM": "减仓", "EXIT": "清仓", "SPLIT": "拆股"}
NOTABLE = 12                # 每季时间线上列出的“值得注意的动作”最多几笔


def _f(x):
    """只接受有限、合理大小的数字（坏数据当作没有）。"""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return x if (math.isfinite(x) and abs(x) <= 1e15) else None


def _d(s):
    try:
        return dt.date.fromisoformat(str(s)[:10]) if s else None
    except ValueError:
        return None


def _s(x, n=200):
    return str(x)[:n] if isinstance(x, str) and x else None


# ======================= 13F =======================
def _period_groups(filings: dict) -> dict[str, list[dict]]:
    """{period: [底稿, 之后的 NEW HOLDINGS 修正…]}。底稿 = 最晚交的原件 / RESTATEMENT；没有底稿的一期不算。"""
    by_p: dict[str, list] = {}
    for acc, f in (filings or {}).items():
        if not isinstance(f, dict) or not _d(f.get("period")):
            continue
        by_p.setdefault(f["period"], []).append((str(f.get("fd") or ""), str(acc), f))
    out = {}
    for period, lst in by_p.items():
        lst.sort(key=lambda t: (t[0], t[1]))
        kinds = ["add" if str(f.get("amend_type") or "").upper().startswith("NEW") else "base" for _, _, f in lst]
        base = max((i for i, k in enumerate(kinds) if k == "base"), default=None)
        if base is not None:
            out[period] = [lst[i][2] for i in range(base, len(lst)) if i == base or kinds[i] == "add"]
    return out


def period_info(filings: dict) -> dict[str, dict]:
    """每一期的 13F 是不是申请了保密。

    withheld：底稿的持仓表是空的（挪威基金第 1、3 季度就是这样：整张表申请保密，只放一行占位），
              而且还没有补公布的 NEW HOLDINGS 修正 → 这一期看不到，不能当成“全部卖光”。
    partial：底稿说有部分持仓申请保密、没放进表里 → 这期看起来“清仓”的，可能只是没公开。
    released：底稿是空的，但后来用 NEW HOLDINGS 修正补公布了（日期）。
    """
    out = {}
    for period, use in _period_groups(filings).items():
        base, adds = use[0], use[1:]
        n_base = sum(1 for ln in base.get("lines") or [] if isinstance(ln, list) and len(ln) == 7 and ln[3] not in ("PUT", "CALL"))
        n_add = sum(len(f.get("lines") or []) for f in adds)
        out[period] = {
            "fd": str(base.get("fd") or "")[:10] or None,
            "withheld": n_base == 0 and n_add == 0,
            "partial": base.get("conf") is True and n_base > 0 and not adds,
            "released": str(adds[-1].get("fd") or "")[:10] if (n_base == 0 and n_add) else None,
        }
    return out


def effective(filings: dict) -> dict[str, dict]:
    """{period: {(cusip, put_call): [name, shares, value]}}。

    每一期：最晚交的原件 / RESTATEMENT 为底，加上它之后交的 NEW HOLDINGS 修正。只算股票（SH）。
    持仓表是空的一期（申请保密）不放进来——看不到不等于卖光了。
    """
    out = {}
    for period, use in _period_groups(filings).items():
        h: dict = {}
        for f in use:
            for ln in f.get("lines") or []:
                if not isinstance(ln, list) or len(ln) != 7:
                    continue
                cusip, name, _cls, pc, st, sh, val = ln
                sh, val = _f(sh), _f(val)
                if st != "SH" or sh is None or val is None or not isinstance(cusip, str):
                    continue
                k = (cusip, pc if pc in ("PUT", "CALL") else "")
                cur = h.setdefault(k, [str(name or ""), 0.0, 0.0])
                cur[1] += sh
                cur[2] += val
        if any(k[1] == "" and v[1] > 0 for k, v in h.items()):
            out[period] = h
    return out


def detect_splits(effs: dict) -> dict[str, list[tuple[str, str, float]]]:
    """每只股票在哪两期之间拆股/合股了几倍（名单里所有基金的 13F 放在一起看）。

    拆股那一期：每股价格一下子变成约 1/k（所有基金看到的是同一个市价），持有它的每家基金股数都差不多变成 k 倍
    （各自顺便买卖一点）。所以：
      1. 相邻两期价格至少变了 1.6 倍才考虑；
      2. 倍数只用常见的（insight.SPLIT_CANDS）；
      3. ≥2 家基金一起作证：价格 × k 在 0.45~2.2 之间（拆股那季股价本身可能大涨大跌），
         各家股数倍数离 k 的中位数偏差：小倍数（<10）不超过 12%，大倍数（≥10）不超过 25%；
         只有 1 家：价格 × k 在 0.7~1.45 之间，股数离 k 不超过 5%（大倍数 25%）。
    例：KLA 2026 年 6 月 1 拆 10，那一季股价还翻了一倍：韩国 KIC 股数 ×9.86、淡马锡 ×10.0 → k=10。
    2026 年很多股票大涨大跌、基金顺势加减仓（股价跌一半、基金买成 1.8 倍），门槛宽了会被误认成拆股，所以小倍数从严；
    再加两条常识：拆股是高价股的事（拆之前每股 ≥ $30），合股是低价股的事（合之前每股 ≤ $10）；
    3 股变 2 股（1.5 倍）最容易和“跌了一些、加仓一半”混淆，要 ≥2 家基金股数都几乎正好 1.5 倍才认。
    认不准的交给 insight.looks_like_split（只标“倍数看不准”、不估金额）。
    """
    px: dict[str, dict[str, list]] = {}
    sh: dict[str, dict[str, dict]] = {}
    for code, eff in effs.items():
        for per, hold in eff.items():
            for (cu, pc), (_name, n, v) in hold.items():
                if pc == "" and n > 0 and v > 0:
                    px.setdefault(cu, {}).setdefault(per, []).append(v / n)
                    sh.setdefault(cu, {}).setdefault(per, {})[code] = n
    out: dict[str, list] = {}
    for cu, by_date in px.items():
        ds = sorted(by_date)
        for a, b in zip(ds, ds[1:]):
            pa = statistics.median(by_date[a])
            ps = statistics.median(by_date[b]) / pa
            if abs(math.log(ps)) < math.log(1.35):
                continue
            ratios = [sh[cu][b][f] / sh[cu][a][f] for f in sh[cu][a] if f in sh[cu][b]]
            if not ratios:
                continue
            many = len(ratios) >= 2
            best = None
            for k in insight.SPLIT_CANDS:
                pk, big = ps * k, max(k, 1 / k) >= 10
                if (k > 1 and pa < 30) or (k < 1 and pa > 10):
                    continue
                if k == 1.5:
                    if not (many and 0.8 <= pk <= 1.25):
                        continue
                    tol = 0.05
                else:
                    if abs(math.log(ps)) < math.log(1.6) or not ((0.45 <= pk <= 2.2) if many else (0.7 <= pk <= 1.45)):
                        continue
                    tol = 0.25 if big else (0.12 if many else 0.05)
                dev = statistics.median(abs(math.log(r / k)) for r in ratios)
                if dev <= math.log(1 + tol) and (best is None or dev < best[0]):
                    best = (dev, k)
            if best:
                out.setdefault(cu, []).append((a, b, best[1]))
    return out


def pair_splits(splits: dict, p0: str, p1: str) -> dict[str, float]:
    """p0 → p1 之间每只股票累计拆/合了几倍。"""
    out = {}
    for cu, steps in splits.items():
        f = 1.0
        for a, b, k in steps:
            if p0 <= a and b <= p1:
                f *= k
        if f != 1.0:
            out[cu] = f
    return out


def diff(prev: dict, curr: dict, splits: dict | None = None) -> list[dict]:
    """两期对比。splits = {cusip: 这两期之间拆/合了几倍}（detect_splits + pair_splits 算的；不给就只用这两期自己判断）。

    拆股先按倍数调整再比，纯拆股记作 SPLIT、不估金额；像拆股但倍数说不准的，也记 SPLIT、不估金额。
    """
    if splits is None:
        splits = pair_splits(detect_splits({"_": {"0": prev, "1": curr}}), "0", "1")
    total = sum(v[2] for k, v in curr.items() if k[1] == "")
    rows = []
    for k in set(prev) | set(curr):
        np_, sp, vp = prev.get(k, ["", 0.0, 0.0])
        nc, sc, vc = curr.get(k, ["", 0.0, 0.0])
        pxp = (vp / sp) if (sp and vp) else None
        pxc = (vc / sc) if (sc and vc) else None
        split = splits.get(k[0]) if (sp > 0 and sc > 0 and k[1] == "") else None
        unsure = (not split and sp > 0 and sc > 0 and k[1] == ""
                  and insight.looks_like_split(sc / sp, (pxc / pxp) if (pxc and pxp) else None, pxp))
        base = sp * (split or 1)
        d = sc - base
        if sp == 0 and sc > 0:
            t = "NEW"
        elif sc == 0 and sp > 0:
            t = "EXIT"
        elif (split and abs(d) <= 0.005 * base) or unsure:
            t = "SPLIT"
        elif d > 0:
            t = "ADD"
        elif d < 0:
            t = "TRIM"
        else:
            continue
        px = pxc or pxp
        rows.append({
            "cusip": k[0], "pc": k[1], "name": nc or np_, "t": t, "prev": sp, "curr": sc, "d": d,
            "pct": round(d / base * 100, 1) if (base and not unsure) else None, "value": vc,
            "px": round(px, 4) if px else None, "pxp": round(pxp, 4) if pxp else None,
            "est": round(d * px) if (px and t != "SPLIT") else None,
            "w": round(vc / total * 100, 3) if (total and k[1] == "") else None,
            "split": split,
        })
    rows.sort(key=lambda r: abs(r["est"] or 0), reverse=True)
    return rows


def price_index(h13f: dict) -> dict[str, list[tuple[dt.date, float, str]]]:
    """CUSIP → [(季末日, 季末价, 来自哪家基金)]，来自所有基金的 13F。"""
    idx: dict[str, list] = {}
    for code, h in h13f.items():
        for period, hold in effective((h or {}).get("filings") or {}).items():
            pd = _d(period)
            for (cusip, pc), (_, sh, val) in hold.items():
                if pc == "" and sh > 0 and val > 0:
                    idx.setdefault(cusip, []).append((pd, val / sh, code))
    return idx


def ref_price(idx, cusip, when: dt.date | None, steps=()):
    """离事件日最近、不超过 100 天的季末价；参考价和事件日中间隔着拆股/合股（steps）就不用（价格差好几倍）。"""
    if not cusip or not when or cusip not in idx:
        return None
    best = min(idx[cusip], key=lambda t: abs((t[0] - when).days))
    if abs((best[0] - when).days) > PRICE_WINDOW_DAYS:
        return None
    lo, hi = sorted((best[0].isoformat(), when.isoformat()))
    if any(a < hi and b > lo for a, b, _k in steps or ()):
        return None
    return best


def quarter_views(funds_cfg, effs, hist) -> tuple[dict, dict]:
    summary, full = {}, {}
    for f in funds_cfg:
        code = f["code"]
        eff = effs.get(code) or {}
        periods = sorted(eff)
        if not periods:
            continue
        trend = [{"period": p, "value": round(sum(v[2] for k, v in eff[p].items() if k[1] == "")),
                  "positions": sum(1 for k in eff[p] if k[1] == "")} for p in periods]
        latest = periods[-1]
        s = {"period": latest, "prev": None, "value": trend[-1]["value"], "positions": trend[-1]["positions"],
             "trend": trend[-6:], "counts": {}, "top": []}
        rows = []
        if len(periods) >= 2:
            prev = periods[-2]
            rows = hist[code][-1]["_rows"]
            s["prev"] = prev
            s["counts"] = {t: sum(1 for r in rows if r["t"] == t and r["pc"] == "") for t in CHANGE_TYPES}
            s["buy"] = round(sum(r["est"] for r in rows if r["pc"] == "" and (r["est"] or 0) > 0))
            s["sell"] = round(-sum(r["est"] for r in rows if r["pc"] == "" and (r["est"] or 0) < 0))
            s["top"] = [r for r in rows if r["pc"] == ""][:12]
        summary[code] = s
        full[code] = {"fund": code, "period": latest, "prev": s["prev"],
                      "rows": [{k: v for k, v in r.items() if k != "guess"}
                               | ({"g": {x: r["guess"][x] for x in ("k", "zh", "tone")}} if r.get("guess") else {})
                               for r in rows],
                      "holdings": sorted(({"cusip": k[0], "pc": k[1], "name": v[0], "shares": v[1], "value": v[2]}
                                          for k, v in eff[latest].items()), key=lambda r: -r["value"])}
    return summary, full


def period_dates(filings: dict) -> dict[str, str]:
    """每一期 13F 第一次公布的日期（最早那份的申报日）。"""
    out: dict[str, str] = {}
    for f in (filings or {}).values():
        if isinstance(f, dict) and _d(f.get("period")) and _d(f.get("fd")):
            p, fd = f["period"], str(f["fd"])[:10]
            out[p] = min(out.get(p, fd), fd)
    return out


def quarter_history(funds_cfg, h13f, effs, splits=None) -> dict[str, list[dict]]:
    """每家基金、每两期相邻的 13F：整体情况 + 每只股票的推测 + 值得注意的几笔（旧 → 新）。

    “相邻”是指相邻的、看得到的两期：中间那期申请了保密（持仓表是空的）就跳过它，这时 gap > 1。
    """
    out: dict[str, list[dict]] = {}
    for f in funds_cfg:
        code = f["code"]
        eff = effs.get(code) or {}
        periods = sorted(eff)
        filings = ((h13f.get(code) or {}).get("filings")) or {}
        fds, info = period_dates(filings), period_info(filings)
        first_seen: dict[str, str] = {}          # 每只股票最早出现在名单里哪家基金的哪一期 13F
        for o in effs.values():
            for pp, hold in o.items():
                for (cu, pc), v in hold.items():
                    if pc == "" and v[1] > 0 and pp < first_seen.get(cu, "9999"):
                        first_seen[cu] = pp
        qs = []
        for p0, p1 in zip(periods, periods[1:]):
            prev, curr = eff[p0], eff[p1]
            fs = pair_splits(splits if splits is not None else detect_splits(effs), p0, p1)
            ctx = insight.quarter_context(prev, curr, fs)
            rows = diff(prev, curr, fs)
            others = [(effs[o][p0], effs[o][p1]) for o in effs if o != code and p0 in effs[o] and p1 in effs[o]]
            part = ((info.get(p0) or {}).get("partial", False), (info.get(p1) or {}).get("partial", False))
            for r in rows:
                key = (r["cusip"], r["pc"])
                gone = False
                if r["t"] == "EXIT" and not r["pc"]:
                    held = [o1 for o0, o1 in others if (o0.get(key) or [0, 0])[1] > 0]
                    gone = bool(held) and all((o1.get(key) or [0, 0])[1] == 0 for o1 in held)
                ipo = 0
                if r["t"] == "NEW" and not r["pc"] and p0 < first_seen.get(r["cusip"], "") <= p1:
                    ipo = 1 + sum(1 for o0, o1 in others if (o1.get(key) or [0, 0])[1] > 0)
                    if ipo < 2 and not (ctx["index_like"] and (r["w"] or 0) >= 0.05):
                        ipo = 0
                r["guess"] = insight.guess_13f(r, ctx, takeover=gone, partial=part, ipo=ipo)
                r["xs"] = insight.excess_usd(r, ctx)
            n_swap = insight.apply_swaps(rows)
            stock = [r for r in rows if not r["pc"]]
            noise = ("FLOW", "INDEX", "SPLIT", "SWAP", "OPTION")      # 期权不一定代表方向，只计数
            if ctx["index_like"]:
                def rank(r):
                    return abs(r["xs"] or 0)
            else:
                def rank(r):
                    return abs(r["est"] or 0)
            notable = sorted((r for r in rows if r["guess"]["k"] not in noise), key=rank, reverse=True)[:NOTABLE]
            real = [r for r in stock if r["guess"]["k"] not in insight.NOT_TRADES]      # 新出现/换代码/被收购不算主动买卖
            buy = round(sum(r["est"] for r in real if (r["est"] or 0) > 0))
            sell = round(-sum(r["est"] for r in real if (r["est"] or 0) < 0))
            gap = max(1, round(((_d(p1) - _d(p0)).days) / 91.3))
            one = insight.quarter_summary(ctx, rows)
            if gap > 1:
                one = (f"注意：这是和 {p0} 比（隔了 {gap} 个季度），中间那一季的持仓申请了保密、看不到。"
                       f"所以变化是 {gap} 个季度加在一起的。") + one
            released = (info.get(p1) or {}).get("released")
            qs.append({
                "period": p1, "prev": p0, "fd": released or fds.get(p1), "released": bool(released), "gap": gap,
                "partial": any(part), "ctx": ctx,
                "counts": {t: sum(1 for r in stock if r["t"] == t) for t in CHANGE_TYPES},
                "buy": buy, "sell": sell, "net": buy - sell, "one": one,
                "n_flow": sum(1 for r in stock if r["guess"]["k"] == "FLOW"),
                "n_index": sum(1 for r in stock if r["guess"]["k"] == "INDEX"),
                "n_split": sum(1 for r in stock if r["t"] == "SPLIT"), "n_swap": n_swap,
                "n_option": sum(1 for r in rows if r["pc"]),
                "n_moves": len(rows), "n_rest": len(rows) - len(notable),
                "moves": [{k: r[k] for k in ("cusip", "pc", "name", "t", "prev", "curr", "d", "pct", "est", "xs", "w",
                                             "split", "guess")} for r in notable],
                "_rows": rows,
            })
        out[code] = qs
    return out


def withheld_quarters(h13f, code) -> list[dict]:
    """申请了保密、持仓表是空的那几期：时间线上放一条说明，免得以为那一季什么都没做或者全卖了。"""
    info = period_info(((h13f.get(code) or {}).get("filings")) or {})
    return [{"period": p, "withheld": True, "fd": x["fd"],
             "one": "这一季的 13F 申请了保密（SEC 允许），持仓表是空的，通常要大约一年后才补公布。"
                    "所以这一季看不到加减仓——不是全卖了。"}
            for p, x in sorted(info.items()) if x["withheld"]]


# ======================= 13D / 13G =======================
def main_person(e, fund_ciks=()):
    """联合申报里取哪一行：13D 写了申报人 CIK 的，先在这家基金自己的 CIK 里挑（避免挑到一起申报的别的机构）；
    其余取持股最多的那一行（通常是母基金，含旗下子公司）。"""
    ps = [p for p in e.get("persons") or [] if isinstance(p, dict)]
    ps = [p for p in ps if _f(p.get("shares")) is not None or _f(p.get("pct")) is not None] or ps
    if not ps:
        return None
    mine = [p for p in ps if p.get("cik") and p.get("cik") in set(fund_ciks or ())]
    return max(mine or ps, key=lambda p: (_f(p.get("shares")) or 0, _f(p.get("pct")) or 0))


def classify(sh, pct, psh, ppct, amend):
    d_sh = (sh - psh) if (sh is not None and psh is not None) else None
    d_pct = round(pct - ppct, 4) if (pct is not None and ppct is not None) else None
    if pct is not None and pct < 5 and (ppct is None or ppct >= 5):
        return "BELOW5", d_sh, d_pct
    if psh is None and ppct is None:
        return ("UNKNOWN" if amend else "NEW"), None, None
    if d_sh is not None:
        if d_sh > 0:
            return "UP", d_sh, d_pct
        if d_sh < 0:
            return "DOWN", d_sh, d_pct
        if d_pct:
            return "PASSIVE", d_sh, d_pct
        return "SAME", d_sh, d_pct
    if d_pct is None:
        return "UNKNOWN", d_sh, d_pct
    return ("UP" if d_pct > 0 else "DOWN" if d_pct < 0 else "SAME"), d_sh, d_pct


def ownership_rows(events: dict, tickers: dict, pidx, fund_names: dict, caps: dict | None = None,
                   fund_ciks: dict | None = None, splits: dict | None = None) -> list[dict]:
    # 同一家公司：有的申报写了公司编号（CIK），有的旧式申报只读出证券代码（CUSIP）。
    # 先从“两样都有”的申报里学到 CUSIP→CIK 的对应，再统一用 CIK 当键，这样新旧申报能接上。
    cusip_cik, cik_cusip = {}, {}
    for e in events.values():
        iss = e.get("issuer") if isinstance(e, dict) and isinstance(e.get("issuer"), dict) else {}
        if iss.get("cik") and iss.get("cusip") and e.get("kind") in ("13D", "13G"):
            cusip_cik.setdefault(iss["cusip"], iss["cik"])
            cik_cusip.setdefault(iss["cik"], iss["cusip"])
    items = []
    for acc, e in events.items():
        if not isinstance(e, dict) or e.get("kind") not in ("13D", "13G"):
            continue
        iss = e.get("issuer") if isinstance(e.get("issuer"), dict) else {}
        key = (e.get("fund"), iss.get("cik") or cusip_cik.get(iss.get("cusip")) or iss.get("cusip") or f"acc:{acc}")
        when = _d(e.get("event_date")) or _d(e.get("fd"))
        items.append((key, when or dt.date.min, str(e.get("fd") or ""), acc, e, iss))
    # 按申报先后排（不是按事件日）：有的修正申报事件日写的是几年前（科威特 2026 年交的申报写 2022 年），
    # 按事件日排会和别的申报对错顺序。申报的先后才是持股变化的先后。
    items.sort(key=lambda t: (str(t[0]), t[2], t[3]))
    rows, last = [], {}
    for key, when, fd, acc, e, iss in items:
        mp = main_person(e, (fund_ciks or {}).get(e.get("fund"), ())) or {}
        sh, pct = _f(mp.get("shares")), _f(mp.get("pct"))
        prev = last.get(key)
        cusip = iss.get("cusip") or cik_cusip.get(iss.get("cik") or "")
        if prev and prev.get("cusip") and cusip and prev["cusip"] != cusip:
            prev = None                     # 同一家公司、不同类别的股票（CUSIP 不一样）：不能互相比
        psh, ppct = (prev["shares"], prev["pct"]) if prev else (None, None)
        dirn, d_sh, d_pct = classify(sh, pct, psh, ppct, bool(e.get("amend")))
        split = None
        if dirn in ("UP", "DOWN") and psh and sh and pct is not None and ppct is not None \
                and abs(pct - ppct) <= max(0.3, 0.05 * ppct):
            split = insight.split_factor(sh / psh, tol=0.01)
            if split:
                dirn = "SPLIT"
        est = None
        rp = (ref_price(pidx, cusip, when if when != dt.date.min else None, (splits or {}).get(cusip))
              if dirn != "SPLIT" else None)
        if rp:
            p_date, px, src = rp
            base = d_sh if d_sh is not None else (sh if dirn == "NEW" else None)
            if base is not None and base != 0:
                est = {"usd": round(base * px), "px": round(px, 4), "period": p_date.isoformat(),
                       "src": fund_names.get(src, src), "whole": d_sh is None}
        rows.append({
            "acc": acc, "fund": e.get("fund"), "kind": e.get("kind"), "form": _s(e.get("form"), 30),
            "amend": bool(e.get("amend")), "fd": fd, "event_date": _s(e.get("event_date"), 10),
            # 时间线上用的日期：事件日；但事件日比申报日早 150 天以上的（多半是写的老日子），用申报日
            "when": (e.get("event_date") if (when != dt.date.min and _d(fd) and 0 <= (_d(fd) - when).days <= 150)
                     else fd),
            "issuer": {"name": _s(iss.get("name"), 120), "cik": _s(iss.get("cik"), 10), "cusip": _s(cusip, 9),
                       "ticker": tickers.get(iss.get("cik") or "", None)},
            "shares": sh, "pct": pct,
            "prev": {"shares": psh, "pct": ppct, "fd": prev["fd"], "form": prev["form"]} if prev else None,
            "d_shares": d_sh, "d_pct": d_pct, "dir": dirn, "dir_zh": DIR_ZH[dirn], "tone": TONE.get(dirn, ""),
            "est": est, "rule": _s(e.get("rule"), 40), "structured": bool(e.get("structured")),
            "missing": sh is None and pct is None,
            "persons": [{"name": _s(p.get("name"), 120), "shares": _f(p.get("shares")), "pct": _f(p.get("pct"))}
                        for p in (e.get("persons") or [])[:8] if isinstance(p, dict)],
            "purpose": _s(e.get("text"), 1500) if e.get("kind") == "13D" and e.get("structured") else None,
            "index_url": _s(e.get("index_url"), 300), "doc_url": _s(e.get("doc_url"), 300),
            "split": split,
        })
        row = rows[-1]
        row["guess"] = insight.guess_13(row, (caps or {}).get(e.get("fund")), (prev or {}).get("hits") or ())
        if sh is not None or pct is not None:
            hits = [h["zh"] for h in row["guess"].get("hits") or []]
            last[key] = {"shares": sh, "pct": pct, "fd": fd, "form": e.get("form"), "cusip": cusip,
                         "hits": sorted(set(hits) | set((prev or {}).get("hits") or []))}
    rows.sort(key=lambda r: (r["fd"], r["acc"]), reverse=True)
    return rows


def chain_after(txs: list[dict]):
    """交易后持股：只有几笔交易连得成一条持股链（上一笔的“之后持股”± 这一笔股数 = 这一笔的“之后持股”）才给。

    一份 Form 4 里常有几个持股主体（例如 GIC 本身和旗下子公司各一行），这时最后一行只是其中一个主体的持股，
    拿它当“交易后持股”会少算 → 宁缺毋错，返回 None。
    """
    chain = [(_f(t.get("after")), _f(t.get("shares")), t.get("ad")) for t in txs]
    if not chain or any(a is None or sh is None for a, sh, _ in chain):
        return None
    for (a0, _, _), (a1, sh1, ad1) in zip(chain, chain[1:]):
        if abs(a0 + (sh1 if ad1 == "A" else -sh1) - a1) > max(1.0, abs(a1) * 1e-6):
            return None
    return chain[-1][0]


def insider_rows(events: dict, tickers: dict, vehicles: set | None = None) -> list[dict]:
    """vehicles = 在大股东公告里已经认出是“私募信贷基金/BDC”的公司 CIK（它们的 Form 4 买入是按承诺缴款）。"""
    rows = []
    for acc, e in events.items():
        if not isinstance(e, dict) or e.get("kind") != "F4":
            continue
        txs = [t for t in e.get("txs") or [] if isinstance(t, dict) and _f(t.get("shares")) is not None]
        if not txs:
            continue
        net_sh = sum(_f(t["shares"]) * (1 if t.get("ad") == "A" else -1) for t in txs)
        priced = [t for t in txs if _f(t.get("price")) is not None]
        net_v = sum(_f(t["shares"]) * _f(t["price"]) * (1 if t.get("ad") == "A" else -1) for t in priced)
        iss = e.get("issuer") if isinstance(e.get("issuer"), dict) else {}
        codes = sorted({str(t.get("code") or "") for t in txs})
        rows.append({
            "acc": acc, "fund": e.get("fund"), "form": _s(e.get("form"), 10), "fd": _s(e.get("fd"), 10),
            "date": max((str(t.get("date") or "") for t in txs), default="") or None,
            "issuer": {"name": _s(iss.get("name"), 120), "cik": _s(iss.get("cik"), 10),
                       "ticker": _s(iss.get("ticker"), 12) or tickers.get(iss.get("cik") or "")},
            "dir": "UP" if net_sh > 0 else "DOWN" if net_sh < 0 else "SAME",
            "net_shares": net_sh, "net_usd": round(net_v) if priced else None,
            "after": chain_after(txs),
            "codes": [{"c": c, "zh": F4_CODES.get(c, c)} for c in codes],
            "txs": [{"date": _s(t.get("date"), 10), "code": _s(t.get("code"), 2), "ad": _s(t.get("ad"), 1),
                     "shares": _f(t.get("shares")), "price": _f(t.get("price")), "after": _f(t.get("after"))}
                    for t in txs[:30]],
            "index_url": _s(e.get("index_url"), 300),
        })
        rows[-1]["period"] = _s(e.get("period"), 10)
        rows[-1]["guess"] = insight.guess_f4(rows[-1], (iss.get("cik") or "") in (vehicles or set()))
    # Form 4/A 是对原件的更正：同一基金、同一家公司、同一个报告期，只留最晚的一份（不然同一笔交易算两次）
    latest: dict = {}
    for r in rows:
        k = (r["fund"], (r["issuer"] or {}).get("cik"), r.get("period"))
        if k[1] and k[2] and str(r.get("form") or "").upper().endswith("/A"):
            if k not in latest or (r["fd"] or "") > (latest[k]["fd"] or ""):
                latest[k] = r
    if latest:
        rows = [r for r in rows if not ((k := (r["fund"], (r["issuer"] or {}).get("cik"), r.get("period"))) in latest
                                        and r is not latest[k] and (r["fd"] or "") <= (latest[k]["fd"] or ""))]
    rows.sort(key=lambda r: (r["fd"] or "", r["acc"]), reverse=True)
    return rows


# ======================= 汇总 =======================
def build_all(P, funds_cfg, events, h13f, tickers, filings, state, run_info) -> dict:
    names = {f["code"]: f.get("zh", f["code"]) for f in funds_cfg}
    caps = {f["code"]: _f(f.get("cap_pct")) for f in funds_cfg if _f(f.get("cap_pct"))}
    pidx = price_index(h13f)
    effs = {f["code"]: effective(((h13f.get(f["code"]) or {}).get("filings")) or {}) for f in funds_cfg}
    splits = detect_splits(effs)
    fund_ciks = {f["code"]: set((f.get("ciks") or {}).keys()) for f in funds_cfg}
    own = ownership_rows(events, tickers, pidx, names, caps, fund_ciks, splits)
    vehicles = {(r["issuer"] or {}).get("cik") for r in own if r["guess"]["k"] == "FUNDCALL"} - {None}
    ins = insider_rows(events, tickers, vehicles)
    hist = quarter_history(funds_cfg, h13f, effs, splits)
    qsum, qfull = quarter_views(funds_cfg, effs, hist)
    today = _d(run_info.get("finished_at")) or dt.date.today()
    verified = state.get("verified") or {}
    funds = []
    for f in funds_cfg:
        code = f["code"]
        ciks = list((f.get("ciks") or {}).keys())
        mine = [r for r in own if r["fund"] == code]
        qs = hist.get(code) or []
        held = withheld_quarters(h13f, code)
        tracked = any(c in verified for c in ciks)
        story = (insight.fund_story(f, mine, [r for r in ins if r["fund"] == code], qs, today, qsum.get(code), held)
                 if tracked else {"one": f.get("note") or "不追。", "points": []})
        funds.append({
            "code": code, "zh": f.get("zh"), "short": f.get("short") or f.get("zh"), "en": f.get("en"),
            "note": f.get("note", ""), "lei": f.get("lei"),
            "ciks": [{"cik": c, "sec_name": (verified.get(c) or {}).get("name")} for c in ciks],
            "tracked": tracked,
            "n13": len(mine), "last13": mine[0]["fd"] if mine else None,
            "n4": sum(1 for r in ins if r["fund"] == code), "q": qsum.get(code),
            "story": story,
            "quarters": sorted([{k: v for k, v in q.items() if not k.startswith("_")} for q in qs] + held,
                               key=lambda q: q["period"], reverse=True),
        })
    if run_info.get("ok"):
        state["last_success_at"] = run_info["finished_at"]
    counts = {"filings": len(filings), "parsed": sum(1 for v in filings.values()
                                                     if isinstance(v, dict) and v.get("status") == "parsed")}
    view = {"schema": 2, "updated_at": run_info.get("finished_at"), "last_success_at": state.get("last_success_at"),
            "last_run": run_info, "counts": counts, "funds": funds, "events": own, "insider": ins}
    store.save(P.data / "view.json", view, compact=True)
    store.save(P.state, state)
    for code, full in qfull.items():
        store.save(P.data / "q" / f"{code}.json", full, compact=True)
    qdir = P.data / "q"
    if qdir.exists():                       # 没有 13F 数据的基金：删掉旧的明细文件，免得网页读到过时的内容
        for old in qdir.glob("*.json"):
            if old.stem not in qfull:
                old.unlink()
    return view
