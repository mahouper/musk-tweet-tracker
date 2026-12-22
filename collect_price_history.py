#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
轻量价格历史采集器 —— 可随时中断、断点续采、实时进度

只采活跃市场的热门区间，默认 5 个 event × 6 个区间 = 30 个请求，
每个请求 8 秒超时、失败重试 1 次，连续失败 3 次自动停止。
结果逐条追加写入 data/price_history.jsonl，重跑自动跳过已完成的。

用法：
    .venv/bin/python collect_price_history.py --dry-run    # 先看要采哪些
    .venv/bin/python collect_price_history.py              # 默认轻量采集
    .venv/bin/python collect_price_history.py --all-events --max-tokens 50 --timeout 15  # 全量（慢）

接口说明（2026-12 迁移）：旧 CLOB /prices-history 已下线（返回 410 Gone），
现用 data-api.polymarket.com/v2/prices-history，参数为 token_id + interval/bucket_seconds。
"""

import argparse
import json
import time
from pathlib import Path

import requests

ROOT = Path(__file__).parent
DATA = ROOT / "data"
DATA_API = "https://data-api.polymarket.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; musk-tweet-tracker/1.0)"}


def parse_json_field(value):
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return []
    return []


def get_json(session, url, params, timeout, retries):
    last_err = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, params=params, headers=HEADERS, timeout=timeout)
            if resp.status_code >= 500 or resp.status_code == 429:
                raise RuntimeError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(0.5)
    raise RuntimeError(str(last_err))


def build_targets(events, max_events, max_tokens, only_active):
    targets = []
    pool = [e for e in events if not e.get("closed")] if only_active else events
    pool = pool[:max_events]
    for event in pool:
        markets = sorted(
            event.get("markets", []) or [],
            key=lambda m: float(m.get("volumeNum") or 0),
            reverse=True,
        )
        for market in markets[:max_tokens]:
            tokens = parse_json_field(market.get("clobTokenIds"))
            if not tokens:
                continue
            targets.append({
                "token": str(tokens[0]),
                "event_slug": event.get("slug", ""),
                "event_title": event.get("title", ""),
                "question": market.get("question", ""),
                "volume": market.get("volumeNum"),
            })
    return targets


def load_done(output_path):
    done = set()
    if output_path.exists():
        for line in output_path.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["token"])
            except Exception:
                pass
    return done


def main():
    parser = argparse.ArgumentParser(description="轻量采价格历史（断点续采，实时进度）")
    parser.add_argument("--max-events", type=int, default=5, help="最多采几个 event（默认 5）")
    parser.add_argument("--max-tokens", type=int, default=6, help="每个 event 最多采几个区间（默认 6）")
    parser.add_argument("--all-events", action="store_true", help="包含已结算市场（慢）")
    parser.add_argument("--timeout", type=float, default=8, help="单请求超时秒（默认 8）")
    parser.add_argument("--retries", type=int, default=1, help="失败重试次数（默认 1）")
    parser.add_argument("--interval", default="max",
                        help="时间窗口：max=全历史 / 1d / 1w / 1m（默认 max）")
    parser.add_argument("--bucket-seconds", type=int, default=None,
                        help="桶宽秒数 60~86400；max/1m 最小 600，1w 最小 300；省略则由服务选")
    parser.add_argument("--max-failures", type=int, default=3, help="连续失败几次就停（默认 3）")
    parser.add_argument("--output", default="price_history.jsonl")
    parser.add_argument("--dry-run", action="store_true", help="只列出目标，不请求")
    args = parser.parse_args()

    source = DATA / "polymarket_events.json"
    if not source.exists():
        print(f"找不到 {source}，请先运行 ./collect.sh 采集核心数据")
        return

    with open(source, encoding="utf-8") as fh:
        events = json.load(fh)

    targets = build_targets(events, args.max_events, args.max_tokens,
                            only_active=not args.all_events)
    output_path = DATA / args.output
    done = load_done(output_path)
    pending = [t for t in targets if t["token"] not in done]

    print(f"目标 {len(targets)} 个 token | 已完成 {len(done)} | 待采 {len(pending)}")
    print(f"参数: events<={args.max_events}, tokens/event<={args.max_tokens}, "
          f"timeout={args.timeout}s, retries={args.retries}, "
          f"interval={args.interval}, bucket_seconds={args.bucket_seconds}")
    if args.dry_run:
        for i, t in enumerate(pending, 1):
            print(f"  {i:2d}. [{t['event_title'][:40]}] {t['question'][:50]} "
                  f"(vol={t['volume']})")
        if not pending:
            print("  无待采目标")
        return
    if not pending:
        print("全部已完成，无需重采")
        return

    session = requests.Session()
    consecutive_failures = 0
    ok_count = 0
    failed_count = 0

    for i, target in enumerate(pending, 1):
        started = time.time()
        try:
            params = {"token_id": target["token"], "interval": args.interval}
            if args.bucket_seconds is not None:
                params["bucket_seconds"] = args.bucket_seconds
            data = get_json(
                session, f"{DATA_API}/v2/prices-history",
                params, args.timeout, args.retries,
            )
            history = data.get("data", []) if isinstance(data, dict) else []
            pagination = data.get("pagination", {}) if isinstance(data, dict) else {}
            # 自动翻页（新接口默认每页最多 10000 点，正常一批足够）
            seen_cursors = set()
            while pagination.get("has_more") and pagination.get("next_cursor"):
                cursor = pagination["next_cursor"]
                if cursor in seen_cursors:
                    break
                seen_cursors.add(cursor)
                next_params = dict(params, cursor=cursor)
                more = get_json(session, f"{DATA_API}/v2/prices-history",
                                next_params, args.timeout, args.retries)
                history.extend(more.get("data", []) if isinstance(more, dict) else [])
                pagination = more.get("pagination", {}) if isinstance(more, dict) else {}
            record = {**target, "interval": args.interval,
                      "bucket_seconds": args.bucket_seconds,
                      "history": history, "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            with open(output_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            elapsed = time.time() - started
            consecutive_failures = 0
            ok_count += 1
            print(f"[{i}/{len(pending)}] OK   {target['question'][:48]:<48} "
                  f"{len(history):4d}点 {elapsed:5.1f}s", flush=True)
        except Exception as exc:
            elapsed = time.time() - started
            consecutive_failures += 1
            failed_count += 1
            print(f"[{i}/{len(pending)}] FAIL {target['question'][:48]:<48} "
                  f"{elapsed:5.1f}s | {exc}", flush=True)
            if consecutive_failures >= args.max_failures:
                print(f"\n连续失败 {consecutive_failures} 次，自动停止。"
                      f"已成功 {ok_count} 个，失败 {failed_count} 个。")
                print("可能原因：data-api 不可达 / 响应过慢。可稍后重跑（已完成部分会跳过）。")
                break

    else:
        print(f"\n完成：成功 {ok_count} 个，失败 {failed_count} 个。")

    print(f"结果保存在 {output_path}（每行一个 token 的价格序列）")


if __name__ == "__main__":
    main()
