"""Schedule 13D / 13G 解析。

两个时代：
  * 2024-12-18 起：结构化 XML（表单类型写作 "SCHEDULE 13G" / "SCHEDULE 13D" 及 "/A"），primary_doc.xml。
    13G 与 13D 的标签名不一样（下面两张对照表是对着 SEC 真实申报文件核对过的）：
        字段           13G (ns .../schedule13g)                                   13D (ns .../schedule13D)
        发行人 CIK      issuerCik                                                   issuerCIK
        CUSIP          issuerCusipNumber                                           issuerCUSIP
        事件日          eventDateRequiresFilingThisStatement                        dateOfEvent
        申报人          coverPageHeaderReportingPersonDetails/reportingPersonName   reportingPersonInfo/reportingPersonName
        申报人 CIK      （封面没有；用 headerData 的 filer cik）                      reportingPersonCIK
        持股数          reportingPersonBeneficiallyOwnedAggregateNumberOfShares     aggregateAmountOwned
        比例            classPercent                                                percentOfClass
  * 之前：旧式 "SC 13G" / "SC 13D"，只有 HTML/纯文本。用正则尽力读“第 9 行 / 第 11 行”，
    读不准就留空（宁缺毋错），预警照发，但数字栏为空并注明“需人工看原文”。
"""
from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass, field
from decimal import Decimal

from xmlutil import (iter_local, norm_cik, norm_cusip, parse_xml, text_of,
                                     to_date, to_decimal)


@dataclass
class ReportingPerson:
    name: str
    cik: str | None
    shares: Decimal | None
    pct: Decimal | None
    sole_voting: Decimal | None = None
    shared_voting: Decimal | None = None
    type_code: str | None = None


@dataclass
class Parsed13:
    schedule: str                     # 13D | 13G
    form_type: str
    is_amendment: bool
    amendment_no: int | None
    event_date: dt.date | None
    issuer_cik: str | None
    issuer_name: str | None
    cusip: str | None
    filer_cik: str | None
    rule: str | None
    persons: list[ReportingPerson] = field(default_factory=list)
    structured: bool = True
    purpose_text: str | None = None   # 13D Item 4（交易目的），给 LLM 很有用


def is_schedule13(form_type: str) -> bool:
    f = form_type.upper()
    return f.startswith(("SCHEDULE 13D", "SCHEDULE 13G", "SC 13D", "SC 13G", "SC13D", "SC13G"))


def schedule_of(form_type: str) -> str:
    return "13D" if "13D" in form_type.upper() else "13G"


def parse_xml_13(xml: str | bytes) -> Parsed13:
    root = parse_xml(xml)
    ns = root.tag.split("}")[0].lower() if root.tag.startswith("{") else ""
    form_type = text_of(root, "headerData", "submissionType") or ""
    schedule = "13D" if ("schedule13d" in ns or "13D" in form_type.upper()) else "13G"
    amend_no = text_of(root, "amendmentNo")
    p = Parsed13(
        schedule=schedule,
        form_type=form_type,
        is_amendment=form_type.upper().endswith("/A") or bool(amend_no and amend_no != "0"),
        amendment_no=int(amend_no) if amend_no and amend_no.isdigit() else None,
        event_date=to_date(text_of(root, "eventDateRequiresFilingThisStatement") or text_of(root, "dateOfEvent")),
        issuer_cik=norm_cik(text_of(root, "issuerCik") or text_of(root, "issuerCIK")),
        issuer_name=text_of(root, "coverPageHeader", "issuerName") or text_of(root, "issuerName"),
        cusip=norm_cusip(text_of(root, "issuerCusipNumber") or text_of(root, "issuerCUSIP")),
        filer_cik=norm_cik(text_of(root, "headerData", "filerCredentials", "cik")),
        rule=text_of(root, "designateRulePursuantThisScheduleFiled"),
        purpose_text=text_of(root, "transactionPurpose"),
    )
    if schedule == "13G":
        blocks = list(iter_local(root, "coverPageHeaderReportingPersonDetails"))
        for b in blocks:
            p.persons.append(ReportingPerson(
                name=text_of(b, "reportingPersonName") or "",
                cik=None,
                shares=to_decimal(text_of(b, "reportingPersonBeneficiallyOwnedAggregateNumberOfShares")),
                pct=to_decimal(text_of(b, "classPercent")),
                sole_voting=to_decimal(text_of(b, "soleVotingPower")),
                shared_voting=to_decimal(text_of(b, "sharedVotingPower")),
                type_code=text_of(b, "typeOfReportingPerson"),
            ))
    else:
        for b in iter_local(root, "reportingPersonInfo"):
            p.persons.append(ReportingPerson(
                name=text_of(b, "reportingPersonName") or "",
                cik=norm_cik(text_of(b, "reportingPersonCIK")),
                shares=to_decimal(text_of(b, "aggregateAmountOwned")),
                pct=to_decimal(text_of(b, "percentOfClass")),
                sole_voting=to_decimal(text_of(b, "soleVotingPower")),
                shared_voting=to_decimal(text_of(b, "sharedVotingPower")),
                type_code=text_of(b, "typeOfReportingPerson"),
            ))
    return p


# ---------------- 旧式 HTML / 文本 ----------------
_TAG_RE = re.compile(r"<[^>]+>")
_ROW9 = re.compile(r"\(?\b9\b\)?\.?\s*Aggregate\s+Amount\s+Beneficially\s+Owned[^0-9]{0,200}?([\d,]{1,20}(?:\.\d+)?)",
                   re.I | re.S)
_ROW11 = re.compile(r"\(?\b1[13]\b\)?\.?\s*Percent\s+of\s+Class\s+Represented"
                    r"(?:\s+by\s+Amount\s+in\s+Row\s*\(?\s*\d+\s*\)?)?[^0-9]{0,200}?(\d{1,3}(?:\.\d+)?)\s*%?",
                    re.I | re.S)
_CUSIP = re.compile(r"CUSIP\s*(?:No\.?|Number)?\s*[:#]?\s*([0-9A-Z]{6}[\s-]?[0-9A-Z]{2}[\s-]?[0-9A-Z])", re.I)
_EVENT = re.compile(r"\(Date of Event Which Requires Filing[^)]*\)", re.I)


def html_to_text(doc: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", doc)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|td|th|li)>", "\n", t)
    t = html.unescape(_TAG_RE.sub(" ", t))
    return re.sub(r"[ \t\xa0]+", " ", t)


def parse_legacy_13(doc: str, form_type: str) -> Parsed13:
    text = html_to_text(doc)
    m9, m11, mc = _ROW9.search(text), _ROW11.search(text), _CUSIP.search(text)
    shares = to_decimal(m9.group(1)) if m9 else None
    pct = to_decimal(m11.group(1)) if m11 else None
    if pct is not None and not (0 <= pct <= 100):
        pct = None
    ev = None
    me = _EVENT.search(text)
    if me:
        before = text[max(0, me.start() - 80):me.start()]
        dm = re.findall(r"([A-Z][a-z]+ \d{1,2}, \d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{1,2} [A-Z][a-z]+ \d{4})", before)
        ev = to_date(dm[-1]) if dm else None
    return Parsed13(
        schedule=schedule_of(form_type), form_type=form_type,
        is_amendment=form_type.upper().endswith("/A"), amendment_no=None, event_date=ev,
        issuer_cik=None, issuer_name=None, cusip=norm_cusip(mc.group(1)) if mc else None,
        filer_cik=None, rule=None, structured=False,
        persons=[ReportingPerson(name="", cik=None, shares=shares, pct=pct)],
    )
