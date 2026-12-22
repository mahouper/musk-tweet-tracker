# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# BLOCK 2: tweet_tracker.py — Musk Tweet Tracker (XTracker API)
#
# 数据源：xtracker.polymarket.com — Polymarket 官方结算源
# 无需 API key。按每个 tracking 的精确时间窗口统计推文数。
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

import json
from typing import Optional
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

HISTORY_FILE = Path(__file__).parent / "tweet_history.json"
XTRACKER_API = "https://xtracker.polymarket.com/api"
HANDLE = "elonmusk"
PLATFORM = "x"


# ── 2.1 XTracker API 底层调用 ───────────────────────────────────────

def _get(endpoint: str, params: dict) -> dict:
    resp = requests.get(
        f"{XTRACKER_API}{endpoint}",
        params=params,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=25,
    )
    resp.raise_for_status()
    return resp.json()


def _unwrap(data):
    """响应形如 {success: bool, data: ...}，取出 data。"""
    if isinstance(data, dict) and "success" in data and "data" in data:
        return data["data"]
    return data


def fetch_profile() -> dict:
    """获取 elonmusk profile（含 trackings 数组与 _count）。"""
    return _unwrap(_get(f"/users/{HANDLE}", {"platform": PLATFORM}))


def fetch_posts(start: str = None, end: str = None, limit: int = 1000) -> list:
    """获取推文数组。start/end 为 YYYY-MM-DD，可选。"""
    params = {"platform": PLATFORM, "limit": limit}
    if start:
        params["startDate"] = start
    if end:
        params["endDate"] = end
    posts = _unwrap(_get(f"/users/{HANDLE}/posts", params)) or []
    if isinstance(posts, list):
        return posts
    return posts.get("posts", posts.get("data", [])) if isinstance(posts, dict) else []


# ── 2.2 时间窗口计数 ────────────────────────────────────────────────

def _parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def extract_trackers(profile: dict) -> list:
    """把 profile.trackings 转成统一 tracker 结构。

    一次拉取近期全部 posts（按最早窗口起点），本地按各窗口精确过滤，
    避免对每个窗口重复请求，也绕开 API 对 ISO 时间戳参数的不确定性。
    """
    trackings = [t for t in (profile.get("trackings", []) or []) if t.get("isActive", True)]
    if not trackings:
        return []

    # 找到最早的窗口起点，一次性取回全部相关 posts
    starts = [_parse_iso(t.get("startDate")) for t in trackings]
    starts = [s for s in starts if s]
    fetch_start = min(starts).date().isoformat() if starts else None
    try:
        all_posts = fetch_posts(fetch_start)
    except Exception:
        return []

    post_times = [_parse_iso(p.get("createdAt")) for p in all_posts]
    post_times = [t for t in post_times if t]

    trackers = []
    for t in trackings:
        start, end = _parse_iso(t.get("startDate")), _parse_iso(t.get("endDate"))
        if not start or not end:
            continue
        count = sum(1 for pt in post_times if start <= pt <= end)
        days = (end - start).total_seconds() / 86400
        avg = round(count / days, 1) if days > 0 else None
        trackers.append({
            "post_count": count,
            "avg_per_day": avg,
            "pace": avg,
            "date_range": {"start": t.get("startDate"), "end": t.get("endDate")},
            "title": t.get("title", ""),
            "market_link": t.get("marketLink", ""),
        })
    return trackers


# ── 2.3 本地快照历史 ───────────────────────────────────────────────

def load_history() -> list:
    if HISTORY_FILE.exists():
        with open(HISTORY_FILE) as f:
            return json.load(f)
    return []


def save_snapshot(snapshot: dict):
    history = load_history()
    history.append(snapshot)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    history = [h for h in history if h.get("fetched_at", "") > cutoff]
    with open(HISTORY_FILE, "w") as f:
        json.dump(history, f, indent=2)


def get_daily_counts(history: list) -> list:
    if not history:
        return []
    daily = {}
    for snap in sorted(history, key=lambda x: x["fetched_at"]):
        date = snap["fetched_at"][:10]
        for tracker in snap.get("trackers", []):
            avg = tracker.get("avg_per_day")
            if avg:
                daily[date] = {
                    "date": date,
                    "avg_per_day": avg,
                    "post_count": tracker["post_count"],
                    "pace": tracker.get("pace"),
                }
    return list(daily.values())


def estimate_current_daily_rate(data: dict) -> Optional[float]:
    """估算当前发帖速率。

    优先取正在进行中（结束时间 > 现在）且窗口最短的 tracker，
    它最能反映当前 pace；否则退回所有 tracker 的中位数速率。
    """
    trackers = data.get("trackers", [])
    if not trackers:
        return None

    now = datetime.now(timezone.utc)
    ongoing = []
    for t in trackers:
        end = _parse_iso(t.get("date_range", {}).get("end"))
        if end and end > now and t.get("avg_per_day"):
            ongoing.append(t)

    if ongoing:
        # 窗口最短的进行中 market 最贴近当前速率
        def span(t):
            s = _parse_iso(t["date_range"]["start"])
            e = _parse_iso(t["date_range"]["end"])
            return (e - s).total_seconds() if s and e else float("inf")
        best = min(ongoing, key=span)
        return best.get("avg_per_day")

    rates = [t["avg_per_day"] for t in trackers if t.get("avg_per_day")]
    return rates[0] if rates else None


# ── 2.4 主入口 ─────────────────────────────────────────────────────

def get_current_status() -> dict:
    profile = fetch_profile()
    trackers = extract_trackers(profile)
    snapshot = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "trackers": trackers,
    }
    save_snapshot(snapshot)
    return {
        "timestamp": snapshot["fetched_at"],
        "daily_rate": estimate_current_daily_rate(snapshot),
        "trackers": trackers,
        "history_size": len(load_history()),
    }


if __name__ == "__main__":
    print("Fetching XTracker (xtracker.polymarket.com)...")
    try:
        status = get_current_status()
        print(f"\nTimestamp: {status['timestamp']}")
        rate = status["daily_rate"]
        print(f"Current daily rate: {f'{rate:.1f}' if rate else 'N/A'} tweets/day")
        print(f"History snapshots: {status['history_size']}")

        for i, t in enumerate(status["trackers"]):
            print(f"\nTracker #{i+1}: {t.get('title', '')}")
            print(f"  Posts: {t['post_count']}  |  Avg/day: {t.get('avg_per_day')}")
            print(f"  Range: {t['date_range']['start']} -> {t['date_range']['end']}")
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}")
