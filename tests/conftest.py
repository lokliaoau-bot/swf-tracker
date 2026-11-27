import json
import pathlib
import shutil
import sys

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))

from sec import Budget, Sec  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
QIA, PIF = "0001441449", "0001767640"
UA = "SWF Test test@example.com"
B = "https://www.sec.gov/Archives/edgar/data"


def fx(name: str) -> str:
    return (FIX / name).read_text()


def subs(cik: str, name: str, rows: list[tuple], files: list | None = None, forms_extra=()) -> dict:
    """rows: (accession, form, filingDate, reportDate, primaryDocument)，最新的在前（和 SEC 一样）"""
    return {"cik": str(int(cik)), "name": name, "formerNames": [], "filings": {"recent": {
        "accessionNumber": [r[0] for r in rows] + [f"0000000000-20-{i:06d}" for i, _ in enumerate(forms_extra)],
        "form": [r[1] for r in rows] + list(forms_extra),
        "filingDate": [r[2] for r in rows] + ["2020-01-01"] * len(forms_extra),
        "reportDate": [r[3] for r in rows] + [""] * len(forms_extra),
        "acceptanceDateTime": [r[2] + "T16:05:26.000Z" for r in rows] + [""] * len(forms_extra),
        "primaryDocument": [r[4] for r in rows] + ["x.htm"] * len(forms_extra)}, "files": files or []}}


def idx(*names: str) -> dict:
    return {"directory": {"item": [{"name": n} for n in names]}}


class FakeSEC:
    def __init__(self):
        self.routes: dict[str, tuple[int, str, dict]] = {}
        self.calls: list[str] = []
        self.inject: dict[str, list[tuple[int, dict]]] = {}
        self.add(f"https://data.sec.gov/submissions/CIK{QIA}.json", subs(QIA, "Qatar Investment Authority", [
            ("0001140361-26-000200", "SCHEDULE 13G/A", "2026-08-14", "", "xslSCHEDULE_13G_X01/primary_doc.xml"),
            ("0001140361-26-000150", "4", "2026-03-27", "2026-03-26", "xslF345X05/form4.xml"),
            ("0001140361-26-000100", "SCHEDULE 13G", "2026-03-24", "", "xslSCHEDULE_13G_X01/primary_doc.xml"),
            ("0001140361-26-000090", "8-K", "2026-03-01", "", "x.htm"),
        ]))
        self.add(f"https://data.sec.gov/submissions/CIK{PIF}.json", subs(PIF, "Public Investment Fund", [
            ("0001011438-26-000003", "SCHEDULE 13D", "2026-08-20", "", "xslSCHEDULE_13D_X01/primary_doc.xml"),
            ("0001011438-26-000002", "13F-HR", "2026-08-14", "2026-06-30", "xslForm13F_X02/primary_doc.xml"),
            ("0001011438-26-000001", "13F-HR", "2026-05-15", "2026-03-31", "xslForm13F_X02/primary_doc.xml"),
            ("0001011438-25-000009", "SC 13G", "2025-03-05", "", "legacy_sc13g.htm"),
        ]))
        self.add(f"{B}/1441449/000114036126000100/primary_doc.xml", fx("sched13g_initial.xml"))
        self.add(f"{B}/1441449/000114036126000200/primary_doc.xml", fx("sched13g_amend.xml"))
        self.add(f"{B}/1441449/000114036126000150/form4.xml", fx("form4.xml"))
        self.add(f"{B}/1767640/000101143826000001/index.json", idx("primary_doc.xml", "infotable.xml"))
        self.add(f"{B}/1767640/000101143826000001/primary_doc.xml", fx("13f_cover_q1.xml"))
        self.add(f"{B}/1767640/000101143826000001/infotable.xml", fx("13f_info_q1.xml"))
        self.add(f"{B}/1767640/000101143826000002/index.json",
                 idx("primary_doc.xml", "INFORMATION TABLE FOR FORM 13F 29816.xml"))
        self.add(f"{B}/1767640/000101143826000002/primary_doc.xml", fx("13f_cover_q2.xml"))
        self.add(f"{B}/1767640/000101143826000002/INFORMATION%20TABLE%20FOR%20FORM%2013F%2029816.xml",
                 fx("13f_info_q2.xml"))
        self.add(f"{B}/1767640/000101143826000003/primary_doc.xml", fx("sched13d.xml"))
        self.add(f"{B}/1767640/000101143825000009/index.json", idx("legacy_sc13g.htm"))
        self.add(f"{B}/1767640/000101143825000009/legacy_sc13g.htm", fx("legacy_sc13g.htm"))
        self.add(f"{B}/1767640/000101143825000009/0001011438-25-000009-index-headers.html",
                 "<html><pre>&lt;SUBJECT-COMPANY&gt;\n&lt;COMPANY-DATA&gt;\n&lt;CONFORMED-NAME&gt;EXAMPLE LEGACY CORP\n"
                 "&lt;CIK&gt;0007777777\n</pre></html>")
        self.add("https://www.sec.gov/files/company_tickers.json", json.loads(fx("company_tickers.json")))

    def add(self, url, body, status=200, headers=None):
        text = json.dumps(body) if isinstance(body, (dict, list)) else body
        self.routes[url] = (status, text, headers or {})

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        assert "@" in request.headers.get("user-agent", "")
        if self.inject.get(url):
            st, hd = self.inject[url].pop(0)
            return httpx.Response(st, headers=hd, text="")
        if url in self.routes:
            st, text, hd = self.routes[url]
            return httpx.Response(st, text=text, headers=hd)
        return httpx.Response(404, text="not found")


@pytest.fixture
def fake():
    return FakeSEC()


def make_sec(fake, budget=None):
    return Sec(user_agent=UA, rps=10000, transport=httpx.MockTransport(fake.handler), budget=budget,
               sleep=lambda s: None)


@pytest.fixture
def repo(tmp_path):
    """一个临时“仓库”：只有名单文件，只留 QIA 和 PIF 两家（其余 CIK 在假 SEC 里查不到）。"""
    (tmp_path / "scraper").mkdir()
    cfg = json.loads((ROOT / "scraper" / "funds.json").read_text())
    cfg["funds"] = [f for f in cfg["funds"] if f["code"] in ("QIA", "PIF", "HKMA")]
    (tmp_path / "scraper" / "funds.json").write_text(json.dumps(cfg, ensure_ascii=False))
    return tmp_path


@pytest.fixture
def read(repo):
    def _r(rel):
        return json.loads((repo / rel).read_text())
    return _r


__all__ = ["Budget", "shutil"]
