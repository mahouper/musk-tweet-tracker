#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
补采 XTracker 缺失的推文（修复 endDate 排他 bug 造成的周五空档）

原理：读取已采的 xtracker_posts.json，找出日期范围内没有任何推文的日子，
用正确的 endDate+1 重新请求这些日子，合并去重后写回。不动其他数据文件。

用法：
    .venv/bin/python patch_missing_posts.py --dry-run   # 先看哪些天要补
    .venv/bin/python patch_missing_posts.py             # 执行补采
"""

import argparse
import json
import time
from datetime import datetime, date, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).parent
DATA = ROOT / "data"
POSTS_PATH = DATA / "xtracker_posts.json"
API = "https://xtracker.polymarket.com/api"
HANDLE = "elonmusk"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def get_json(session, url, params, retries=3):
    last_err = None
    for attempt in range(retries):
        try:
            resp = session.get(url, params=params, headers=HEADERS, timeout=30)
            if resp.status_code >= 500 or resp.status_code == 429:
                raise RuntimeError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(str(last_err))


def post_date(post):
    try:
        return datetime.fromisoformat(post["createdAt"].replace("Z", "+00:00")).date()
    except Exception:
        return None


def main():
    parser = argparse.ArgumentParser(description="补采 XTracker 缺失日期的推文")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--start", help="只检查此日期之后的空档（YYYY-MM-DD）")
    parser.add_argument("--delay", type=float, default=0.1)
    args = parser.parse_args()

    if not POSTS_PATH.exists():
        print(f"找不到 {POSTS_PATH}，请先运行 ./collect.sh")
        return

    posts = json.loads(POSTS_PATH.read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in posts}
    have_days = {d for p in posts if (d := post_date(p))}

    first, last = min(have_days), max(have_days)
    check_from = date.fromisoformat(args.start) if args.start else first

    missing = []
    day = check_from
    while day <= last:
        if day not in have_days:
            missing.append(day)
        day += timedelta(days=1)

    print(f"现有 {len(by_id)} 条推文 | 范围 {first} ~ {last}")
    print(f"检测到空档 {len(missing)} 天（{missing[0] if missing else '-'} ~ {missing[-1] if missing else '-'}）")
    if args.dry_run:
        for d in missing:
            print(f"  {d} ({d.strftime('%a')})")
        return
    if not missing:
        print("无空档，无需补采")
        return

    session = requests.Session()
    added = 0
    failed = []
    # 按周分组：相邻 7 天的空档可以合并成一次请求（endDate 排他，传 +1 天）
    groups = []
    for d in missing:
        if groups and (d - groups[-1][-1]).days <= 6:
            groups[-1].append(d)
        else:
            groups.append([d])

    print(f"合并为 {len(groups)} 个请求窗口 ...")
    for i, group in enumerate(groups, 1):
        g_start, g_end = group[0], group[-1]
        try:
            data = get_json(session, f"{API}/users/{HANDLE}/posts", {
                "platform": "x",
                "startDate": g_start.isoformat(),
                "endDate": (g_end + timedelta(days=1)).isoformat(),  # 关键修复
                "limit": 1000,
            })
            batch = data.get("data", []) if isinstance(data, dict) else []
            new = 0
            for p in batch:
                if p.get("id") and p["id"] not in by_id:
                    by_id[p["id"]] = p
                    new += 1
            added += new
            print(f"[{i}/{len(groups)}] {g_start} ~ {g_end}: +{new} 条", flush=True)
        except Exception as exc:
            failed.append((g_start, g_end, str(exc)))
            print(f"[{i}/{len(groups)}] {g_start} ~ {g_end}: FAIL {exc}", flush=True)
        time.sleep(args.delay)

    merged = sorted(by_id.values(), key=lambda p: post_date(p) or date.min)
    POSTS_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")

    # 同步更新 CSV
    csv_path = DATA / "xtracker_posts.csv"
    import csv
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["id", "created_at", "platform_id", "content", "metrics"])
        writer.writeheader()
        for p in merged:
            writer.writerow({
                "id": p.get("id"),
                "created_at": p.get("createdAt"),
                "platform_id": p.get("platformId"),
                "content": (p.get("content") or "").replace("\n", " ")[:500],
                "metrics": json.dumps(p.get("metrics") or {}, ensure_ascii=False),
            })

    print(f"\n完成：新增 {added} 条，现有总计 {len(merged)} 条")
    if failed:
        print(f"失败 {len(failed)} 个窗口：")
        for s, e, err in failed:
            print(f"  {s} ~ {e}: {err}")
    # 更新报告里的覆盖率
    report_path = DATA / "collection_report.json"
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        total = (report.get("xtracker") or {}).get("api_total_posts")
        if total:
            report["xtracker"]["posts_collected"] = len(merged)
            report["xtracker"]["coverage_pct"] = round(100.0 * len(merged) / total, 1)
            report["warnings"] = [w for w in report.get("warnings", [])
                                  if "覆盖率" not in w]
            cov = report["xtracker"]["coverage_pct"]
            if cov < 95:
                report["warnings"].append(f"XTracker 覆盖率 {cov}%，仍有缺口")
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"覆盖率更新为 {cov}%")


if __name__ == "__main__":
    main()
