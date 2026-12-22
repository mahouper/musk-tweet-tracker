#!/bin/bash
# 一键采集全部历史数据（XTracker 全量推文 + Polymarket 全部市场 + 本地快照）
# 价格历史已拆出为独立脚本：./collect_price_history.py（轻量、可中断、断点续采）
# 用法：
#   ./collect.sh
#   ./collect.sh --start-date 2025-01-01  # 指定最早采集日期
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python collect_history.py "$@"
