#!/usr/bin/env bash
# 一键：采集已结算市场小时级价格 → 回测 → 生成 HTML 报告
set -e
cd "$(dirname "$0")"
PY=".venv/bin/python"
if [ ! -x "$PY" ]; then PY="python3"; fi

echo "[1/3] 采集已结算市场价格历史（已采过的 token 自动跳过，可断点续采）..."
$PY collect_settled_prices.py "$@"

echo "[2/3] 运行回测..."
$PY backtest.py

echo "[3/3] 生成 HTML 报告..."
$PY build_backtest_report.py
