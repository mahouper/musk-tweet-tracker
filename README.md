# Musk Tweet Tracker — Polymarket Automation

Automated toolkit for trading Elon Musk tweet count markets on [Polymarket](https://polymarket.com).

Fetches live data from [xtracker.io](https://www.xtracker.io) (official resolution source) and Polymarket API, analyzes tweet patterns, forecasts totals, and builds optimal position structures.

## How It Works

Polymarket hosts prediction markets on how many times Musk will tweet over a given period (2-day and 7-day windows). The market is split into ranges (e.g. "201-225 tweets"). You build a structure of positions across ranges — if the actual count lands within your coverage, you profit.

This toolkit automates the analysis:

1. **Data collection** — scrapes xtracker.io for current post counter and pace
2. **Wave detection** — identifies if Musk is in a high-activity wave, calm phase, or normal mode
3. **Forecasting** — blends current pace with historical averages to project total tweets
4. **Position building** — finds optimal YES structures under budget, NO bets outside forecast, and corridor NO plays
5. **Trade logging** — CSV journal with performance analytics

## Project Structure

```
config.py                  — Configuration and constants
polymarket_client.py       — Polymarket API client (Gamma + CLOB)
tweet_tracker.py           — XTracker API client (xtracker.polymarket.com) + local history
analyzer.py                — Statistical analysis: rolling avg, wave detection, forecast
position_builder.py        — Position structure optimizer
trade_logger.py            — CSV trade journal with analytics
main.py                    — CLI dashboard tying everything together

# 历史数据采集与策略回测
market_parse.py            — 市场 question 解析（区间 / 计数窗口）
collect_history.py         — 全量推文 + 市场 + 结算数据采集
collect_price_history.py   — 活跃市场热门区间价格历史
collect_settled_prices.py  — 已结算市场各区间的小时级价格历史（回测用）
backtest.py                — walk-forward 计数模型 vs 市场价回测
build_backtest_report.py   — 回测报告 HTML（data/backtest.html）
build_dashboard_data.py / build_report.py — 历史数据看板（data/dashboard.html）
run_backtest.sh            — 一键：采价格 → 回测 → 报告
```

## 策略回测（Backtest）

```bash
./run_backtest.sh          # 先采已结算市场小时级价格，再回测 + 生成 data/backtest.html
# 或分步：
.venv/bin/python collect_settled_prices.py --dry-run   # 看要采哪些 token
.venv/bin/python collect_settled_prices.py             # 断点续采，约 1476 个 token
.venv/bin/python backtest.py
.venv/bin/python build_backtest_report.py
```

回测评估三件事：A 概率校准（Brier/LogLoss 模型 vs 市场，按剩余时间/价格分层）；
B 快照交易（T-96h…T-1h 各时点按模型与市场偏差买 YES/NO 持有到结算，含阈值/成本敏感性）；
C 末段已锁定收割（计数已超区间上限但 YES 仍有报价时买 NO）。

## Quick Start

```bash
pip install -r requirements.txt
python main.py
```

### Modes

```bash
python main.py              # Full dashboard
python main.py --monitor    # Continuous monitoring (every 30 min)
python main.py --stats      # Trade performance stats only
```

## Strategy Rules (encoded in config)

- Structure cost under **90 cents** (93c hard max)
- **Limit orders only** — don't hit the market
- Skip **anomaly ranges** (< 5 tweets/week or > 80/day)
- Wait **1-2 days** before entering — watch the pace first
- **Corridor NO** tactic: bet NO on a narrow mid-range — wins if count goes below OR above

## API Reference

| API | Base URL | Auth |
|-----|----------|------|
| Gamma (market discovery) | `https://gamma-api.polymarket.com` | None |
| CLOB (prices, orderbooks) | `https://clob.polymarket.com` | None |
| xtracker (tweet counter) | `https://www.xtracker.io` | None |

## Requirements

- Python 3.8+
- `requests`, `numpy`, `pandas`, `tabulate`
- Optional: `scipy` (for normal distribution range scoring)

## License

MIT
