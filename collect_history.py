#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Musk Tweet Tracker — 全量历史数据采集器

采集三类数据到 data/ 目录：
  1. XTracker (xtracker.polymarket.com) elonmusk 全量推文 + 全部 tracking 窗口
  2. Polymarket Gamma/CLOB 全部马斯克推文市场（含已结算结果、可选历史价格）
  3. 本地 tweet_history.json 历史快照

由于采集量大，脚本做了：自动探测最早推文日期、7天分块+超量递归拆分、
按 id 去重、断点续采（每 10 块写一次 checkpoint）、请求重试与限速。

用法：
    .venv/bin/python collect_history.py
    .venv/bin/python collect_history.py --start-date 2025-01-01
    # 价格历史已拆成独立脚本（更可控、可断点）：.venv/bin/python collect_price_history.py
    .venv/bin/python collect_history.py --skip-polymarket
"""

import argparse
import csv
import json
import random
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from polymarket_client import _parse_range_from_question

# ── 常量 ────────────────────────────────────────────────────────────
XTRACKER_API = "https://xtracker.polymarket.com/api"
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"
HANDLE = "elonmusk"
PLATFORM = "x"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; musk-tweet-tracker/1.0)"}
ROOT = Path(__file__).parent

# 搜索关键词：通用词 + 逐月词，尽量覆盖 394+ 条历史市场
BASE_QUERIES = [
    "Elon tweets",
    "Elon Musk tweets",
    "Elon Musk # tweets",
    "Elon Musk # of tweets",
    "Elon tweets December",
]
MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
SEARCH_QUERIES = BASE_QUERIES + [
    f"Elon tweets {m} {y}" for y in (2025, 2026) for m in MONTHS
]

# 一次请求安全上限：limit=1000，达到 950 就继续拆窗口（防止被服务端截断）
SAFE_POSTS_PER_REQUEST = 950


# ── 通用 HTTP ───────────────────────────────────────────────────────

def get_json(session, url, params=None, retries=5, timeout=35):
    """带指数退避重试的 GET JSON。"""
    last_err = None
    for attempt in range(retries):
        try:
            resp = session.get(url, params=params, headers=HEADERS, timeout=timeout)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise RuntimeError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep((2 ** attempt) + random.uniform(0, 0.5))
    raise RuntimeError(f"请求失败（重试 {retries} 次）: {url} | {last_err}")


def unwrap(payload):
    """XTracker 响应统一为 {success, data}。"""
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload


def iso_dt(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def parse_json_field(value):
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return []
    return []


# ── XTracker ────────────────────────────────────────────────────────

def fetch_profile(session):
    return unwrap(get_json(session, f"{XTRACKER_API}/users/{HANDLE}",
                           {"platform": PLATFORM}))


def fetch_posts_window(session, start_day, end_day, limit=1000):
    """按 YYYY-MM-DD 日期窗口取推文（end_day 为包含）。

    ⚠ XTracker 的 endDate 是排他的（不含当天）：传 endDate=11-07 只返回到 11-06。
    因此这里对 end_day 加一天，让调用方可以用「包含」语义，分块之间不重不漏。
    """
    params = {
        "platform": PLATFORM,
        "startDate": start_day.isoformat(),
        "endDate": (end_day + timedelta(days=1)).isoformat(),
        "limit": limit,
    }
    payload = unwrap(get_json(session, f"{XTRACKER_API}/users/{HANDLE}/posts", params))
    if isinstance(payload, dict):
        payload = payload.get("posts", payload.get("data", []))
    return payload if isinstance(payload, list) else []


def _post_in_period(post, year, month=None):
    dt = iso_dt(post.get("createdAt"))
    return bool(dt and dt.year == year and (month is None or dt.month == month))


def discover_start_date(session, today, verbose=True):
    """按年、月探测最早有推文的日期。失败时回退到去年 1 月 1 日。"""
    empty_years = 0
    earliest_year = None
    for year in range(today.year, 2007, -1):
        try:
            posts = fetch_posts_window(session, date(year, 1, 1), date(year, 12, 31), limit=1)
        except Exception:
            posts = []
        if any(_post_in_period(p, year) for p in posts):
            earliest_year = year
            empty_years = 0
        else:
            empty_years += 1
            if empty_years >= 2:
                break

    if earliest_year is None:
        if verbose:
            print("  ! 无法探测最早年份，回退到去年 1 月 1 日")
        return date(today.year - 1, 1, 1)

    for month in range(1, 13):
        last_day = (date(earliest_year + 1, 1, 1) - timedelta(days=1)
                    if month == 12 else
                    date(earliest_year, month + 1, 1) - timedelta(days=1))
        try:
            posts = fetch_posts_window(session, date(earliest_year, month, 1),
                                       last_day, limit=1)
        except Exception:
            posts = []
        if any(_post_in_period(p, earliest_year, month) for p in posts):
            return date(earliest_year, month, 1)

    return date(earliest_year, 1, 1)


def collect_all_posts(session, start, end, chunk_days, checkpoint, verbose=True):
    """分块拉取全量推文，超量窗口递归拆分，按 id 去重。"""
    posts_by_id = {}
    # 断点续采：加载上次未完成的 checkpoint（重复窗口会按 id 去重）
    if checkpoint.exists():
        try:
            with open(checkpoint, encoding="utf-8") as fh:
                for p in json.load(fh):
                    if p.get("id"):
                        posts_by_id[p["id"]] = p
        except Exception:
            pass
    stats = {"requests": 0, "chunks": 0, "splits": 0, "errors": []}

    def fetch_range(win_start, win_end, depth=0):
        try:
            batch = fetch_posts_window(session, win_start, win_end)
            stats["requests"] += 1
        except Exception as exc:
            stats["errors"].append(f"{win_start}~{win_end}: {exc}")
            return

        # 疑似被服务端截断 → 二分；限制深度防止死循环
        if len(batch) >= SAFE_POSTS_PER_REQUEST and win_start < win_end and depth < 8:
            stats["splits"] += 1
            mid = win_start + (win_end - win_start) // 2
            fetch_range(win_start, mid, depth + 1)
            fetch_range(mid + timedelta(days=1), win_end, depth + 1)
            return

        for p in batch:
            pid = p.get("id")
            if pid:
                posts_by_id[pid] = p

    current = start
    while current <= end:
        chunk_end = min(current + timedelta(days=chunk_days - 1), end)
        fetch_range(current, chunk_end)
        stats["chunks"] += 1
        if stats["chunks"] % 10 == 0:
            _write_json(checkpoint, list(posts_by_id.values()))
        if verbose and stats["chunks"] % 10 == 0:
            print(f"    已处理 {stats['chunks']} 块，累计 {len(posts_by_id)} 条推文")
        current = chunk_end + timedelta(days=1)

    posts = sorted(posts_by_id.values(),
                   key=lambda p: iso_dt(p.get("createdAt")) or datetime.min.replace(tzinfo=timezone.utc))
    return posts, stats


# ── Polymarket ──────────────────────────────────────────────────────

def collect_polymarket_events(session, verbose=True):
    """多关键词搜索全部马斯克推文市场，并按 slug 拉完整 event。"""
    events = {}
    stats = {"requests": 0, "queries": len(SEARCH_QUERIES), "errors": []}

    for query in SEARCH_QUERIES:
        try:
            data = get_json(session, f"{GAMMA_API}/public-search",
                            {"q": query, "limit": 100})
            stats["requests"] += 1
        except Exception as exc:
            stats["errors"].append(f"search[{query}]: {exc}")
            continue
        for event in data.get("events", []) or []:
            title = (event.get("title") or "").lower()
            if "elon" not in title or "tweet" not in title:
                continue
            eid = event.get("id")
            if eid:
                events[eid] = event

    if verbose:
        print(f"  搜索得到 {len(events)} 个候选 event，逐个拉取完整 markets ...")

    full_events = []
    for event in events.values():
        slug = event.get("slug")
        if slug:
            try:
                data = get_json(session, f"{GAMMA_API}/events", {"slug": slug})
                stats["requests"] += 1
                if isinstance(data, list) and data:
                    event = data[0]
                elif isinstance(data, dict) and data.get("events"):
                    event = data["events"][0]
            except Exception as exc:
                stats["errors"].append(f"event[{slug}]: {exc}")
        full_events.append(event)

    full_events.sort(key=lambda e: int(e.get("id") or 0), reverse=True)
    return full_events, stats


def normalize_markets(events):
    """把 event.markets 摊平成 CSV 行，并推断已结算市场的胜出区间。"""
    rows = []
    resolutions = []
    for event in events:
        event_title = event.get("title", "")
        event_id = event.get("id")
        slug = event.get("slug", "")
        for market in event.get("markets", []) or []:
            question = market.get("question", "")
            rng = _parse_range_from_question(question)
            outcomes = parse_json_field(market.get("outcomes"))
            prices = parse_json_field(market.get("outcomePrices"))
            tokens = parse_json_field(market.get("clobTokenIds"))
            yes_price = float(prices[0]) if len(prices) > 0 else None
            no_price = float(prices[1]) if len(prices) > 1 else None
            rows.append({
                "event_id": event_id,
                "event_title": event_title,
                "slug": slug,
                "market_id": market.get("id"),
                "condition_id": market.get("conditionId"),
                "question": question,
                "range_low": rng[0] if rng else None,
                "range_high": rng[1] if rng else None,
                "yes_price": yes_price,
                "no_price": no_price,
                "outcomes": "|".join(str(o) for o in outcomes),
                "closed": market.get("closed"),
                "accepting_orders": market.get("acceptingOrders"),
                "volume_num": market.get("volumeNum"),
                "liquidity_num": market.get("liquidityNum"),
                "best_bid": market.get("bestBid"),
                "best_ask": market.get("bestAsk"),
                "spread": market.get("spread"),
                "start_date": market.get("startDate"),
                "end_date": market.get("endDate"),
                "yes_token_id": tokens[0] if len(tokens) > 0 else None,
                "no_token_id": tokens[1] if len(tokens) > 1 else None,
            })
            if market.get("closed") and yes_price is not None and yes_price >= 0.99 and rng:
                resolutions.append({
                    "event_id": event_id,
                    "event_title": event_title,
                    "slug": slug,
                    "question": question,
                    "winning_low": rng[0],
                    "winning_high": rng[1],
                    "yes_price": yes_price,
                    "volume_num": market.get("volumeNum"),
                    "end_date": market.get("endDate"),
                })
    return rows, resolutions


# ── 输出 ────────────────────────────────────────────────────────────

def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _write_csv(path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def export_snapshots(output_dir):
    """把 tweet_history.json 全部快照摊平成 CSV。"""
    path = ROOT / "tweet_history.json"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        snapshots = json.load(fh)
    rows = []
    for snap in snapshots:
        fetched = snap.get("fetched_at", "")
        for tracker in snap.get("trackers", []) or []:
            rows.append({
                "fetched_at": fetched,
                "title": tracker.get("title", ""),
                "window_start": tracker.get("date_range", {}).get("start", ""),
                "window_end": tracker.get("date_range", {}).get("end", ""),
                "post_count": tracker.get("post_count"),
                "avg_per_day": tracker.get("avg_per_day"),
                "market_link": tracker.get("market_link", ""),
            })
    _write_csv(output_dir / "local_snapshots.csv", rows,
               ["fetched_at", "title", "window_start", "window_end",
                "post_count", "avg_per_day", "market_link"])
    return rows


# ── 主流程 ──────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="采集全部可获取的历史数据到 data/ 目录")
    parser.add_argument("--start-date", help="最早采集日期 YYYY-MM-DD（默认自动探测）")
    parser.add_argument("--end-date", help="最晚采集日期 YYYY-MM-DD（默认今天 UTC）")
    parser.add_argument("--chunk-days", type=int, default=7, help="XTracker 分块天数（默认 7）")
    parser.add_argument("--delay", type=float, default=0.15, help="请求间隔秒（默认 0.15）")
    parser.add_argument("--output-dir", default="data", help="输出目录（默认 data）")
    parser.add_argument("--skip-xtracker", action="store_true")
    parser.add_argument("--skip-polymarket", action="store_true")
    parser.add_argument("--skip-snapshots", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="忽略 checkpoint，从头采集")
    args = parser.parse_args()

    output_dir = ROOT / args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint = output_dir / ".checkpoint_posts.json"
    if args.fresh and checkpoint.exists():
        checkpoint.unlink()
    today = datetime.now(timezone.utc).date()
    end_day = date.fromisoformat(args.end_date) if args.end_date else today

    report = {
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "warnings": [],
        "xtracker": {},
        "polymarket": {},
        "snapshots": {},
    }
    session = requests.Session()

    # ── XTracker ────────────────────────────────────────────────────
    if not args.skip_xtracker:
        print("\n=== [1/3] XTracker 全量推文 ===")
        try:
            profile = fetch_profile(session)
            trackings = profile.get("trackings", []) or []
            api_total = (profile.get("_count") or {}).get("posts")
            _write_json(output_dir / "xtracker_profile.json", profile)

            track_rows = [{
                "id": t.get("id"),
                "title": t.get("title", ""),
                "start_date": t.get("startDate"),
                "end_date": t.get("endDate"),
                "is_active": t.get("isActive"),
                "target": t.get("target"),
                "market_link": t.get("marketLink", ""),
            } for t in trackings]
            _write_csv(output_dir / "xtracker_trackings.csv", track_rows,
                       ["id", "title", "start_date", "end_date",
                        "is_active", "target", "market_link"])
            print(f"  profile 已保存，trackings={len(trackings)}，API 总推文数={api_total}")

            start_day = (date.fromisoformat(args.start_date) if args.start_date
                         else discover_start_date(session, today))
            print(f"  采集区间: {start_day} -> {end_day}（块大小 {args.chunk_days} 天）")
            posts, xstats = collect_all_posts(session, start_day, end_day,
                                              args.chunk_days, checkpoint)
            time.sleep(args.delay)

            _write_json(output_dir / "xtracker_posts.json", posts)
            _write_csv(output_dir / "xtracker_posts.csv", [{
                "id": p.get("id"),
                "created_at": p.get("createdAt"),
                "platform_id": p.get("platformId"),
                "content": (p.get("content") or "").replace("\n", " ")[:500],
                "metrics": json.dumps(p.get("metrics") or {}, ensure_ascii=False),
            } for p in posts], ["id", "created_at", "platform_id", "content", "metrics"])

            first = posts[0].get("createdAt") if posts else None
            last = posts[-1].get("createdAt") if posts else None
            coverage = round(100.0 * len(posts) / api_total, 1) if api_total else None
            report["xtracker"] = {
                "start_date": start_day.isoformat(),
                "end_date": end_day.isoformat(),
                "posts_collected": len(posts),
                "api_total_posts": api_total,
                "coverage_pct": coverage,
                "first_post": first,
                "last_post": last,
                "trackings": len(trackings),
                **xstats,
            }
            if coverage is not None and coverage < 95:
                report["warnings"].append(
                    f"XTracker 覆盖率仅 {coverage}%：可尝试更早的 --start-date 或更小的 --chunk-days")
            if xstats["errors"]:
                report["warnings"].append(f"XTracker 有 {len(xstats['errors'])} 个窗口采集失败，详见 report")
            print(f"  完成: {len(posts)} 条推文（{first} ~ {last}），覆盖率 {coverage}%")
            if checkpoint.exists():
                checkpoint.unlink()
        except Exception as exc:
            report["warnings"].append(f"XTracker 采集失败: {exc}")
            print(f"  ! XTracker 采集失败: {exc}")

    # ── Polymarket ──────────────────────────────────────────────────
    if not args.skip_polymarket:
        print("\n=== [2/3] Polymarket 全部推文市场 ===")
        try:
            events, pstats = collect_polymarket_events(session)
            time.sleep(args.delay)
            _write_json(output_dir / "polymarket_events.json", events)
            market_rows, resolutions = normalize_markets(events)
            _write_csv(output_dir / "polymarket_markets.csv", market_rows, [
                "event_id", "event_title", "slug", "market_id", "condition_id",
                "question", "range_low", "range_high", "yes_price", "no_price",
                "outcomes", "closed", "accepting_orders", "volume_num",
                "liquidity_num", "best_bid", "best_ask", "spread",
                "start_date", "end_date", "yes_token_id", "no_token_id",
            ])
            _write_csv(output_dir / "polymarket_resolutions.csv", resolutions, [
                "event_id", "event_title", "slug", "question",
                "winning_low", "winning_high", "yes_price", "volume_num", "end_date",
            ])
            closed = sum(1 for e in events if e.get("closed"))
            report["polymarket"] = {
                "events": len(events),
                "closed_events": closed,
                "open_events": len(events) - closed,
                "markets": len(market_rows),
                "resolutions": len(resolutions),
                **pstats,
            }
            print(f"  完成: {len(events)} 个 event（活跃 {len(events)-closed}，已结算 {closed}），"
                  f"{len(market_rows)} 个子市场，{len(resolutions)} 个胜出区间")
            if pstats["errors"]:
                report["warnings"].append(
                    f"Polymarket 有 {len(pstats['errors'])} 次请求失败，详见 report")

        except Exception as exc:
            report["warnings"].append(f"Polymarket 采集失败: {exc}")
            print(f"  ! Polymarket 采集失败: {exc}")

    # ── 本地快照 ────────────────────────────────────────────────────
    if not args.skip_snapshots:
        print("\n=== [3/3] 本地历史快照 ===")
        rows = export_snapshots(output_dir)
        report["snapshots"] = {
            "snapshot_rows": len(rows),
            "files": "local_snapshots.csv",
        }
        print(f"  完成: {len(rows)} 行快照数据 -> local_snapshots.csv")

    _write_json(output_dir / "collection_report.json", report)
    print(f"\n全部完成，数据保存在 {output_dir}/，汇总见 collection_report.json")
    if report["warnings"]:
        print("\n警告:")
        for warning in report["warnings"]:
            print(f"  - {warning}")


if __name__ == "__main__":
    main()
