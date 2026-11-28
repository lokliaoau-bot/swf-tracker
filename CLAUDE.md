# 主权基金雷达 — 给 AI 的工作笔记

**开工先读这一份，不用从头读代码。** 每做完一步就更新最下面的“当前进度”，并提交推送。
完整背景和设计理由见 `HANDOVER.md`。

## 这是什么

点网页按钮 → GitHub Actions 跑 `scraper/run.py` → 从 SEC EDGAR 抓 9 家主权基金的 13D/13G、Form 4、13F →
结果写进 `data/` 并提交回仓库 → 网页 `index.html`（GitHub Pages）读 `data/view.json`。
用户 Lok 不写代码，用中文大白话沟通。和他的另一个应用“大股东公告雷达”（`lokliaoau-bot/asx-substantial-tracker`）同一套做法。

## 干活的规矩（用户明确要求过）

1. **只在用户点按钮时抓取，不要加定时任务。**
2. 改动先在 `dev-*` 分支做，**测试 + 审查三轮（正确性 / 异常和边界 / GitHub 真实环境）通过后**才 fast-forward 合并到 `main`。
3. 宁缺毋错：读不准的数字留空；只按 CIK 认基金，不按名字。
4. 用户在聊天里发过 GitHub 令牌的话：不要用、不要写进任何文件。网页里的令牌由用户自己填，只存在他的浏览器里。
5. SEC 要求的联系方式在仓库 Secret `SEC_USER_AGENT`（“名字 邮箱”），不要写进代码（仓库是公开的）。

## 代码地图

| 文件 | 内容 |
| --- | --- |
| `scraper/run.py` | 主程序：`sanitize`（读进来先洗）→ 每个 CIK 拉 submissions（`list_filings`，第一次见到的 CIK 用 `verify_cik` 核对登记名）→ 新申报排队（13D/G → Form 4 → 13F，同类先新后旧）→ `fetch_13` / `fetch_4` / `fetch_13f` → `check_owner`（正文里的申报人 CIK 核对）→ `finish` 存盘 + `build.build_all` |
| `scraper/build.py` | 每次从全部存储重新算：`ownership_rows`（13D/G 和上一份比，`classify`，拆股识别）、`insider_rows`（Form 4）、`effective` / `diff`（13F 两期对比，拆股先调整）/ `quarter_history`（每两期相邻的对比 + 推测，时间线用）/ `quarter_views`（最新一期明细）、`price_index` / `ref_price`（估算用的参考价） |
| `scraper/insight.py` | **推测“它在做什么”**：`guess_13` / `guess_f4` / `guess_13f`（每一笔的推测 k/zh/why/conf/tone）、`deal_hits`（13D 第 4 项里的收购/派董事/认购说法，跳过否定句）、`quarter_context`（整体股数变化中位数，分辨“跟整体走”和“专门加码”）、`split_factor`（拆股）、`fund_story`（每家基金的画像）。规则的大白话版在 `index.html` 的“这些推测是怎么算的”，两边一起改 |
| `scraper/sec.py` | SEC 客户端：UA 必填、每秒 8 次、429/5xx 退避、403 抛 `SecBlocked` 整轮停、非 JSON 抛 `SecBadResponse`（当临时故障）；`Budget`（单次 20 分钟 / 6000 次请求） |
| `scraper/schedule13.py` `form13f.py` `form4.py` `xmlutil.py` | 解析器。13D 和 13G 的 XML 标签名不一样，对照表在 `schedule13.py` 文件头 |
| `scraper/store.py` | JSON 读写：读不出另存 `*.bad.json`；不写 NaN；先写临时文件再改名 |
| `scraper/funds.json` | 名单（改名单只改这里） |
| `index.html` | 单文件网页，原生 JS。**每家基金一页**（网址 `#/PIF`；顶上切换条、‹ › 按钮、方向键、手机左右滑动）：画像 + 按月分组的时间线（13D/G、Form 4、每季 13F 都带推测）；原来的三个页签收在“详细数据”里，跟着当前页的基金筛选。全部用 `textContent`；`safeUrl` 只放行 sec.gov |
| `tests/test_run.py` | 全流程（假 SEC：`tests/conftest.py` 的 `FakeSEC`） |
| `tests/test_robust.py` | 坏数据、SEC 维护页、随机损坏 150 次 |
| `tests/test_insight.py` | 推测规则、拆股、跟整体走 vs 专门加码、收购迹象、画像 |
| `tests/frontend_check.py` | Playwright 网页检查（`/usr/local/bin/python3 tests/frontend_check.py`） |

## 数据文件（`data/`）

| 文件 | 内容 |
| --- | --- |
| `filings.json` | 每份申报的处理状态（accession → status parsed/failed、tries、v=PARSER_VERSION、err、basis）。**去重靠它** |
| `events.json` | 13D/G 和 Form 4 的解析结果（原始，不含环比） |
| `13f/{基金}.json` | 每份 13F 的持仓行 `[cusip, 名称, 类别, PUT/CALL, SH/PRN, 股数, 市值美元]` |
| `state.json` | 已核对的 CIK（`verified`）、已补过的分页（`pages_done`）、`last_success_at` |
| `tickers.json` | 发行人 CIK → 股票代码（SEC 官方表） |
| `view.json` | 网页用（schema 2）：基金汇总（含 `story` 画像、`quarters` 每季 13F 对比和值得注意的动作）、13D/G 事件（带环比、估算、`guess` 推测）、Form 4（带 `guess`）、最后一次运行的提醒 |
| `q/{基金}.json` | 网页点开某家基金 13F 时才读：两期全部变化 + 最新持仓 |

版本号：改了解析规则加 `PARSER_VERSION`（已解析的全部重读）；只改 `build.py` 不用加（每次运行都重算）。

## 本地怎么跑

```bash
pip install -r requirements-dev.txt
python -m pytest -q                         # 全部离线
python -m pyflakes scraper tests
/usr/local/bin/python3 tests/frontend_check.py   # 需要 playwright + chromium
```
用户的 Windows 电脑（`D:\CLAUDE CODE\swf-tracker`）：已有 `.venv`（含 pytest、pyflakes、playwright + chromium），
命令前加 `PYTHONUTF8=1`（否则测试读中文文件会按 GBK 解码报错），例如 `PYTHONUTF8=1 .venv/Scripts/python -m pytest -q`。
gh 在 `C:\Users\Administrator\AppData\Local\Programs\gh\bin\gh.exe`（不在 PATH），已登录 lokliaoau-bot。
本仓库的 git 身份用 GitHub 的 noreply 邮箱（公开仓库，不暴露真实邮箱）。
沙箱一般连不上 SEC。看真实数据：在测试分支上触发 `scrape.yml`（`workflow_dispatch`，`{"ref":"dev-xxx"}`），数据会提交回那个分支，再拉下来看。

## 当前进度（每次更新这里）

**用户说“继续”时：读这一节，从“进行中”的第一项接着干，不用重读代码。**

### 进行中：第一版上线（2026-11-27）
- [x] 代码、离线测试（第一轮正确性、第二轮异常和边界）。这些是在 claude.ai 的聊天环境里做的，以 `swf-tracker.bundle` 交给 Claude Code
- [x] 推到 GitHub（2026-11-27）：仓库原来不存在，按用户要求由 Claude Code 用 gh 建成**公开**仓库，先推 main 再推 dev-r1
- [x] Secret `SEC_USER_AGENT` 已存（2026-11-27）。隐私插件不让 AI 发出含邮箱的命令；做法是用户 `setx SEC_UA "..."`，
      AI 从环境变量读出来 `gh secret set`，再删掉 `SEC_UA`。终端面板里的 gh 读不到登录（Bash 工具里的 gh 可以）
- [x] Workflow permissions：仓库默认 read，但 `scrape.yml` 声明了 `contents: write`，实测够用，数据能推回来
- [x] 新功能（用户 2026-11-27 要求）：每家基金一页、页数切换要简单、按时间列出加减仓、推测它在做什么（看好/调仓/为了收购）。
      `insight.py` + `build.quarter_history` + 网页改版；离线测试 43 个、网页检查 47 项通过。顺手修了 13F 和 13D/G 把拆股当成大笔买入的问题
- [x] 第三轮第一次真实运行（2026-11-27，run 45985028405）：新读 312 份、失败 0、389 次请求、177 秒；9 个 CIK 都核对通过
- [x] 真实数据里发现并修好的问题（都有测试，见 `tests/test_insight.py` 最后一节）：
      1. **挪威 13F 第 1、3 季度整张表申请保密**（`isConfidentialOmitted=true`，表里只有一行 `000000000` 占位，约一年后用 NEW HOLDINGS 补公布）
         → 原来当成“全部卖光、净卖出 $8,882 亿”。现在 `period_info` / `effective` 跳过空表的一期，时间线放一条“保密”说明，季度对比隔半年并注明。
         `PARSER_VERSION` 升到 2：13F 记下 `conf`（保密）和 `entries`（封面持仓数）
      2. 阿布扎比、卡塔尔大量 13D/A + Form 4 “买入”其实是向私募信贷基金 / BDC 按承诺缴款（名字有 BDC/Credit/Lending，或份额带小数）→ `FUNDCALL`
      3. 换代码 / 换股票类别（埃克森美孚改组、Lucid 合股、Alphabet A/C 股）→ `apply_swaps` 按 `name_key` 合并，标 `SWAP`
      4. 新上市或外国公司改在美国挂牌（SpaceX、阿斯利康、道达尔）第一次出现在 13F → `IPO`，不算进净买入（`NOT_TRADES`）
      5. 拆股在股价大涨大跌时认不出（Booking 1 拆 25、KLA）→ 第二轮审查已重写成 `build.detect_splits`（见下面第二轮）
      6. 13D 原文：“May 2” 被当成 may；“no board seats … non-voting observer” 被当成派董事；合并完成（过去式）另标“合并已完成”
      7. 指数型基金整只卖光大公司（挪威卖光卡特彼勒，道德排除）→ 提示查新闻；ETF 单独标；期权不列进“值得注意的动作”
- [x] 第二次真实运行（run 45987468830，PARSER_VERSION=2 全部重读）：312 份、失败 0、53 秒。核对结果（用内置浏览器看 sec.gov 原文；
      不要用脚本抓 SEC——要联系方式，邮箱不能由 AI 发出）：
      13D/G 抽查 10 份（PIF-EA、QIA-GBTG、GIC-Medline、ADIA-Jersey Mike's、CIC-Teck、KIA-Bloom、QIA-West Bay、淡马锡-Zegna、
      GIC-StandardAero、NBIM-Zoom）股数/比例/事件日全对；13F：NBIM、PIF、KIC 每份行数 = 封面持仓数，NBIM 2026Q2 合计 $1,003,234,964,718、
      淡马锡 2025Q4 合计 $31,574,813,200 与封面一致（淡马锡行数少几行是同一 CUSIP 多行合并）；挪威 3 个保密季度都识别出来。
      Form 4 抽查 GIC-Medline 5 笔全对；发现“交易后持股”在多个持股主体时只取了最后一行 → `chain_after`，连不成一条链就不给
- [x] 用户 2026-11-27 同意合并：`main` fast-forward 到 `dev-r1`（三轮审查通过）
- [x] Pages 已开（2026-11-27，用户要求由 Claude Code 用 gh 开，main / root）：https://lokliaoau-bot.github.io/swf-tracker/
- [ ] 用户在网页“GitHub 设置”里填自己的 Fine-grained token（只勾本仓库，Actions 读写、Contents 只读）后才能点按钮抓取；
      按钮默认抓 `main`。之后的改动照旧开新的 `dev-*` 分支，审查后再合并

### 进行中：第二轮自我审查（2026-11-29，分支 `dev-r2`，重点：抓取和分析的准确性）
用户要求“自我 review，重点提高抓取数据和分析的准确性”。都有测试（`tests/test_insight.py` 的 `test_review2_*` 和拆股那几个）。
- [x] **拆股识别重写**（`build.detect_splits` / `pair_splits`）：原来单看一家基金的股数和价格，2026 年大涨大跌时误认了几十次
      （刚好卖掉一半的 Vail、RingCentral、家得宝，买成两倍的 3M，软件股大跌时加仓一半的 Workday 等都被当成拆股、真买卖被藏起来），
      还把 KLA 认成 1 拆 8。现在所有基金一起看：价格一步跳 ≥1.6 倍、各家股数都几乎正好跳同样的常见倍数才算；拆股要股价 ≥$30、
      合股要 ≤$10；3 股变 2 股要 ≥2 家作证。真实数据认出 8 次：Netflix 1拆10、ServiceNow 1拆5、Brookfield 3股变2股、Booking 1拆25、
      Carvana 1拆5、KLA 1拆10、CrowdStrike 1拆4、Amphenol 1拆2——除 Brookfield 外都上网查过公司公告。
      Texas Pacific Land（1拆3，但只有 KIC 一家、股数正好×2）标“倍数看不准”、不估金额。
- [x] “跟着整体一起变”的范围最多 ±8 个百分点（原来 2.5×MAD，KIC 有一季算出 ±50，减持一半也被说成跟整体走）
- [x] 再平衡判断用拆股调整后的价格（原来拆股+顺便买卖的行会说成“股价跌了 75%”）
- [x] 私募信贷/BDC：份额带小数只在持股 ≥20% 时才算（挪威对 Rogers Corp 被误认）；Form 4 只认名字或大股东公告里已认出的；
      画像的“偏买入/偏卖出”不再把缴款算成买入（阿布扎比从“偏买入 8 次”改成“偏卖出 1 买 2 卖”）
- [x] 13D/G 按申报先后比较（不是事件日；科威特有份 2026 年的申报事件日写 2022 年）；时间线日期用事件日，差 150 天以上用申报日
- [x] 同一公司不同 CUSIP（不同类别股票）不互相比；缺 CUSIP 的用同公司别的申报补上 → 估算金额多了十几条
- [x] 估算参考价：离事件日最多 100 天（原来 200 天），中间隔着拆股不估
- [x] 13D 联合申报：先在本基金自己的 CIK 里挑那一行；Form 4/A 只留最新的，不和原件重复算（目前数据里还没有 4/A）
- [x] dev-r2 真实运行（2026-11-29，run 46195006138）：成功，结果和本地重算一致；11 页网页无报错、手机不溢出；测试 54 个、网页检查 47 项通过
- [ ] **等用户决定**：`main` fast-forward 到 `dev-r2`（用户这次说做完关机，还没问到）


**第三轮最可能出问题的地方**（离线测不到的）：真实 13G/13D XML 里没见过的写法；13F 持仓表文件名；旧式文本 13G 的正则；
Form 4 的 `primaryDocument` 路径；申报头信息（`-index-headers.html`）的格式；NBIM 13F 很大（约 2,000 行）是否超时。
