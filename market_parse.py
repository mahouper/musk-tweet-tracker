#!/usr/bin/env python3
"""市场问题文本解析工具（纯本地，无网络）。

Polymarket 的 Elon tweet 市场 question 有两类信息：
  1. 计数区间："65-89 tweets" / "<40 tweets" / "140+ tweets"
  2. 计数窗口："from December 19 to December 21, 2026"
     （注意：API 的 startDate 是市场创建时间，不是计数起点，不能用）

窗口长度 N 由 question 的起止日期算出；真实起点 = 可靠的 end_date 往前推 N 天。
"""
import re
from datetime import datetime, date, timezone, timedelta

MONTHS = {
    m: i for i, m in enumerate(
        ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"], 1)
}
MONTHS.update({"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
               "Jul": 7, "Aug": 8, "Sep": 9, "Sept": 9, "Oct": 10,
               "Nov": 11, "Dec": 12})


def parse_dt(value):
    """把 ISO 字符串转成 UTC aware datetime；失败返回 None。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def parse_range_from_question(question):
    """解析计数区间 → (low, high)；high=9999 表示上不封顶。失败返回 None。"""
    if not question:
        return None
    q = question.lower()
    q = q.replace("–", "-").replace("—", "-")

    m = re.search(r"(\d+)\s*-\s*(\d+)", q)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return (lo, hi) if lo <= hi else (hi, lo)

    m = re.search(r"(\d+)\s*\+", q)
    if m:
        return int(m.group(1)), 9999

    m = re.search(r"<\s*(\d+)", q)
    if m:
        return 0, int(m.group(1)) - 1

    m = re.search(r"fewer\s+than\s+(\d+)", q)
    if m:
        return 0, int(m.group(1)) - 1

    m = re.search(r"(?:less|under|below)\s+than\s+(\d+)", q)
    if m:
        return 0, int(m.group(1)) - 1

    m = re.search(r">\s*(\d+)", q)
    if m:
        return int(m.group(1)) + 1, 9999

    m = re.search(r"at\s+least\s+(\d+)", q)
    if m:
        return int(m.group(1)), 9999

    m = re.search(r"more\s+than\s+(\d+)", q)
    if m:
        return int(m.group(1)) + 1, 9999

    m = re.search(r"at\s+most\s+(\d+)", q)
    if m:
        return 0, int(m.group(1))

    return None


def window_days_from_question(question):
    """从 'from Mon D to Mon D, YYYY' 解析窗口天数 N。失败返回 None。"""
    if not question:
        return None
    m = re.search(
        r"from\s+([A-Za-z]+)\s+(\d{1,2})(?:,\s*(\d{4}))?\s+(?:to|-|until)\s+"
        r"([A-Za-z]+)\s+(\d{1,2})(?:,?\s*(\d{4}))?",
        question, re.I)
    if not m:
        return None
    mo1 = MONTHS.get(m.group(1).capitalize())
    mo2 = MONTHS.get(m.group(4).capitalize())
    if not mo1 or not mo2:
        return None
    y = int(m.group(6)) if m.group(6) else (int(m.group(3)) if m.group(3) else 2026)
    y2 = y + 1 if mo2 < mo1 else y
    try:
        d1 = date(y, mo1, int(m.group(2)))
        d2 = date(y2, mo2, int(m.group(5)))
    except ValueError:
        return None
    delta = (d2 - d1).days
    return delta if 0 < delta <= 40 else None


def window_bounds(question, end_date):
    """由 question 的窗口天数 + 市场 end_date 反推真实计数窗口。

    返回 (start_dt, end_dt, days)；无法解析返回 None。
    约定窗口为 [start, end]（含端点），start = end - N 天。
    """
    end_dt = parse_dt(end_date) if not isinstance(end_date, datetime) else end_date
    days = window_days_from_question(question)
    if end_dt is None or not days:
        return None
    start_dt = end_dt - timedelta(days=days)
    return start_dt, end_dt, days


if __name__ == "__main__":
    tests = [
        ("Will Elon Musk post 65-89 tweets from December 19 to December 21, 2026?", "2026-12-21T17:00:00Z"),
        ("Will Elon Musk post <40 tweets from December 21 to December 23, 2026?", "2026-12-23T17:00:00Z"),
        ("Will Elon Musk post 140+ tweets from December 21 to December 23, 2026?", "2026-12-23T17:00:00Z"),
        ("Will Elon Musk post 320-339 tweets from November 24 to December 1, 2026?", "2026-12-01T17:00:00Z"),
        ("Will Elon Musk post 35-49 tweets from December 26, 2025 to January 2, 2026?", "2026-01-02T17:00:00Z"),
    ]
    for q, end in tests:
        print(parse_range_from_question(q), window_bounds(q, end))
