#!/usr/bin/env python3
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# BLOCK 6: main.py — Main Dashboard
#
# Ties all modules into a single CLI panel.
# One run = full picture: current pace, wave phase,
# forecast, best structures, NO opportunities.
#
# python main.py              — full dashboard
# python main.py --monitor    — continuous monitoring (every 30 min)
# python main.py --stats      — trade stats only
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

import sys
import time
import re
import argparse
from datetime import datetime, timezone

from polymarket_client import (
    search_tweet_markets,
    get_event_by_slug,
    get_event_markets,
    print_markets_table,
)
from tweet_tracker import get_current_status, load_history, get_daily_counts
from analyzer import (
    rolling_average,
    detect_wave_phase,
    forecast_range,
    score_ranges,
    find_no_corridor_plays,
)
from position_builder import (
    build_yes_structures,
    build_no_structures,
    build_corridor_no,
    format_position_report,
)
from trade_logger import print_stats
from config import MAX_STRUCTURE_COST


def infer_total_days(title: str) -> int:
    """从市场标题推断窗口天数。

    'December 1 - December 8' → 7
    'Dec 3 - Dec 5'           → 2
    'Feb 21-28'              → 7
    推断不出来时默认 7 天。
    """
    m = re.search(r"(\d+)\s*[-–]\s*(?:\w+\s+)?(\d+)", title)
    if m:
        start, end = int(m.group(1)), int(m.group(2))
        if end > start:
            return end - start
    return 7


def resolve_status(manual_rate=None, manual_count=None):
    """获取当前推文数与发帖速率。

    优先使用命令行手动输入（API 不可用时的兜底），
    否则从 XTracker API 抓取，失败则用默认值。
    """
    if manual_rate is not None:
        count = manual_count if manual_count is not None else 0
        print(f"  [手动输入] 当前计数: {count} | 发帖速率: {manual_rate:.1f}/天")
        return {
            "daily_rate": manual_rate,
            "current_count": count,
            "trackers": [{"post_count": count}] if count else [],
        }

    print("\n[1/4] Fetching tweet activity from XTracker API...")
    try:
        status = get_current_status()
        daily_rate = status["daily_rate"] or 34.0
        count = status["trackers"][0]["post_count"] if status["trackers"] else 0
        print(f"  Current pace: {daily_rate:.1f} tweets/day")
        for t in status["trackers"]:
            rng = t["date_range"]
            print(f"  Counter: {t['post_count']} posts  |  "
                  f"{rng.get('start', '?')} -> {rng.get('end', '?')}")
        return {
            "daily_rate": daily_rate,
            "current_count": count,
            "trackers": status["trackers"],
        }
    except Exception as e:
        print(f"  XTracker API unavailable ({e}), using default rate")
        return {"daily_rate": 34.0, "current_count": 0, "trackers": []}


def run_dashboard(slug=None, manual_rate=None, manual_count=None):

    # ── 6.1 Header ──────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("  MUSK TWEET TRACKER — POLYMARKET DASHBOARD")
    print(f"  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print("=" * 70)

    # ── 6.2 Step 1: Current pace ────────────────────────────────────
    result = resolve_status(manual_rate, manual_count)
    daily_rate = result["daily_rate"]
    current_count = result["current_count"]
    status = {"trackers": result["trackers"]}

    # ── 6.3 Step 2: Wave analysis ───────────────────────────────────
    # Determine phase: wave / calm / normal.
    # This is the key factor — if Musk is in a wave,
    # the forecast shifts significantly upward.
    print("\n[2/4] Analyzing tweet patterns...")
    history = load_history()
    daily_counts = get_daily_counts(history)
    daily_values = [d["avg_per_day"] for d in daily_counts] if daily_counts else [daily_rate]

    wave = detect_wave_phase(daily_values)
    avg = rolling_average(daily_values)

    print(f"  Phase: {wave['phase'].upper()}")
    print(f"  Trend: {wave['trend']:+.1f} tweets/day")
    print(f"  Rolling avg ({len(daily_values)}d): {avg:.1f}")
    print(f"  Confidence: {wave['confidence']:.0%}")

    # ── 6.4 Step 3: Fetch Polymarket markets ────────────────────────
    # Pull active tweet markets and display a price table.
    print("\n[3/4] Fetching Polymarket tweet markets...")
    try:
        if slug:
            event = get_event_by_slug(slug)
            events = [event] if event else []
            if not events:
                print(f"  No event found for slug: {slug}")
                return
            print(f"  [指定市场] {event.get('title')}")
        else:
            events = search_tweet_markets()
            if not events:
                print("  No active tweet markets found.")
                return
    except Exception as e:
        print(f"  Polymarket API error: {e}")
        return

    for event in events:
        print_markets_table(event)
        markets = get_event_markets(event)

        if not markets:
            continue

        title = event.get("title", "")
        total_days = infer_total_days(title)

        days_elapsed = 0
        if current_count and daily_rate > 0:
            days_elapsed = min(current_count / daily_rate, total_days - 0.1)

        # ── 6.5 Step 3b: Forecast ──────────────────────────────────
        # Blended forecast: mix of current pace and historical average.
        fc = forecast_range(
            current_count=current_count,
            days_elapsed=min(days_elapsed, total_days - 0.1),
            total_days=total_days,
            daily_avg=avg if avg > 0 else daily_rate,
        )

        print(f"\n  FORECAST (next {fc['days_remaining']:.1f} days):")
        print(f"  Projected total: {fc['projected_total']} tweets")
        print(f"  Range: {fc['low_estimate']} - {fc['high_estimate']}")
        print(f"  Pace: {fc['current_pace']}/day  |  Blended: {fc['blended_rate']}/day")

        # ── 6.6 Step 4: Build positions ─────────────────────────────
        # Find the best YES structures, NO outside forecast,
        # and corridor NO plays.
        print(f"\n[4/4] Building positions...")

        yes_structs = build_yes_structures(markets, current_count=current_count)
        no_structs = build_no_structures(
            markets,
            forecast_low=fc["low_estimate"],
            forecast_high=fc["high_estimate"],
        )
        corridor = build_corridor_no(
            markets,
            current_count=current_count,
            daily_rate=daily_rate,
            days_remaining=fc["days_remaining"],
        )

        report = format_position_report(yes_structs, no_structs, corridor)
        print(report)

        # ── 6.7 Score individual ranges ─────────────────────────────
        # For each range: landing probability,
        # edge vs market price, best side (YES/NO).
        try:
            scored = score_ranges(markets, fc)
            print(f"\n  RANGE SCORING (by edge)")
            print(f"  {'Range':<15} {'P(land)':<10} {'Side':<6} {'Edge':<10} {'Price'}")
            print(f"  {'-'*55}")
            for s in scored[:8]:
                rng = (f"{s['range_low']}-{s['range_high']}"
                       if s['range_high'] < 9999 else f"{s['range_low']}+")
                price = s['yes_price'] if s['best_side'] == 'YES' else s['no_price']
                print(f"  {rng:<15} {s['est_probability']*100:.1f}%{'':<5} "
                      f"{s['best_side']:<6} {s['best_edge']*100:+.1f}c{'':<5} "
                      f"{price*100:.1f}c")
        except ImportError:
            print("\n  (install scipy for range scoring: pip install scipy)")

    # ── 6.8 Trade stats ─────────────────────────────────────────────
    print_stats()


# ── 6.9 Monitor mode ────────────────────────────────────────────────
# Runs the dashboard in a loop. Default interval: every 30 minutes.
# Ctrl+C to stop.

def monitor_loop(interval_minutes: int = 30, slug=None, manual_rate=None, manual_count=None):
    print(f"Starting monitor mode (every {interval_minutes} min). Ctrl+C to stop.\n")
    while True:
        try:
            run_dashboard(slug=slug, manual_rate=manual_rate, manual_count=manual_count)
            print(f"\nNext update in {interval_minutes} minutes...")
            time.sleep(interval_minutes * 60)
        except KeyboardInterrupt:
            print("\nMonitor stopped.")
            break


# ── 6.10 Entry point ────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Musk Tweet Tracker Dashboard")
    parser.add_argument("--monitor", action="store_true",
                        help="Continuous monitoring mode")
    parser.add_argument("--interval", type=int, default=30,
                        help="Monitor interval in minutes")
    parser.add_argument("--stats", action="store_true",
                        help="Show trade stats only")
    parser.add_argument("--slug", type=str, default=None,
                        help="Exact market slug, e.g. elon-musk-of-tweets-december-1-december-8-2026")
    parser.add_argument("--rate", type=float, default=None,
                        help="Manually set tweets/day (bypasses xtracker.io)")
    parser.add_argument("--count", type=int, default=None,
                        help="Manually set current tweet count (used with --rate)")
    args = parser.parse_args()

    if args.stats:
        print_stats()
    elif args.monitor:
        monitor_loop(args.interval, slug=args.slug,
                     manual_rate=args.rate, manual_count=args.count)
    else:
        run_dashboard(slug=args.slug, manual_rate=args.rate, manual_count=args.count)
