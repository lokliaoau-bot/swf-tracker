"""抓取主程序（GitHub Actions 上运行：python scraper/run.py）。

流程：
  1 读名单 funds.json、读存储 data/*.json
  2 每个 CIK 拉一次 SEC 的申报列表（submissions JSON）；第一次见到的 CIK 先核对 SEC 官方登记名
  3 新出现的 13F / 13D / 13G / Form 4 → 下载原文 → 解析 → 存进 data/
     （申报编号 accession 已经处理过的直接跳过 = 去重；失败的下次重试，最多 3 次）
  4 build.py 用全部存储重新算“比上次多了还是少了”，写网页用的 data/view.json
时间和请求数都有上限，没做完的下次接着做。
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import math
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import httpx  # noqa: E402

import build  # noqa: E402
import form4  # noqa: E402
import form13f  # noqa: E402
import schedule13  # noqa: E402
import store  # noqa: E402
from sec import (TICKERS_URL, Budget, Sec, SecBlocked, base_url, index_html_url, index_json_url,  # noqa: E402
                 submissions_page_url, submissions_url)
from store import num  # noqa: E402
from xmlutil import norm_cik  # noqa: E402

PARSER_VERSION = 2          # 改了解析规则就加 1：已解析的申报会全部重读一遍（2：13F 记下“申请保密”和封面上的持仓数）
MAX_TRIES = 3
BACKFILL_DAYS = 730         # 13D/13G/Form 4 往回补两年
BACKFILL_13F_DAYS = 560     # 13F 往回补约六个季度（数据量大，够算环比和看趋势）
RUN_SECONDS = 20 * 60       # 单次运行最多 20 分钟（工作流超时是 30 分钟）
RUN_REQUESTS = 6000
EXCERPT = 3000

FORMS_13 = ("SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A",
            "SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A")
FORMS_13F = ("13F-HR", "13F-HR/A")
FORMS_4 = ("4", "4/A")
WATCH = FORMS_13 + FORMS_13F + FORMS_4


class Paths:
    def __init__(self, root: Path):
        self.root = root
        self.data = root / "data"
        self.funds = root / "scraper" / "funds.json"
        self.filings = self.data / "filings.json"
        self.events = self.data / "events.json"
        self.state = self.data / "state.json"
        self.tickers = self.data / "tickers.json"
        self.h13f = self.data / "13f"

    def h13f_file(self, fund: str) -> Path:
        return self.h13f / f"{fund}.json"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def iso(d) -> str | None:
    return d.isoformat() if isinstance(d, (dt.date, dt.datetime)) else None


def raw_doc(primary: str | None) -> str | None:
    """submissions 里的 primaryDocument 常是 SEC 渲染过的版本（xslXXX/primary_doc.xml），原文在上一层。"""
    if not primary:
        return None
    parts = primary.split("/")
    return parts[-1] if len(parts) > 1 and parts[0].lower().startswith("xsl") else primary


# ======================= 发现 =======================
def list_filings(sec: Sec, cik: str, js: dict, since_13: dt.date, since_13f: dt.date,
                 state: dict) -> list[dict]:
    """把 submissions JSON（含更早的分页）里关心的申报列出来。"""
    def rows(block: dict) -> list[dict]:
        acc = block.get("accessionNumber") or []
        n = len(acc)

        def col(k):
            v = block.get(k) or []
            return v if len(v) == n else [None] * n
        out = []
        for a, f, fd, rd, ad, pd in zip(acc, col("form"), col("filingDate"), col("reportDate"),
                                        col("acceptanceDateTime"), col("primaryDocument")):
            if f not in WATCH or not isinstance(a, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", a):
                continue
            out.append({"acc": a, "cik": cik, "form": f, "fd": fd or "", "rd": rd or "", "at": ad or "",
                        "doc": pd or ""})
        return out

    found = rows((js.get("filings") or {}).get("recent") or {})
    # 申报多的机构，两年前的记录在额外的分页文件里。每个 CIK 只补一次。
    pages_done = state.setdefault("pages_done", {})
    oldest = min((r["fd"] for r in found if r["fd"]), default="9999")
    if pages_done.get(cik) != since_13.isoformat() and oldest > since_13.isoformat():
        for page in (js.get("filings") or {}).get("files") or []:
            if str(page.get("filingTo", "")) >= since_13.isoformat() and sec.budget.ok():
                pj = sec.json(submissions_page_url(str(page.get("name", ""))))
                if isinstance(pj, dict):
                    found.extend(rows(pj))
        pages_done[cik] = since_13.isoformat()

    out = []
    for r in found:
        limit = since_13f if r["form"] in FORMS_13F else since_13
        if r["fd"] and r["fd"] >= limit.isoformat():
            out.append(r)
    return out


def verify_cik(js: dict, expect: str) -> tuple[bool, str]:
    name = str(js.get("name") or "")
    former = [str(x.get("name", "")) for x in js.get("formerNames") or [] if isinstance(x, dict)]
    ok = any(expect.upper() in n.upper() for n in [name] + former)
    forms = set(((js.get("filings") or {}).get("recent") or {}).get("form") or [])
    if ok and {"10-K", "10-Q"} & forms:
        return False, f"{name}（交过 10-K/10-Q，像是一家上市公司，不是基金）"
    return ok, name


# ======================= 处理一份申报 =======================
def fetch_13(sec: Sec, ref: dict) -> dict:
    doc = raw_doc(ref["doc"])
    base = base_url(ref["cik"], ref["acc"])
    text = None
    if doc and doc.lower() == "primary_doc.xml":
        text = sec.text(f"{base}/primary_doc.xml")
    if text is None:
        items = index_items(sec, ref)
        names = [i.get("name", "") for i in items]
        if "primary_doc.xml" in names:
            doc = "primary_doc.xml"
        elif not doc or doc not in names:
            doc = next((n for n in names if n.lower().endswith((".htm", ".html", ".txt"))
                        and "index" not in n.lower()), None)
        if not doc:
            raise ValueError("找不到申报正文")
        text = sec.text(f"{base}/{doc}")
        if text is None:
            raise ValueError(f"正文下载不到：{doc}")
    if doc.lower().endswith(".xml"):
        p = schedule13.parse_xml_13(text)
        excerpt = (p.purpose_text or "")[:EXCERPT]
    else:
        p = schedule13.parse_legacy_13(text, ref["form"])
        excerpt = schedule13.html_to_text(text)[:EXCERPT]
        if not p.issuer_name:
            p.issuer_name, p.issuer_cik = subject_from_headers(sec, ref)
    ciks = {c for c in [p.filer_cik] + [x.cik for x in p.persons] if c}
    return {
        "kind": p.schedule, "form": ref["form"], "amend": p.is_amendment, "amend_no": p.amendment_no,
        "event_date": iso(p.event_date), "issuer": {"name": p.issuer_name, "cik": p.issuer_cik, "cusip": p.cusip},
        "persons": [{"name": x.name[:120], "cik": x.cik, "shares": num(x.shares), "pct": num(x.pct)} for x in p.persons],
        "rule": p.rule, "structured": p.structured, "doc_ciks": sorted(ciks),
        "text": excerpt, "doc_url": f"{base}/{doc}",
    }


def subject_from_headers(sec: Sec, ref: dict) -> tuple[str | None, str | None]:
    """旧式文本申报读不出公司名时，从 SEC 的申报头信息里取“被申报公司”的名称和 CIK。"""
    t = sec.text(f"{base_url(ref['cik'], ref['acc'])}/{ref['acc']}-index-headers.html")
    if not t:
        return None, None
    # 先去掉真正的 HTML 标签（SGML 头里的 <CONFORMED-NAME> 在网页里是转义过的 &lt;…&gt;，不会被去掉），再还原转义
    t = htmllib.unescape(re.sub(r"<[^>]+>", "\n", t))
    m = re.search(r"SUBJECT[- ]COMPANY(.{0,800})", t, re.S | re.I)
    if not m:
        return None, None
    seg = m.group(1)
    nm = re.search(r"CONFORMED[- ]NAME\s*[:>]?\s*([^\n<]+)", seg, re.I)
    ck = re.search(r"(?:CENTRAL INDEX KEY|<CIK>|CIK)\s*[:>]?\s*(\d{4,10})", seg, re.I)
    return (nm.group(1).strip()[:120] if nm else None), (norm_cik(ck.group(1)) if ck else None)


def fetch_4(sec: Sec, ref: dict) -> dict:
    base = base_url(ref["cik"], ref["acc"])
    doc = raw_doc(ref["doc"])
    text = sec.text(f"{base}/{doc}") if doc and doc.lower().endswith(".xml") else None
    if text is None:
        items = index_items(sec, ref)
        doc = next((i["name"] for i in items if str(i.get("name", "")).lower().endswith(".xml")), None)
        if not doc:
            raise ValueError("Form 4 没有 XML 原文")
        text = sec.text(f"{base}/{doc}")
        if text is None:
            raise ValueError("Form 4 原文下载不到")
    p = form4.parse_form4(text)
    return {
        "kind": "F4", "form": ref["form"], "period": iso(p.period),
        "issuer": {"name": p.issuer_name, "cik": p.issuer_cik, "ticker": p.ticker},
        "doc_ciks": p.owner_ciks,
        "txs": [{"date": iso(t.tx_date), "code": t.code, "ad": t.acquired_disposed, "shares": num(t.shares),
                 "price": num(t.price), "after": num(t.owned_after), "title": (t.security_title or "")[:60]}
                for t in p.txs],
        "doc_url": f"{base}/{doc}",
    }


def fetch_13f(sec: Sec, ref: dict) -> dict:
    base = base_url(ref["cik"], ref["acc"])
    cover_xml = sec.text(f"{base}/primary_doc.xml")
    if cover_xml is None:
        raise ValueError("13F 封面 primary_doc.xml 下载不到")
    cover = form13f.parse_cover(cover_xml)
    period = cover.period_of_report or (dt.date.fromisoformat(ref["rd"]) if ref["rd"] else None)
    if period is None:
        raise ValueError("13F 没有报告期")
    lines, skipped = [], 0
    if not (cover.report_type and "NOTICE" in cover.report_type.upper()):
        name = form13f.pick_info_table_file(index_items(sec, ref))
        if not name:
            raise ValueError("找不到 13F 持仓表")
        xml = sec.text(f"{base}/{name}")
        if xml is None:
            raise ValueError(f"13F 持仓表下载不到：{name}")
        fd = dt.date.fromisoformat(ref["fd"]) if ref["fd"] else None
        raw, skipped = form13f.parse_info_table(xml, fd)
        lines = form13f.aggregate(raw)
    return {
        "period": period.isoformat(), "fd": ref["fd"], "acc": ref["acc"],
        "amend": cover.is_amendment, "amend_type": cover.amendment_type, "report_type": cover.report_type,
        "skipped": skipped, "conf": cover.confidential, "entries": cover.entry_total,
        "lines": [[x.cusip, x.issuer_name[:80], x.title_of_class[:30], x.put_call, x.share_type,
                   num(x.shares), num(x.value_usd)] for x in lines],
    }


def index_items(sec: Sec, ref: dict) -> list[dict]:
    js = sec.json(index_json_url(ref["cik"], ref["acc"])) or {}
    items = ((js.get("directory") or {}).get("item")) or []
    return [i for i in items if isinstance(i, dict)]


def check_owner(fund_ciks: set[str], doc_ciks: list[str], strict: bool) -> str:
    """二次核对：正文里写了申报人 CIK 的，至少一个要是这家基金的。只看编号，不看名字。"""
    ciks = {c for c in doc_ciks if c}
    if ciks & fund_ciks:
        return "编号核对一致"
    if ciks and strict:
        raise ValueError(f"正文里的申报人编号 {sorted(ciks)} 不是这家基金的")
    if strict:
        raise ValueError("正文里没有申报人编号，无法核对")
    return "联合申报（由别的主体代交，SEC 索引把它挂在本基金名下）" if ciks else "SEC 索引编号"


# ======================= 坏数据保护 =======================
# 存储文件万一被写坏（类型不对、NaN、缺字段），按预期格式重建每条记录：
# 字段不对的当作没有（宁缺毋错）；关键字段缺了整条丢掉，并把 filings 里的记录也删掉 → 下次当成新申报重新读。
ACC_RE = re.compile(r"\d{10}-\d{2}-\d{6}")


def _str(x, n=300):
    return x[:n] if isinstance(x, str) and x else None


MAX_ABS = 1e15        # 股数、金额、价格都不可能超过一千万亿：超过的当成坏数据


def _num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return x if (math.isfinite(x) and abs(x) <= MAX_ABS) else None


def _date(x):
    if not isinstance(x, str):
        return None
    try:
        return dt.date.fromisoformat(x[:10]).isoformat()
    except ValueError:
        return None


def _cik(x):
    return x if isinstance(x, str) and re.fullmatch(r"\d{10}", x) else None


def _cusip(x):
    return x if isinstance(x, str) and re.fullmatch(r"[0-9A-Z]{9}", x) else None


def clean_event(acc: str, e) -> dict | None:
    if not isinstance(e, dict) or e.get("kind") not in ("13D", "13G", "F4") or not _str(e.get("fund"), 20):
        return None
    iss = e.get("issuer") if isinstance(e.get("issuer"), dict) else {}
    out = {"kind": e["kind"], "fund": e["fund"][:20], "form": _str(e.get("form"), 30), "acc": acc,
           "fd": _date(e.get("fd")), "cik": _cik(e.get("cik")),
           "issuer": {"name": _str(iss.get("name"), 120), "cik": _cik(iss.get("cik")), "cusip": _cusip(iss.get("cusip")),
                      "ticker": _str(iss.get("ticker"), 12)},
           "doc_ciks": [c for c in (e.get("doc_ciks") or []) if _cik(c)] if isinstance(e.get("doc_ciks"), list) else [],
           "index_url": _str(e.get("index_url")), "doc_url": _str(e.get("doc_url"))}
    if out["fd"] is None:
        return None
    if e["kind"] == "F4":
        txs = e.get("txs") if isinstance(e.get("txs"), list) else []
        out["period"] = _date(e.get("period"))
        out["txs"] = [{"date": _date(t.get("date")), "code": _str(t.get("code"), 2), "ad": t.get("ad") if t.get("ad") in ("A", "D") else None,
                       "shares": _num(t.get("shares")), "price": _num(t.get("price")), "after": _num(t.get("after")),
                       "title": _str(t.get("title"), 60)} for t in txs if isinstance(t, dict)]
    else:
        ps = e.get("persons") if isinstance(e.get("persons"), list) else []
        out.update({"amend": e.get("amend") is True, "amend_no": _num(e.get("amend_no")),
                    "event_date": _date(e.get("event_date")), "rule": _str(e.get("rule"), 40),
                    "structured": e.get("structured") is True, "text": _str(e.get("text"), EXCERPT),
                    "persons": [{"name": _str(x.get("name"), 120) or "", "cik": _cik(x.get("cik")),
                                 "shares": _num(x.get("shares")), "pct": _num(x.get("pct"))}
                                for x in ps if isinstance(x, dict)]})
    return out


def clean_13f(f) -> dict | None:
    if not isinstance(f, dict) or not _date(f.get("period")) or not isinstance(f.get("lines"), list):
        return None
    lines = []
    for ln in f["lines"]:
        if not (isinstance(ln, list) and len(ln) == 7 and _cusip(ln[0])):
            continue
        sh, val = _num(ln[5]), _num(ln[6])
        if sh is None or val is None:
            continue
        lines.append([ln[0], ln[1] if isinstance(ln[1], str) else "", ln[2] if isinstance(ln[2], str) else "",
                      ln[3] if ln[3] in ("PUT", "CALL") else "", ln[4] if ln[4] in ("SH", "PRN") else "SH", sh, val])
    return {"period": _date(f["period"]), "fd": _date(f.get("fd")) or "", "acc": _str(f.get("acc"), 25),
            "amend": f.get("amend") is True, "amend_type": _str(f.get("amend_type"), 20),
            "report_type": _str(f.get("report_type"), 40), "skipped": _num(f.get("skipped")) or 0,
            "conf": f.get("conf") is True, "entries": int(f["entries"]) if _num(f.get("entries")) else None, "lines": lines}


def clean_filing(v) -> dict | None:
    if not isinstance(v, dict) or v.get("status") not in ("parsed", "failed"):
        return None
    out = {k: _str(v.get(k), 300) for k in ("fund", "cik", "form", "fd", "rd", "at", "err", "basis", "at_parsed")}
    out["status"] = v["status"]
    out["v"] = v.get("v") if _num(v.get("v")) is not None else None
    out["tries"] = int(_num(v.get("tries")) or 0)
    return out


def sanitize(filings: dict, events: dict, h13f: dict, state: dict, tickers: dict) -> int:
    n = 0
    for k in list(filings):
        c = clean_filing(filings[k]) if isinstance(k, str) and ACC_RE.fullmatch(k) else None
        if c is None:
            del filings[k]
            n += 1
        else:
            filings[k] = c
    for k in list(events):
        c = clean_event(k, events[k]) if isinstance(k, str) and ACC_RE.fullmatch(k) else None
        if c is None:
            del events[k]
            filings.pop(k, None)
            n += 1
        else:
            events[k] = c
    for code in list(h13f):
        h = h13f[code]
        fl = h.get("filings") if isinstance(h, dict) else None
        if not isinstance(fl, dict):
            n += int(bool(h))
            h13f[code] = {}
            continue
        for k in list(fl):
            c = clean_13f(fl[k]) if isinstance(k, str) and ACC_RE.fullmatch(k) else None
            if c is None:
                del fl[k]
                filings.pop(k, None)
                n += 1
            else:
                fl[k] = c
        h13f[code] = {"filings": fl}
    for key, ok in (("verified", lambda v: isinstance(v, dict) and isinstance(v.get("name", ""), str)),
                    ("pages_done", lambda v: isinstance(v, str))):
        d = state.get(key)
        if not isinstance(d, dict):
            state[key] = {}
            n += d is not None
            continue
        for k in list(d):
            if not (_cik(k) and ok(d[k])):
                del d[k]
                n += 1
    if not isinstance(state.get("last_success_at"), str):
        state["last_success_at"] = None
    for k in list(tickers):
        if not (_cik(k) and isinstance(tickers[k], str) and len(tickers[k]) <= 12):
            del tickers[k]
            n += 1
    return n


# ======================= 主流程 =======================
def run(root: Path, sec: Sec | None = None, today: dt.date | None = None) -> dict:
    P = Paths(root)
    errors: list[str] = []
    started = time.monotonic()
    funds_cfg = store.load(P.funds, {}, errors).get("funds") or []
    filings = store.load(P.filings, {}, errors)
    events = store.load(P.events, {}, errors)
    state = store.load(P.state, {}, errors)
    tickers = store.load(P.tickers, {}, errors)
    funds_cfg = [f for f in funds_cfg if isinstance(f, dict) and isinstance(f.get("code"), str)
                 and isinstance(f.get("ciks", {}), dict)]
    h13f: dict[str, dict] = {}
    for f in funds_cfg:
        h13f[f["code"]] = store.load(P.h13f_file(f["code"]), {}, errors)
    dropped = sanitize(filings, events, h13f, state, tickers)
    if dropped:
        errors.append(f"存储文件里有 {dropped} 条记录格式不对，已丢掉（会自动重新读取）。")

    today = today or dt.date.today()
    since_13 = today - dt.timedelta(days=BACKFILL_DAYS)
    since_13f = today - dt.timedelta(days=BACKFILL_13F_DAYS)
    verified = state.setdefault("verified", {})
    run_info = {"started_at": now_iso(), "ok": True, "new": 0, "failed": 0, "pending": 0, "errors": errors}

    own_sec = sec is None
    try:
        sec = sec or Sec(budget=Budget(RUN_SECONDS, RUN_REQUESTS))
    except RuntimeError as e:
        errors.append(str(e))
        run_info["ok"] = False
        return finish(P, funds_cfg, filings, events, h13f, state, tickers, run_info, started)

    try:
        # ---- 1. 发现
        todo: list[dict] = []
        cik_fund = {}
        skipped_lists = 0
        for f in funds_cfg:
            for cik, expect in (f.get("ciks") or {}).items():
                cik_fund[cik] = f
                if not sec.budget.ok():
                    skipped_lists += 1
                    continue
                try:
                    js = sec.json(submissions_url(cik))
                except httpx.HTTPError as e:
                    errors.append(f"{f.get('zh', f['code'])}：申报列表这次没取到（{type(e).__name__}），下次再试。")
                    continue
                if not isinstance(js, dict):
                    errors.append(f"{f.get('zh', f['code'])}：SEC 查不到 CIK {cik}")
                    continue
                if cik not in verified:
                    ok, name = verify_cik(js, expect)
                    if not ok:
                        errors.append(f"{f.get('zh', f['code'])}：CIK {cik} 在 SEC 的登记名是“{name}”，和名单不符，这个编号先不追。")
                        continue
                    verified[cik] = {"name": name, "at": now_iso()}
                try:
                    listed = list_filings(sec, cik, js, since_13, since_13f, state)
                except httpx.HTTPError:
                    errors.append(f"{f.get('zh', f['code'])}：更早的申报列表这次没取到，下次再补。")
                    state.get("pages_done", {}).pop(cik, None)
                    listed = []
                for r in listed:
                    old = filings.get(r["acc"])
                    if old and old.get("status") == "parsed" and old.get("v") == PARSER_VERSION:
                        continue
                    if old and old.get("status") == "failed" and old.get("tries", 0) >= MAX_TRIES \
                            and old.get("v") == PARSER_VERSION:
                        continue
                    if old and old.get("status") == "parsed" and old.get("fund") != f["code"]:
                        continue   # 同一份联合申报挂在两个名单 CIK 下：只算一次
                    r["fund"] = f["code"]
                    todo.append(r)

        if skipped_lists:
            errors.append(f"时间到了，还有 {skipped_lists} 个基金编号的申报列表没查，再点一次按钮会接着查。")

        # 同一份申报可能出现在两个 CIK 下（联合申报）：只留一个
        uniq: dict[str, dict] = {}
        for r in todo:
            uniq.setdefault(r["acc"], r)
        # 先做 13D/13G（最及时），再 Form 4，最后 13F；同类先新后旧
        prio = {**{k: 0 for k in FORMS_13}, **{k: 1 for k in FORMS_4}, **{k: 2 for k in FORMS_13F}}
        queue = sorted(uniq.values(), key=lambda r: r["fd"], reverse=True)
        queue.sort(key=lambda r: prio[r["form"]])          # 稳定排序：同类里保持“先新后旧”

        # ---- 2. 处理
        for r in queue:
            if not sec.budget.ok():
                run_info["pending"] += 1
                continue
            rec = filings.get(r["acc"]) or {}
            rec.update({"fund": r["fund"], "cik": r["cik"], "form": r["form"], "fd": r["fd"], "rd": r["rd"],
                        "at": r["at"]})
            if rec.get("v") != PARSER_VERSION:
                rec["tries"] = 0                                 # 解析规则升级了：重新给 3 次机会
            fund = cik_fund[r["cik"]]
            fund_ciks = set((fund.get("ciks") or {}).keys())
            try:
                if r["form"] in FORMS_13F:
                    item = fetch_13f(sec, r)
                    h13f[r["fund"]].setdefault("filings", {})[r["acc"]] = item
                    rec["basis"] = "SEC 索引编号"
                else:
                    item = fetch_13(sec, r) if r["form"] in FORMS_13 else fetch_4(sec, r)
                    rec["basis"] = check_owner(fund_ciks, item.get("doc_ciks") or [], strict=item["kind"] == "F4")
                    item.update({"fund": r["fund"], "fd": r["fd"], "acc": r["acc"], "cik": r["cik"],
                                 "index_url": index_html_url(r["cik"], r["acc"])})
                    events[r["acc"]] = item
                rec.update({"status": "parsed", "v": PARSER_VERSION, "err": None, "at_parsed": now_iso()})
                run_info["new"] += 1
            except SecBlocked:
                raise
            except httpx.HTTPError as e:
                # 网络问题 / SEC 临时出错：不算这份申报的错，下次再来，不扣次数
                rec.update({"status": "failed", "err": f"网络：{type(e).__name__}"})
                run_info["failed"] += 1
            except Exception as e:  # 文件本身读不懂
                rec.update({"status": "failed", "err": f"{type(e).__name__}: {e}"[:300],
                            "tries": int(rec.get("tries") or 0) + 1, "v": PARSER_VERSION})
                run_info["failed"] += 1
            filings[r["acc"]] = rec

        if run_info["pending"]:
            errors.append(f"这次时间到了，还有 {run_info['pending']} 份申报没读，再点一次按钮会接着读。")

        # ---- 3. 股票代码（SEC 官方 CIK→代码表；失败就用上次存的）
        try:
            tj = sec.json(TICKERS_URL) if sec.budget.ok() else None
            if isinstance(tj, dict):
                need = {str((e.get("issuer") or {}).get("cik") or "") for e in events.values() if isinstance(e, dict)}
                for row in tj.values():
                    c = str(row.get("cik_str", "")).zfill(10)
                    if c in need and row.get("ticker"):
                        tickers[c] = str(row["ticker"]).upper()
        except (httpx.HTTPError, ValueError):
            errors.append("股票代码表这次没取到，用上次的。")
    except SecBlocked as e:
        errors.append(str(e))
        run_info["ok"] = False
    finally:
        if own_sec and sec is not None:
            run_info["requests"] = sec.count
            sec.close()
        elif sec is not None:
            run_info["requests"] = sec.count
    return finish(P, funds_cfg, filings, events, h13f, state, tickers, run_info, started)


def finish(P, funds_cfg, filings, events, h13f, state, tickers, run_info, started) -> dict:
    run_info["seconds"] = round(time.monotonic() - started, 1)
    run_info["finished_at"] = now_iso()
    fails = [f"{v.get('fund')} {v.get('form')} {k}：{v.get('err')}" for k, v in filings.items()
             if isinstance(v, dict) and v.get("status") == "failed" and int(v.get("tries") or 0) >= MAX_TRIES]
    run_info["gave_up"] = fails[:20]
    store.save(P.filings, filings)
    store.save(P.events, events)
    store.save(P.state, state)
    store.save(P.tickers, tickers)
    for code, h in h13f.items():
        if h:
            store.save(P.h13f_file(code), h, compact=True)
    view = build.build_all(P, funds_cfg, events, h13f, tickers, filings, state, run_info)
    return view


if __name__ == "__main__":
    v = run(Path(__file__).resolve().parent.parent)
    lr = v.get("last_run", {})
    print(f"完成：新读 {lr.get('new')} 份，失败 {lr.get('failed')}，未完成 {lr.get('pending')}，"
          f"请求 {lr.get('requests')} 次，用时 {lr.get('seconds')} 秒")
    for e in lr.get("errors") or []:
        print("提醒：", e)
    sys.exit(0 if lr.get("ok") else 1)
