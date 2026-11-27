"""网页检查（Playwright + Chromium）：/usr/local/bin/python3 tests/frontend_check.py

用假 SEC 跑一遍抓取生成数据，起一个本地网页服务，然后检查：
  页面能读出数据、每家基金一页（切换条 / 翻页按钮 / 方向键 / 返回键 / 手机滑动）、时间线按月分组和排序、
  推测和把握、详细数据的三个页签跟着当前基金走、13F 明细按需加载、恶意数据不会变成网页代码、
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
        pg.wait_for_selector("#pages .chip >> nth=11")
        check(pg.locator("#pages .chip").count() == 12, "顶上切换条：总览 + 11 家基金")
        check(pg.locator(".ocard").count() == 11 and "所有基金最近的 20 个动作" in pg.inner_text("#page"), "总览：每家一张卡片 + 最近动作")
        check("EVIL" in pg.inner_text("#page") and pg.evaluate("window.__xss") is None, "恶意公司名只当文字显示（时间线）")
        check(pg.locator('a[href^="javascript"]').count() == 0, "javascript: 链接被挡掉")
        check(pg.locator('a[href*="evil.example"]').count() == 0, "非 SEC 网址被挡掉")
        check(not pg.locator("#deep").evaluate("d => d.open"), "详细数据默认收起")
        # 每家基金一页
        pg.click("#pages .chip >> text=沙特 PIF")
        pg.wait_for_selector('#page[data-page="PIF"]')
        tp = pg.inner_text("#page")

        check("沙特公共投资基金" in tp and "净买入美股" in tp and "高度集中" in tp, "基金页：一句话画像")
        check("重仓新买（明显看好）" in tp and "清掉重仓股" in tp and "2026 年第 2 季度 持仓变化" in tp, "13F 季度动作带推测")
        check("投资一只私募信贷/基金（当大股东）" in tp and "把握：中" in tp, "13D 动作带推测和把握（BDC 认成私募信贷基金）")
        check(all("沙特" not in t and "卡塔尔" not in t for t in pg.locator("#page .ti .meta").all_inner_texts()), "基金页不重复写基金名")
        months = pg.locator("#page .month").all_inner_texts()
        check(months == sorted(months, reverse=True) and len(months) >= 2, f"按时间排、按月分组（最新在前）：{months}")
        pg.click('#page button[data-tl="order"] >> text=最早在前')
        m2 = pg.locator("#page .month").all_inner_texts()
        check(m2 == list(reversed(months)), "可以改成最早在前")
        pg.click('#page button[data-tl="dir"] >> text=卖出方向')
        td = pg.inner_text("#page .timeline")
        check("私募信贷" not in td and "清掉重仓股" in td and "重仓新买" not in td, "卖出方向：只留卖出的动作")
        pg.click('#page button[data-tl="dir"] >> text=全部')
        pg.click('#page button[data-tl="order"] >> text=最新在前')
        pg.click("#page details.mv >> nth=0")
        check("一上来就占组合" in pg.inner_text("#page details.mv >> nth=0"), "点开看为什么这么推测")
        # 翻页：按钮、方向键、浏览器返回
        pg.click("#page .pager >> nth=0 >> button >> nth=1")
        pg.wait_for_selector('#page:not([data-page="PIF"])')
        nxt = pg.evaluate("location.hash")
        check(nxt.startswith("#/"), f"下一页按钮（{nxt}）")
        pg.keyboard.press("ArrowLeft")
        pg.wait_for_selector('#page[data-page="PIF"]')
        check(True, "左方向键回到上一家")
        pg.go_back()
        pg.wait_for_selector(f'#page[data-page="{nxt[2:]}"]')
        check(True, "浏览器“返回”也能用")
        pg.goto(url + "#/HKMA")
        pg.wait_for_selector("#page h2")
        check("这一页没有数据" in pg.inner_text("#page"), "不追的基金也有一页，说明为什么没数据")
        pg.goto(url + "#/QIA")
        pg.wait_for_selector("#page .story")
        tq_ = pg.inner_text("#page")
        check("不交 13F" in tq_ and "自己掏钱买入（看好）" in tq_ and "把握：强" in tq_, "没有 13F 的基金：画像 + Form 4 推测")
        # 详细数据（原来的三个页签）跟着当前这一页的基金走
        pg.goto(url + "#/")
        pg.wait_for_selector(".ocard")
        pg.click("#deep > summary")
        check("这段时间没有" in pg.inner_text("#view"), "详细数据：默认近 90 天，没有时给出提示")
        pg.click('#daysSeg button[data-days="0"]')
        txt = pg.inner_text("#view")
        check("增持" in txt and "新进（首次超过5%）" in txt, "大股东公告页显示方向")
        check("+2.50 个百分点" in txt and "约 +$7,500万" in txt, "显示比例变化和估算金额")
        check("Investment purposes" not in txt, "13D 目的默认折叠")
        pg.click("text=详情和原文 >> nth=0")
        pg.click('#dirSeg button[data-dir="down"]')
        check(pg.locator("#view .card").count() == 0, "卖出方向筛选（样本里没有卖出）")
        pg.click('#dirSeg button[data-dir="all"]')
        pg.fill("#q", "robotics")
        check(pg.locator("#view .card").count() == 2, "搜索公司名")
        pg.fill("#q", "exbd")
        check(pg.locator("#view .card").count() == 1, "搜索股票代码")
        pg.fill("#q", "")
        pg.click("#pages .chip >> text=卡塔尔")
        pg.wait_for_selector('#page[data-page="QIA"]')
        check(pg.locator("#deep").evaluate("d => d.open"), "换页后详细数据保持展开")
        check(all("卡塔尔投资局" in t for t in pg.locator("#view .card .meta").all_inner_texts()), "详细数据按当前基金筛选")
        pg.click("#pages .chip >> text=总览")
        pg.click('#tabs button[data-tab="ins"]')
        t4 = pg.inner_text("#view")
        check("净买入" in t4 and "$2,550万" in t4 and "市场买入（P）" in t4, "Form 4 页")
        pg.click('#tabs button[data-tab="q"]')
        tq = pg.inner_text("#view")
        check("沙特公共投资基金" in tq and "新建仓 1" in tq.replace("\n", " "), "13F 汇总卡片")
        check("卡塔尔投资局" in tq and "不交 13F" in tq, "不交 13F 的基金有说明")
        pg.click("#view >> text=看全部变化和持仓")
        pg.wait_for_selector("#view table")
        check(pg.evaluate("location.hash") == "#/PIF", "13F 卡片的按钮跳到这家基金的页")
        check(pg.locator("#view tbody tr").count() == 5, "13F 明细按需加载（4 只股票 + 1 个期权）")
        tt = pg.inner_text("#view table")
        check("看涨期权" in tt and "重仓新买（明显看好）" in tt, "期权行标出来，明细表有推测一栏")
        pg.click("#page >> text=这些推测是怎么算的？")
        check(pg.locator("#howto").evaluate("d => d.open") and "跟着整体一起变" in pg.inner_text("#howto"), "推测规则的大白话说明")
        # 没有令牌时点按钮
        pg.click("#runBtn")
        check(pg.locator("#settings[open]").count() == 1 and "Token" in pg.inner_text("#status"), "没令牌时提示设置")

        # 手机宽度
        m = b.new_page(viewport={"width": 375, "height": 800}, is_mobile=True, has_touch=True)
        m.on("pageerror", lambda e: errors.append(str(e)))
        for code in ("", "PIF", "QIA", "HKMA"):
            where = "#/" + code
            m.goto(url + where)
            m.wait_for_selector(f'#page[data-page="{code}"] h2')
            sw = m.evaluate("document.documentElement.scrollWidth")
            check(sw <= 376, f"手机宽度不横向溢出（{where}：{sw}px）")
        m.goto(url + "#/PIF")
        m.wait_for_selector("#page .story")
        m.screenshot(path=str(ROOT / "tests" / "screenshot-mobile.png"), full_page=False)
        m.screenshot(path=str(ROOT / "tests" / "screenshot-mobile-full.png"), full_page=True)
        swipe = """([dx]) => { const t = document.querySelector('#page .story');
            const mk = (x) => new Touch({ identifier: 1, target: t, clientX: x, clientY: 300 });
            t.dispatchEvent(new TouchEvent('touchstart', { touches: [mk(300)], changedTouches: [mk(300)], bubbles: true }));
            t.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [mk(300 + dx)], bubbles: true })); }"""
        m.evaluate(swipe, [-160])
        m.wait_for_selector('#page:not([data-page="PIF"])')
        after = m.evaluate("location.hash")
        m.wait_for_selector("#page .story, #page .empty")
        m.evaluate(swipe.replace("#page .story", "#page"), [160])
        m.wait_for_selector('#page[data-page="PIF"]')
        check(True, f"手机左右滑动翻页（PIF → {after} → PIF）")
        m.click("#deep > summary")
        for tab in ("own", "ins", "q"):
            m.click(f'#tabs button[data-tab="{tab}"]')
            sw = m.evaluate("document.documentElement.scrollWidth")
            check(sw <= 376, f"手机宽度不横向溢出（详细数据 {tab}：{sw}px）")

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
        g.wait_for_selector("#pages .chip >> nth=11")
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
