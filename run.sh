#!/bin/bash
# 一键启动脚本：自动使用项目虚拟环境运行主程序
# 用法：
#   ./run.sh                          完整仪表盘（自动搜索活跃市场）
#   ./run.sh --slug <slug>            只看指定市场，例如：
#     ./run.sh --slug elon-musk-of-tweets-december-1-december-8-2026
#   ./run.sh --rate 34 --count 200    手动指定速率和当前计数（xtracker 失效时）
#   ./run.sh --monitor                持续监控（每30分钟）
#   ./run.sh --stats                  仅查看交易统计
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python main.py "$@"
