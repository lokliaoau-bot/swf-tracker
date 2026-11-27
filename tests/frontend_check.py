"""网页检查（Playwright + Chromium）：/usr/local/bin/python3 tests/frontend_check.py

用假 SEC 跑一遍抓取生成数据，起一个本地网页服务，然后检查：
  页面能读出数据、三个页签和基金筛选、13F 明细按需加载、恶意数据不会变成网页代码、
  手机宽度不横向溢出、按钮在没有令牌时提示设置、模拟 GitHub API 的完整抓取流程、浏览器没有报错。
"""
from __future__ import annotations

import datetime as dt
import functools
import http.server
import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))
sys.path.insert(0, str(ROOT / "tests"))

import run  # noqa: E402
from conftest import FakeSEC, make_sec  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

OK = []


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)
    OK.append(msg)


def build_site() -> Path:
    site = Path(tempfile.mkdtemp())
    for f in ["index.html", "manifest.webmanifest", "icon-192.png", "icon-512.png", "apple-touch-icon.png"]:
        shutil.copy(ROOT / f, site / f)
    (site / "scraper").mkdir()
    shutil.copy(ROOT / "scraper" / "funds.json", site / "scraper" / "funds.json")
    fake = FakeSEC()
    run.run(site, sec=make_sec(fake), today=dt.date.today())
    # 注入恶意数据：公司名带 HTML、链接是 javascript:
    v = json.loads((site / "data" / "view.json").read_text())
    v["events"][0]["issuer"]["name"] = '<img src=x onerror="window.__xss=1">EVIL'
    v["events"][0]["index_url"] = "javascript:window.__xss=2"
    v["events"][0]["doc_url"] = "https://evil.example.com/x"
    (site / "data" / "view.json").write_text(json.dumps(v, ensure_ascii=False))
    return site


def serve(site: Path):
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    h.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/index.html"


def main():
    site = build_site()
    srv, url = serve(site)
    errors = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1200, "height": 900})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "fonts.g" not in m.text else None)
        pg.goto(url)
        pg.wait_for_selector("#funds .fund >> nth=11")
        check(pg.locator("#funds .fund").count() == 12, "基金格子：全部 + 11 家")
        check("这段时间没有" in pg.inner_text("#view"), "默认近 90 天，没有时给出提示")
        pg.click('#daysSeg button[data-days="0"]')
        check("EVIL" in pg.inner_text("#view") and pg.evaluate("window.__xss") is None, "恶意公司名只当文字显示")
        check(pg.locator('a[href^="javascript"]').count() == 0, "javascript: 链接被挡掉")
        check(pg.locator('a[href*="evil.example"]').count() == 0, "非 SEC 网址被挡掉")
        pg.click('#daysSeg button[data-days="0"]')
        txt = pg.inner_text("#view")
        check("增持" in txt and "新进（首次超过5%）" in txt, "大股东公告页显示方向")
        check("+2.50 个百分点" in txt and "约 +$7,500万" in txt, "显示比例变化和估算金额")
        check("Investment purposes" not in txt, "13D 目的默认折叠")
        pg.click("text=详情和原文 >> nth=0")
        pg.click('#dirSeg button[data-dir="down"]')
        check(pg.locator(".card").count() == 0, "卖出方向筛选（样本里没有卖出）")
        pg.click('#dirSeg button[data-dir="all"]')
        pg.fill("#q", "robotics")
        check(pg.locator(".card").count() == 2, "搜索公司名")
        pg.fill("#q", "exbd")
        check(pg.locator(".card").count() == 1, "搜索股票代码")
        pg.fill("#q", "")
        # 基金筛选
        pg.click("#funds .fund >> text=卡塔尔投资局")
        check(all("卡塔尔投资局" in t for t in pg.locator(".card .meta").all_inner_texts()), "按基金筛选")
        pg.click("#funds .fund >> text=全部基金")
        # Form 4
        pg.click('#tabs button[data-tab="ins"]')
        t4 = pg.inner_text("#view")
        check("净买入" in t4 and "$2,550万" in t4 and "市场买入（P）" in t4, "Form 4 页")
        # 13F
        pg.click('#tabs button[data-tab="q"]')
        tq = pg.inner_text("#view")
        check("沙特公共投资基金" in tq and "新建仓 1" in tq.replace("\n", " "), "13F 汇总卡片")
        check("卡塔尔投资局" in tq and "不交 13F" in tq, "不交 13F 的基金有说明")
        pg.click("text=看全部变化和持仓")
        pg.wait_for_selector("table")
        check(pg.locator("tbody tr").count() == 5, "13F 明细按需加载（4 只股票 + 1 个期权）")
        check("看涨期权" in pg.inner_text("table"), "期权行标出来")
        # 没有令牌时点按钮
        pg.click("#runBtn")
        check(pg.locator("#settings[open]").count() == 1 and "Token" in pg.inner_text("#status"), "没令牌时提示设置")

        # 手机宽度
        m = b.new_page(viewport={"width": 375, "height": 800}, is_mobile=True)
        m.on("pageerror", lambda e: errors.append(str(e)))
        m.goto(url)
        m.wait_for_selector("#funds .fund >> nth=11")
        for tab in ("own", "ins", "q"):
            m.click(f'#tabs button[data-tab="{tab}"]')
            sw = m.evaluate("document.documentElement.scrollWidth")
            check(sw <= 376, f"手机宽度不横向溢出（{tab}：{sw}px）")
        m.screenshot(path=str(ROOT / "tests" / "screenshot-mobile.png"), full_page=False)

        # 模拟 GitHub API：完整抓取流程
        g = b.new_page(viewport={"width": 1200, "height": 900})
        g.on("pageerror", lambda e: errors.append(str(e)))
        calls = {"dispatch": None, "runs": 0}
        view = (site / "data" / "view.json").read_text()

        def handle(route):
            u = route.request.url
            if "/dispatches" in u:
                calls["dispatch"] = json.loads(route.request.post_data)
                return route.fulfill(status=204, body="")
            if "/runs" in u:
                calls["runs"] += 1
                assert "branch=dev-x" in u, u
                runs = [] if calls["runs"] == 1 else [{"id": 99, "status": "completed" if calls["runs"] > 2 else "in_progress",
                                                        "conclusion": "success", "html_url": "https://github.com/x"}]
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"workflow_runs": runs}))
            if "/contents/data/view.json" in u:
                assert "ref=dev-x" in u
                return route.fulfill(status=200, content_type="application/json", body=view)
            return route.fulfill(status=404, body="{}")
        g.route("https://api.github.com/**", handle)
        g.add_init_script("localStorage.setItem('swf_owner','o');localStorage.setItem('swf_repo','r');"
                          "localStorage.setItem('swf_branch','dev-x');localStorage.setItem('swf_token','t')")
        g.goto(url)
        g.wait_for_selector("#funds .fund >> nth=11")
        g.click("#runBtn")
        g.wait_for_function("document.getElementById('status').textContent.includes('抓取完成')", timeout=40000)
        check(calls["dispatch"] == {"ref": "dev-x"}, "按钮按设置的分支触发工作流")
        check("新读 7 份" in g.inner_text("#status"), "完成后显示新读几份")
        b.close()
    srv.shutdown()
    bad = [e for e in errors if "Failed to load resource" not in e]
    check(not bad, f"浏览器没有报错：{bad}")
    print("\n".join("ok  " + x for x in OK))
    print("ALL FRONTEND CHECKS PASSED")


if __name__ == "__main__":
    main()
