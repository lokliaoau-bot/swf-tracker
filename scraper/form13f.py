"""13F-HR 解析：封面（primary_doc.xml）+ 持仓表（information table XML）。

要点：
  * 2023-01-03 起提交的 13F，`value` 单位是“美元”；之前是“千美元”。按申报日自动换算。
  * 同一 CUSIP 可能拆成多行（不同 otherManager / 投资决策权），对比前先合并。
  * 修正申报 13F-HR/A 分两种：RESTATEMENT（整份替换）和 NEW HOLDINGS（只补漏的几行）。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from xmlutil import iter_local, norm_cusip, parse_xml, text_of, to_date, to_decimal

VALUE_IN_DOLLARS_FROM = dt.date(2023, 1, 3)


@dataclass
class CoverPage:
    period_of_report: dt.date | None
    is_amendment: bool
    amendment_type: str | None          # RESTATEMENT | NEW HOLDINGS | None
    report_type: str | None             # 13F HOLDINGS REPORT | 13F NOTICE | 13F COMBINATION REPORT
    manager_name: str | None
    entry_total: int | None
    value_total: Decimal | None
    confidential: bool = False          # isConfidentialOmitted：有持仓申请保密、没放进持仓表


@dataclass
class Line:
    cusip: str
    issuer_name: str
    title_of_class: str
    put_call: str
    share_type: str
    shares: Decimal
    value_usd: Decimal
    figi: str | None = None


@dataclass
class Parsed13F:
    cover: CoverPage
    lines: list[Line] = field(default_factory=list)
    skipped: int = 0      # 读不准、被丢掉的行数（宁缺毋错）


def parse_cover(xml: str | bytes) -> CoverPage:
    root = parse_xml(xml)
    is_amend = (text_of(root, "isAmendment") or "").lower() in ("true", "y", "1")
    entry_total = text_of(root, "tableEntryTotal")
    return CoverPage(
        period_of_report=to_date(text_of(root, "periodOfReport") or text_of(root, "reportCalendarOrQuarter")),
        is_amendment=is_amend,
        amendment_type=(text_of(root, "amendmentType") or None) if is_amend else None,
        report_type=text_of(root, "reportType"),
        manager_name=text_of(root, "filingManager", "name"),
        entry_total=int(entry_total) if entry_total and entry_total.isdigit() else None,
        value_total=to_decimal(text_of(root, "tableValueTotal")),
        confidential=(text_of(root, "isConfidentialOmitted") or "").lower() in ("true", "y", "1"),
    )


def parse_info_table(xml: str | bytes, filing_date: dt.date | None) -> tuple[list[Line], int]:
    root = parse_xml(xml)
    multiplier = Decimal(1) if (filing_date is None or filing_date >= VALUE_IN_DOLLARS_FROM) else Decimal(1000)
    lines: list[Line] = []
    skipped = 0
    for it in iter_local(root, "infoTable"):
        cusip = norm_cusip(text_of(it, "cusip"))
        shares = to_decimal(text_of(it, "sshPrnamt"))
        value = to_decimal(text_of(it, "value"))
        if not cusip or shares is None or value is None:
            skipped += 1
            continue
        lines.append(Line(
            cusip=cusip,
            issuer_name=(text_of(it, "nameOfIssuer") or "").upper(),
            title_of_class=(text_of(it, "titleOfClass") or "").upper(),
            put_call=(text_of(it, "putCall") or "").upper(),
            share_type=(text_of(it, "sshPrnamtType") or "SH").upper(),
            shares=shares,
            value_usd=value * multiplier,
            figi=text_of(it, "figi"),
        ))
    return lines, skipped


def aggregate(lines: list[Line]) -> list[Line]:
    """同一 (CUSIP, 看涨/看跌, 类别, 股/债) 合并成一行。"""
    acc: dict[tuple, Line] = {}
    for ln in lines:
        k = (ln.cusip, ln.put_call, ln.title_of_class, ln.share_type)
        if k in acc:
            a = acc[k]
            a.shares += ln.shares
            a.value_usd += ln.value_usd
        else:
            acc[k] = Line(**ln.__dict__)
    return list(acc.values())


def pick_info_table_file(index_items: list[dict]) -> str | None:
    """从 index.json 的文件列表里挑出持仓表 XML（文件名各家不一样）。"""
    xmls = [i["name"] for i in index_items if i.get("name", "").lower().endswith(".xml")]
    cands = [n for n in xmls if n.lower() != "primary_doc.xml"]
    for n in cands:
        if "info" in n.lower() or "table" in n.lower():
            return n
    return cands[0] if cands else None
