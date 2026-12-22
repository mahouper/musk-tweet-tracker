#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""采集已结算 Elon tweet 市场的小时级价格历史（供回测用）。

数据源：https://data-api.polymarket.com/v2/prices-history
实测（2026-12-22）：
  - 旧 CLOB /prices-history 已下线（410 Gone）
  - v2 用 token_id + start/end（跨度 ≤ 15 天）+ bucket_seconds=3600
    可以拿到任意历史市场的 1 小时桶价格序列（即使市场早已结算）
  - 不用 start/end 而用 interval=max 时，只有近 30 天的数据是 1h 桶，
    更早的会被降为 12h 桶 —— 所以这里按每个市场的窗口显式传 start/end

输出：data/price_history_settled.jsonl（每行一个 token 的价格序列）
      - 自动跳过已存在的 token（断点续采）
      - 逐条打印进度，连续失败 >= --max-failures 自动停止

用法：
    .venv/bin/python collect_settled_prices.py --dry-run
    .venv/bin/python collect_settled_prices.py
    .venv/bin/python collect_settled_prices.py --since 2026-06-01 --max-events 10
"""
import argparse
import csv
import json
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

from market_parse import parse_range_from_question, window_bounds

ROOT = Path(__file__).parent
DATA = ROOT / "data"
DATA_API = "https://data-api.polymarket.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; musk-tweet-tracker/1.0)"}


def iso_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_json(session, url, params, timeout, retries):
    last_err = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, params=params, headers=HEADERS, timeout=timeout)
            if resp.status_code in (429,) or resp.status_code >= 500:
                raise RuntimeError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt < retries:
                time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(str(last_err))


def fetch_history(session, token, t_start, t_end, bucket, timeout, retries):
    params = {
        "token_id": token,
        "start": int(t_start),
        "end": int(t_end),
        "bucket_seconds": bucket,
    }
    pts, cursor, pages = [], None, 0
    while pages < 20:
        p = dict(params)
        if cursor:
            p["cursor"] = cursor
        data = get_json(session, f"{DATA_API}/v2/prices-history", p, timeout, retries)
        pages += 1
        if isinstance(data, dict):
            pts.extend(data.get("data") or [])
            pg = data.get("pagination") or {}
            cursor = pg.get("next_cursor")
            if not (pg.get("has_more") and cursor):
                break
        else:
            break
    pts.sort(key=lambda x: x.get("timestamp", 0))
    return pts


def build_targets(since_dt, pad_before_days, pad_after_hours):
    """按已结算 event 组装待采 token 列表。"""
    with open(DATA / "polymarket_resolutions.csv", encoding="utf-8") as fh:
        resolutions = list(csv.DictReader(fh))
    with open(DATA / "polymarket_markets.csv", encoding="utf-8") as fh:
        markets = list(csv.DictReader(fh))

    markets_by_slug = defaultdict(list)
    for m in markets:
        markets_by_slug[m.get("slug", "")].append(m)

    seen = set()
    events = []
    for r in resolutions:
        ev_id = r.get("event_id", "")
        slug = r.get("slug", "")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        bound = window_bounds(r.get("question", ""), r.get("end_date", ""))
        if not bound:
            continue
        start_dt, end_dt, ndays = bound
        if start_dt < since_dt:
            continue
        try:
            win_lo, win_hi = int(r["winning_low"]), int(r["winning_high"])
        except Exception:  # noqa: BLE001
            win_lo = win_hi = None

        targets = []
        for m in sorted(markets_by_slug.get(slug, []),
                        key=lambda x: float(x.get("volume_num") or 0), reverse=True):
            rg = parse_range_from_question(m.get("question", ""))
            if not rg:
                continue
            token = (m.get("yes_token_id") or "").strip()
            if not token:
                continue
            targets.append({
                "token": token,
                "market_id": m.get("market_id", ""),
                "question": m.get("question", ""),
                "range_low": rg[0],
                "range_high": rg[1],
                "volume": float(m.get("volume_num") or 0),
                "is_winner": (rg[0] == win_lo and rg[1] == win_hi) if win_lo is not None else None,
            })
        events.append({
            "event_id": ev_id,
            "event_slug": slug,
            "event_title": r.get("event_title", ""),
            "window_start": start_dt,
            "window_end": end_dt,
            "days": ndays,
            "targets": targets,
        })

    events.sort(key=lambda e: e["window_end"])
    out = []
    for e in events:
        t_start = int((e["window_start"] - timedelta(days=pad_before_days)).timestamp())
        t_end = int((e["window_end"] + timedelta(hours=pad_after_hours)).timestamp())
        # v2 单次请求跨度上限 15 天，超出则跳过提示
        if (t_end - t_start) > 15 * 86400:
            continue
        for t in e["targets"]:
            out.append({
                **t,
                "event_id": e["event_id"],
                "event_slug": e["event_slug"],
                "event_title": e["event_title"],
                "window_start": iso_z(e["window_start"]),
                "window_end": iso_z(e["window_end"]),
                "days": e["days"],
                "_t_start": t_start,
                "_t_end": t_end,
            })
    return out


def load_done(output_path):
    done = set()
    if output_path.exists():
        with open(output_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    done.add(json.loads(line)["token"])
                except Exception:  # noqa: BLE001
                    pass
    return done


def main():
    ap = argparse.ArgumentParser(description="采集已结算市场小时级价格历史（回测用）")
    ap.add_argument("--since", default="2025-11-01", help="只采窗口起点 >= 该日期的市场（默认 2025-11-01）")
    ap.add_argument("--max-events", type=int, default=0, help="最多采几个 event（0=全部）")
    ap.add_argument("--max-markets", type=int, default=0, help="每个 event 最多采几个区间（0=全部）")
    ap.add_argument("--bucket-seconds", type=int, default=3600, help="桶宽（默认 3600=1 小时）")
    ap.add_argument("--pad-before-days", type=int, default=2, help="窗口起点前多采几天（默认 2）")
    ap.add_argument("--pad-after-hours", type=int, default=12, help="窗口结束后多采几小时（默认 12）")
    ap.add_argument("--timeout", type=float, default=15, help="单请求超时秒（默认 15）")
    ap.add_argument("--retries", type=int, default=1, help="失败重试次数（默认 1）")
    ap.add_argument("--delay", type=float, default=0.0, help="每个请求之间的间隔秒（默认 0）")
    ap.add_argument("--max-failures", type=int, default=8, help="连续失败多少次自动停（默认 8）")
    ap.add_argument("--output", default="price_history_settled.jsonl")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    since_dt = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
    targets = build_targets(since_dt, args.pad_before_days, args.pad_after_hours)
    if args.max_events:
        keep_events = []
        seen_ev = set()
        for t in targets:
            if t["event_slug"] not in seen_ev:
                if len(seen_ev) >= args.max_events:
                    continue
                seen_ev.add(t["event_slug"])
            keep_events.append(t)
        targets = keep_events
    if args.max_markets:
        counts = defaultdict(int)
        trimmed = []
        for t in targets:
            if counts[t["event_slug"]] >= args.max_markets:
                continue
            counts[t["event_slug"]] += 1
            trimmed.append(t)
        targets = trimmed

    output_path = DATA / args.output
    done = load_done(output_path)
    pending = [t for t in targets if t["token"] not in done]
    n_events = len({t["event_slug"] for t in targets})

    print(f"已结算市场: {n_events} 个 event | token 目标 {len(targets)} | "
          f"已完成 {len(done & {t['token'] for t in targets})} | 待采 {len(pending)}")
    print(f"参数: bucket={args.bucket_seconds}s, timeout={args.timeout}s, retries={args.retries}, "
          f"pad_before={args.pad_before_days}d, pad_after={args.pad_after_hours}h, "
          f"since={args.since}")
    if args.dry_run:
        for i, t in enumerate(pending, 1):
            print(f"  {i:4d}. [{t['window_start'][:10]}~{t['window_end'][:10]} {t['days']}d] "
                  f"{t['question'][:72]}")
        if not pending:
            print("  无待采目标")
        return
    if not pending:
        print("全部已完成，无需重采。")
        return

    session = requests.Session()
    ok = fail = empty = 0
    consecutive_failures = 0
    t0 = time.time()
    with open(output_path, "a", encoding="utf-8") as out:
        for i, t in enumerate(pending, 1):
            started = time.time()
            try:
                hist = fetch_history(session, t["token"], t["_t_start"], t["_t_end"],
                                     args.bucket_seconds, args.timeout, args.retries)
                rec = {
                    "token": t["token"],
                    "event_id": t["event_id"],
                    "event_slug": t["event_slug"],
                    "event_title": t["event_title"],
                    "question": t["question"],
                    "range_low": t["range_low"],
                    "range_high": t["range_high"],
                    "volume": t["volume"],
                    "is_winner": t["is_winner"],
                    "window_start": t["window_start"],
                    "window_end": t["window_end"],
                    "days": t["days"],
                    "bucket_seconds": args.bucket_seconds,
                    "history": hist,
                    "collected_at": iso_z(datetime.now(timezone.utc)),
                }
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out.flush()
                ok += 1
                if not hist:
                    empty += 1
                consecutive_failures = 0
                elapsed = time.time() - started
                if i == 1 or i % 20 == 0 or i == len(pending) or elapsed > 3:
                    print(f"[{i}/{len(pending)}] OK   {t['question'][:58]:<58} "
                          f"{len(hist):4d}点 {elapsed:4.1f}s", flush=True)
            except Exception as exc:  # noqa: BLE001
                fail += 1
                consecutive_failures += 1
                print(f"[{i}/{len(pending)}] FAIL {t['question'][:58]:<58} "
                      f"{time.time()-started:4.1f}s | {exc}", flush=True)
                if consecutive_failures >= args.max_failures:
                    print(f"\n连续失败 {consecutive_failures} 次，自动停止。"
                          f"成功 {ok}，失败 {fail}。稍后重跑即可断点续采。")
                    break
            if args.delay:
                time.sleep(args.delay)

    dt = time.time() - t0
    print(f"\n完成: 成功 {ok}（其中空序列 {empty}）, 失败 {fail}, 用时 {dt:.1f}s")
    print(f"结果保存在 {output_path}")


if __name__ == "__main__":
    main()
