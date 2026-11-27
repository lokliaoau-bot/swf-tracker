"""Form 4（内部人/10%以上大股东交易）解析。主权基金只有在持股超 10% 或派了董事时才会交 Form 4。"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from xmlutil import iter_local, norm_cik, parse_xml, text_of, to_date, to_decimal


@dataclass
class Tx:
    line_no: int
    security_title: str | None
    tx_date: dt.date | None
    code: str
    acquired_disposed: str
    shares: Decimal
    price: Decimal | None
    owned_after: Decimal | None

    @property
    def value(self) -> Decimal | None:
        return (self.shares * self.price) if self.price is not None else None


@dataclass
class Parsed4:
    issuer_cik: str | None
    issuer_name: str | None
    ticker: str | None
    owner_ciks: list[str]
    period: dt.date | None
    txs: list[Tx] = field(default_factory=list)


def _v(el, *path) -> str | None:
    """Form 4 的数值都包在 <value> 里：<transactionShares><value>100</value></transactionShares>。"""
    return text_of(el, *path, "value") or text_of(el, *path)


def parse_form4(xml: str | bytes) -> Parsed4:
    root = parse_xml(xml)
    p = Parsed4(
        issuer_cik=norm_cik(text_of(root, "issuer", "issuerCik")),
        issuer_name=text_of(root, "issuer", "issuerName"),
        ticker=(text_of(root, "issuer", "issuerTradingSymbol") or "").upper() or None,
        owner_ciks=[c for c in (norm_cik(text_of(o, "rptOwnerCik")) for o in iter_local(root, "reportingOwnerId")) if c],
        period=to_date(text_of(root, "periodOfReport")),
    )
    for i, t in enumerate(iter_local(root, "nonDerivativeTransaction"), start=1):
        shares = to_decimal(_v(t, "transactionShares"))
        if shares is None:
            continue
        p.txs.append(Tx(
            line_no=i,
            security_title=_v(t, "securityTitle"),
            tx_date=to_date(_v(t, "transactionDate")),
            code=text_of(t, "transactionCoding", "transactionCode") or "",
            acquired_disposed=_v(t, "transactionAcquiredDisposedCode") or "",
            shares=shares,
            price=to_decimal(_v(t, "transactionPricePerShare")),
            owned_after=to_decimal(_v(t, "sharesOwnedFollowingTransaction")),
        ))
    return p
