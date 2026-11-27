"""XML 小工具：不管命名空间，按“本地标签名”找节点。

SEC 各种表单的命名空间不一样（schedule13g / schedule13D / thirteenf / 无命名空间的 Form 4），
用本地名查找可以一套代码通吃，也不怕 SEC 以后换 schemaVersion。
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from typing import Iterator
from xml.etree import ElementTree as ET


def parse_xml(text: str | bytes) -> ET.Element:
    if isinstance(text, str):
        text = text.encode("utf-8")
    # 不解析外部实体（ElementTree 默认不展开外部实体，足够安全）
    return ET.fromstring(text)


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].split(":")[-1]


def iter_local(el: ET.Element, name: str) -> Iterator[ET.Element]:
    for e in el.iter():
        if local(e.tag) == name:
            yield e


def find_local(el: ET.Element | None, *path: str) -> ET.Element | None:
    """按路径逐级找（每一级可跨多层）。find_local(root, 'headerData', 'cik')。"""
    cur = el
    for name in path:
        if cur is None:
            return None
        cur = next(iter_local(cur, name), None)
    return cur


def text_of(el: ET.Element | None, *path: str) -> str | None:
    node = find_local(el, *path) if path else el
    if node is None or node.text is None:
        return None
    t = node.text.strip()
    return t or None


def to_decimal(s: str | None) -> Decimal | None:
    if s is None:
        return None
    s = s.strip().replace(",", "").replace("$", "").replace("%", "")
    if s in ("", "-", "N/A", "n/a"):
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


_DATE_FORMATS = ("%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d", "%Y%m%d", "%d %B %Y", "%B %d, %Y")


def to_date(s: str | None) -> dt.date | None:
    if not s:
        return None
    s = s.strip()
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    return None


def norm_cik(s: str | None) -> str | None:
    if not s:
        return None
    digits = re.sub(r"\D", "", s)
    return digits.zfill(10) if digits and int(digits) > 0 else None


def norm_cusip(s: str | None) -> str | None:
    if not s:
        return None
    c = re.sub(r"[^0-9A-Za-z]", "", s).upper()
    if len(c) != 9 or c == "000000000":
        return None
    return c
