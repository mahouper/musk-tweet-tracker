#!/usr/bin/env python3
"""把采集到的历史数据分析成 dashboard 需要的结构化 JSON。

输出: data/dashboard_data.json
纯本地计算，不访问网络。
"""
import json
import csv
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"


def parse_dt(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def main():
    posts = json.load(open(DATA / "xtracker_posts.json"))
    profile = json.load(open(DATA / "xtracker_profile.json"))
    resolutions = list(csv.DictReader(open(DATA / "polymarket_resolutions.csv")))
    markets = list(csv.DictReader(open(DATA / "polymarket_markets.csv")))
    events = json.load(open(DATA / "polymarket_events.json"))
    snapshots = list(csv.DictReader(open(DATA / "local_snapshots.csv")))
    price_lines = [json.loads(l) for l in open(DATA / "price_history.jsonl") if l.strip()]

    # 预解析推文时间
    post_times = []
    for p in posts:
        dt = parse_dt(p.get("createdAt"))
        if dt:
            post_times.append(dt)
    post_times.sort()

    # ── 1. 总览 ─────────────────────────────────────────────────
    api_total = profile.get("_count", {}).get("posts", 0) if isinstance(profile, dict) else 0
    overview = {
        "posts": len(posts),
        "api_total": api_total,
        "coverage": round(len(posts) / api_total * 100, 1) if api_total else 0,
        "first_post": post_times[0].isoformat() if post_times else None,
        "last_post": post_times[-1].isoformat() if post_times else None,
        "events": len(events),
        "closed_events": sum(1 for e in events if e.get("closed")),
        "open_events": sum(1 for e in events if not e.get("closed")),
        "markets": len(markets),
        "resolutions": len(resolutions),
        "snapshots": len(snapshots),
        "price_series": len(price_lines),
    }

    # ── 2. 推文按月分布 ─────────────────────────────────────────
    by_month = Counter()
    by_day = Counter()
    for dt in post_times:
        by_month[dt.strftime("%Y-%m")] += 1
        by_day[dt.date().isoformat()] += 1
    monthly = [{"month": k, "count": by_month[k]} for k in sorted(by_month)]

    # 完整日历日序列（补 0），取最近 90 天
    daily = []
    if post_times:
        start_day = post_times[0].date()
        end_day = post_times[-1].date()
        from datetime import timedelta
        d = start_day
        while d <= end_day:
            daily.append({"date": d.isoformat(), "count": by_day.get(d.isoformat(), 0)})
            d += timedelta(days=1)

    # ── 3. 从 question 解析真实计数窗口 ──────────────────────────
    # Polymarket 的 startDate 是市场创建时间, 不能用; 真实窗口从 question 的
    # "from Mon D to Mon D, YYYY" 提取跨度 N, 再用可靠的 endDate 反推起点。
    import re
    import bisect
    MONTHS = {m: i for i, m in enumerate(
        ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"], 1)}
    MONTHS.update({"Sept": 9, "Sep": 9})

    def window_days_from_question(q):
        m = re.search(
            r"from\s+([A-Za-z]+)\s+(\d{1,2})\s+(?:to|-)\s+([A-Za-z]+)\s+(\d{1,2})(?:,?\s*(\d{4}))?",
            q, re.I)
        if not m:
            return None
        mo1 = MONTHS.get(m.group(1).capitalize())
        mo2 = MONTHS.get(m.group(3).capitalize())
        if not mo1 or not mo2:
            return None
        y = int(m.group(5)) if m.group(5) else 2026
        # 月份回绕视为跨年 (December -> January)
        y2 = y + 1 if mo2 < mo1 else y
        try:
            from datetime import date as _date
            d1 = _date(y, mo1, int(m.group(2)))
            d2 = _date(y2, mo2, int(m.group(4)))
        except ValueError:
            return None
        delta = (d2 - d1).days
        return delta if 0 < delta < 40 else None

    def count_between(s, e):
        if not s or not e:
            return None
        lo = bisect.bisect_left(post_times, s)
        hi = bisect.bisect_right(post_times, e)
        return hi - lo

    # ── 4. 结算验证：实际推文数 vs 胜出区间 ──────────────────────
    comparisons = []
    for r in resolutions:
        try:
            low, high = int(r["winning_low"]), int(r["winning_high"])
        except (ValueError, KeyError):
            continue
        end = parse_dt(r.get("end_date"))
        ndays = window_days_from_question(r.get("question", ""))
        if not end or not ndays:
            continue
        from datetime import timedelta
        start = end - timedelta(days=ndays)
        count = count_between(start, end)
        comparisons.append({
            "title": r.get("event_title", ""),
            "slug": r.get("slug", ""),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": ndays,
            "count": count,
            "low": low,
            "high": high,
            "in_range": (low <= count <= high) if count is not None else None,
            "offset": (count - (low + high) / 2) if count is not None else None,
            "volume": float(r.get("volume_num") or 0),
        })
    comparisons.sort(key=lambda x: x["end"] or "")

    hits = sum(1 for c in comparisons if c["in_range"])
    hit_rate = round(hits / len(comparisons) * 100, 1) if comparisons else 0

    # 按窗口天数分组的命中率
    by_days = defaultdict(lambda: {"total": 0, "hits": 0})
    for c in comparisons:
        key = c["days"]
        if key is None:
            continue
        by_days[key]["total"] += 1
        if c["in_range"]:
            by_days[key]["hits"] += 1
    days_stats = [
        {"days": k, "total": v["total"], "hits": v["hits"],
         "rate": round(v["hits"] / v["total"] * 100, 1)}
        for k, v in sorted(by_days.items())
    ]

    # ── 5. 价格历史概况 ─────────────────────────────────────────
    price_summary = []
    for line in price_lines:
        h = line.get("history", [])
        if isinstance(h, str):
            try:
                h = json.loads(h)
            except Exception:
                h = []
        prices = [pt.get("price") for pt in h if isinstance(pt, dict) and pt.get("price") is not None]
        price_summary.append({
            "question": line.get("question", ""),
            "event_slug": line.get("event_slug", ""),
            "volume": line.get("volume", 0),
            "points": len(h),
            "first_price": prices[0] if prices else None,
            "last_price": prices[-1] if prices else None,
            "bucket_seconds": line.get("bucket_seconds"),
        })

    # ── 6. 活跃市场 ─────────────────────────────────────────────
    active = []
    for e in events:
        if e.get("closed"):
            continue
        title = e.get("title", "")
        # 用 XTracker tracking 的真实窗口（若有），否则从 question 解析
        sm = re.search(
            r"([A-Za-z]+)\s+(\d{1,2})\s*-\s*([A-Za-z]+)\s+(\d{1,2}),?\s*(\d{4})", title)
        start = end = None
        if sm:
            mo1, mo2 = MONTHS.get(sm.group(1).capitalize()), MONTHS.get(sm.group(3).capitalize())
            if mo1 and mo2:
                y = int(sm.group(5))
                y2 = y + 1 if mo2 < mo1 else y
                from datetime import date as _date, time as _time, timedelta as _td
                try:
                    d1 = _date(y, mo1, int(sm.group(2)))
                    d2 = _date(y2, mo2, int(sm.group(4)))
                    start = datetime.combine(d1, _time(17, 0), tzinfo=timezone.utc)
                    end = start + _td(days=(d2 - d1).days) - _td(seconds=1)
                except ValueError:
                    pass
        count = count_between(start, end) if start and end else None
        active.append({
            "title": title,
            "slug": e.get("slug", ""),
            "id": e.get("id"),
            "markets": len(e.get("markets", []) or []),
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None,
            "count": count,
        })
    active.sort(key=lambda x: x["end"] or "")

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overview": overview,
        "monthly": monthly,
        "daily": daily,
        "comparisons": comparisons,
        "hit_rate": hit_rate,
        "days_stats": days_stats,
        "price_summary": price_summary,
        "active": active,
    }

    out = DATA / "dashboard_data.json"
    json.dump(result, open(out, "w"), ensure_ascii=False)
    print(f"已生成 {out}")
    print(f"  推文 {overview['posts']} / {overview['api_total']} ({overview['coverage']}%)")
    print(f"  结算对比 {len(comparisons)} 个, 命中率 {hit_rate}%")
    print(f"  活跃市场 {len(active)} 个, 价格序列 {len(price_summary)} 条")
    print(f"  日序列 {len(daily)} 天")


if __name__ == "__main__":
    main()
