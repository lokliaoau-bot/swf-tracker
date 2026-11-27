"""SEC EDGAR 客户端（合规版）。

SEC 的规矩（大白话）：
  * 每个请求都要带 User-Agent，写明“你是谁 + 联系邮箱”。从环境变量 SEC_USER_AGENT 读（GitHub 仓库的 Secret），不写进代码。
  * 同一 IP 每秒最多 10 次。这里限 8 次。
  * 429 / 5xx：等一会儿再试。403：多半是被拦了，整轮立刻停，不要继续刷（越刷封得越久）。
"""
from __future__ import annotations

import os
import random
import time

import httpx

SEC_HOSTS = ("www.sec.gov", "data.sec.gov")


class SecBlocked(RuntimeError):
    pass


class SecBadResponse(httpx.HTTPError):
    """SEC 回了 200 但内容不是 JSON（比如维护页面）：当作临时故障，不算申报本身的错。"""


class Budget:
    """一次运行的总时间 / 总请求数上限。到了就停，没做完的下次接着做。"""

    def __init__(self, seconds: float, requests: int):
        self.deadline = time.monotonic() + seconds
        self.left = requests

    def ok(self) -> bool:
        return self.left > 0 and time.monotonic() < self.deadline


class Sec:
    def __init__(self, user_agent: str | None = None, rps: float = 8.0, transport=None,
                 retries: int = 5, budget: Budget | None = None, sleep=time.sleep):
        ua = (user_agent if user_agent is not None else os.environ.get("SEC_USER_AGENT", "")).strip()
        if "@" not in ua or len(ua.split()) < 2:
            raise RuntimeError("没有配置 SEC_USER_AGENT（格式：名字 + 空格 + 邮箱）。"
                               "请在 GitHub 仓库 Settings → Secrets and variables → Actions 里添加。")
        self.http = httpx.Client(headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"},
                                 timeout=30, follow_redirects=True, transport=transport)
        self.gap = 1.0 / rps
        self.last = 0.0
        self.retries = retries
        self.budget = budget or Budget(3600, 100000)
        self.sleep = sleep
        self.count = 0

    def close(self) -> None:
        self.http.close()

    def _wait(self) -> None:
        d = self.last + self.gap - time.monotonic()
        if d > 0:
            self.sleep(d)
        self.last = time.monotonic()

    def get(self, url: str) -> httpx.Response | None:
        """返回 200 的响应；404 返回 None；其他错误抛异常。"""
        host = httpx.URL(url).host
        if host not in SEC_HOSTS:
            raise ValueError(f"只允许访问 SEC：{host}")
        delay = 1.0
        for attempt in range(1, self.retries + 1):
            self._wait()
            self.count += 1
            self.budget.left -= 1
            try:
                r = self.http.get(url)
            except httpx.HTTPError:
                if attempt == self.retries:
                    raise
                self.sleep(delay + random.uniform(0, 0.3))
                delay = min(delay * 2, 30)
                continue
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
            if r.status_code == 403:
                raise SecBlocked("SEC 拒绝访问（403）：多半是 SEC_USER_AGENT 格式不对，或者请求太快被临时封了。过 10 分钟再试。")
            if r.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                ra = r.headers.get("Retry-After", "")
                wait = float(ra) if ra.replace(".", "", 1).isdigit() else delay
                self.sleep(min(wait, 60) + random.uniform(0, 0.3))
                delay = min(delay * 2, 30)
                continue
            raise httpx.HTTPStatusError(f"SEC 返回 {r.status_code}：{url}", request=r.request, response=r)
        raise RuntimeError("unreachable")

    def json(self, url: str):
        r = self.get(url)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            raise SecBadResponse(f"SEC 返回的不是数据（可能在维护）：{url}") from None

    def text(self, url: str) -> str | None:
        r = self.get(url)
        return r.text if r is not None else None


# ---- 网址 ----
def submissions_url(cik: str) -> str:
    return f"https://data.sec.gov/submissions/CIK{cik}.json"


def submissions_page_url(name: str) -> str:
    return f"https://data.sec.gov/submissions/{name}"


def base_url(cik: str, acc: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"


def index_json_url(cik: str, acc: str) -> str:
    return base_url(cik, acc) + "/index.json"


def index_html_url(cik: str, acc: str) -> str:
    return f"{base_url(cik, acc)}/{acc}-index.htm"


TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
