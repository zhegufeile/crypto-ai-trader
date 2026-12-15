# Crypto AI Trader MVP

一个“模拟盘优先”的虚拟币 AI 辅助交易系统。第一版默认使用 Binance Futures 行情数据，保留 Coinglass 适配入口，先完成候选筛选、结构判断、风控、模拟开仓、记录与 API 查询。

## MVP 范围

- Binance 行情采集：24h ticker、资金费率、OI、多空比、主动买卖比。
- Coinglass 兼容入口：`CoinglassClient` 方法名保留，默认内部走 Binance。
- 候选币筛选：流动性、涨跌幅、BTC 背景、资金费率等硬指标。
- 信号分析：由 `RuleBasedAnalyst` 和策略卡生成方向、置信度、盈亏比和止损止盈，不调用大模型。
- 风控：置信度、盈亏比、最大持仓数、单日亏损、黑名单、流动性、资金费率过热。
- 默认模拟盘：记录模拟交易，分级上移保护价，回撤触发时整仓平仓。项目另有实盘执行路径。
- KOL 导入与统计：原始帖子入库后，可回测并回填策略卡的历史胜率、平均 RR 和样本数。
- FastAPI：健康检查、信号查询、持仓查询、手动扫描。

## 快速开始

仅在全新的模拟环境中执行。已有 `.env` 时不要覆盖或直接启动，先核对进程环境变量、实盘开关、交易凭据和数据库路径。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
if (Test-Path .env) { throw "发现已有 .env，请先检查运行模式并隔离数据库" }
Copy-Item .env.example .env
python scripts/bootstrap_db.py
uvicorn app.main:app --reload
```

手动触发一次扫描：

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/admin/scan
```

导入 KOL 原始帖子并生成策略卡：

```powershell
.\.venv\Scripts\python.exe scripts/import_kol_posts.py alpha posts.json --creator xincctnnq --format md
```

用 Twikit 抓取某个 KOL 的最近推文，并导出为流水线可直接使用的 JSON/CSV：

```powershell
.\.venv\Scripts\python.exe scripts/twikit_fetch_user_tweets.py Arya_web3 --max-tweets 3000
```

首次运行会使用 `--username` / `--password` 或环境变量 `X_USERNAME` / `X_PASSWORD` 登录，并把 cookies 保存到 `data/twikit/cookies.json`，后续会复用。

回测并更新策略卡统计：

```powershell
.\.venv\Scripts\python.exe scripts/backtest_kol_cards.py
```

批量处理多个 KOL 导出文件，并为每个 KOL 生成 Obsidian 笔记：

```powershell
.\.venv\Scripts\python.exe scripts/batch_kol_classify.py data/arya data/btc_alert data/thecryptoskanda data/derrrrrq data/cryptorounder data/lanaaielsa --persist
```

默认会输出 `kol_batch_report.json`，并把每个 KOL 的 Markdown 笔记写入 `obsidian/kol_notes/`。

## V4 威科夫多空模拟

在**独立的模拟目录**中，用 `.env.prod.sim.example` 代替快速开始里的 `.env.example`。模板启用调度，使用单独的 `wyckoff_v4_sim.db`；不要复用旧数据库或交易 API 密钥。模板设置了 `ENV=prod`，查看面板和调用交易 API 前须私下设置 `ADMIN_API_TOKEN`。

- 仅允许两张 V4 卡，要求模拟开启、实盘关闭、强制立即成交关闭。初始 5000 U，单笔名义金额上限 800 U，最多 5 单、同向最多 4 单，波动大时按风控缩小仓位。
- 用前 20 根已收盘的 5 分钟 K 线确定区间，再用后 3 根确认突破。突破收盘量须达到基准均量的 1.2 倍，允许缩量回踩；若后续收盘或现价向区间内回落超过 0.1 ATR，拒绝该次突破。
- 挂单等下一次行情确认，按确认价计算数量，剩余盈亏比不足 2.2 或已到第一目标则取消。分级上移保护价，回撤时按观察价整仓退出。两次连续净亏损后暂停模拟开仓 6 小时，单日亏损限制仍生效。
- 查看 `/account/summary` 的 `strategy_trial.per_strategy`。每张卡独立统计：扣费后盈利的已平仓单 ÷ 全部已平仓单，取消单不参与。每张至少 100 笔，70% / 75% 是观察目标，不是历史表现；达标不会自动切换实盘。
- 腾讯云模板每 120 秒最多评估 60 个候选，不再对已取回的行情先截掉一半。首页和 `/diagnostics/scans` 展示单进程启动后最近 24 小时的自动扫描，重启归零，不影响数据库里的胜率。每轮同一个币再次出现会重新计数。诊断页默认读取最近一次自动扫描快照，手动切换模式仅预览，不发单。

## 重要配置

- `MARKET_DATA_SOURCE=binance`：默认使用 Binance。
- `MARKET_DATA_SOURCE=coinglass`：保留入口，目前返回 not_configured 占位结果。
- `USE_SIMULATION=true`、`LIVE_TRADING_ENABLED=false`：默认使用模拟盘。
- `CONFIDENCE_THRESHOLD=0.70`：低于该置信度不生成可执行信号。
- `MIN_RR=2.0`：低于该盈亏比不通过风控。

## 后续路线

1. 保存行情快照与回测结果，校准盈亏比和胜率。
2. 对比模拟成交与触发价格，检验策略扣除手续费后的表现。
