# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# BLOCK 1: polymarket_client.py — Polymarket API Client
#
# Connects to Polymarket directly via public API.
# No keys, no registration required.
# Gamma API — market discovery. CLOB API — prices and orderbooks.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

import re
import json
from typing import Optional
import requests
from datetime import datetime
from config import POLYMARKET_GAMMA_API, POLYMARKET_CLOB_API


# ── 1.1 Search for Musk tweet markets ──────────────────────────────
# Gamma API endpoint /public-search allows keyword-based search.
# We filter only active events with "tweet" in the title.

# 多关键词搜索：不同关键词命中的市场不同，合并去重后按 id 倒序（新的在前）
DEFAULT_SEARCH_QUERIES = [
    "Elon tweets December",
    "Elon Musk tweets",
    "Elon Musk # of tweets",
]


def search_tweet_markets(queries: list = None, limit: int = 100) -> list:
    """搜索未结算的马斯克推文市场。

    Gamma API 的 active 字段不可靠（已结算 event 仍为 True），
    必须同时检查 event.closed 和子市场的 acceptingOrders。
    """
    if queries is None:
        queries = DEFAULT_SEARCH_QUERIES

    found = {}
    for query in queries:
        try:
            resp = requests.get(
                f"{POLYMARKET_GAMMA_API}/public-search",
                params={"q": query, "limit": limit},
                timeout=15,
            )
            resp.raise_for_status()
            events = resp.json().get("events", [])
        except Exception:
            continue

        for e in events:
            title = e.get("title", "").lower()
            if "elon" not in title or "tweet" not in title:
                continue
            if e.get("closed"):
                continue
            open_markets = [
                m for m in e.get("markets", [])
                if not m.get("closed") and m.get("acceptingOrders")
            ]
            if not open_markets:
                continue
            found[e.get("id")] = e

    events = list(found.values())
    # id 越大通常越新，把新市场排前面
    events.sort(key=lambda e: int(e.get("id") or 0), reverse=True)
    return events


def get_event_by_slug(slug: str) -> Optional[dict]:
    """按 slug 精确获取某个 event（避免搜索遗漏）。"""
    resp = requests.get(
        f"{POLYMARKET_GAMMA_API}/events",
        params={"slug": slug},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, list):
        return data[0] if data else None
    if isinstance(data, dict):
        events = data.get("events", [])
        return events[0] if events else (data if data.get("slug") else None)
    return None


# ── 1.2 Parse range markets from an event ───────────────────────────
# Each market is a binary question like "201-225 tweets?".
# We extract the numeric range, YES/NO prices, and token IDs for trading.

def get_event_markets(event: dict) -> list:
    markets = event.get("markets", [])
    parsed = []

    for m in markets:
        if m.get("closed") or not m.get("acceptingOrders"):
            continue

        question = m.get("question", "")
        range_info = _parse_range_from_question(question)
        if not range_info:
            continue

        outcomes = json.loads(m.get("outcomes", "[]"))
        prices = json.loads(m.get("outcomePrices", "[]"))
        token_ids = json.loads(m.get("clobTokenIds", "[]"))

        yes_price = float(prices[0]) if len(prices) > 0 else None
        no_price = float(prices[1]) if len(prices) > 1 else None

        parsed.append({
            "condition_id": m.get("conditionId"),
            "question": question,
            "range_low": range_info[0],
            "range_high": range_info[1],
            "yes_price": yes_price,
            "no_price": no_price,
            "yes_token_id": token_ids[0] if len(token_ids) > 0 else None,
            "no_token_id": token_ids[1] if len(token_ids) > 1 else None,
            "volume": m.get("volumeNum", 0),
            "liquidity": m.get("liquidityNum", 0),
            "best_bid": m.get("bestBid"),
            "best_ask": m.get("bestAsk"),
            "spread": m.get("spread"),
            "slug": m.get("slug", ""),
        })

    parsed.sort(key=lambda x: x["range_low"])
    return parsed


# ── 1.3 Regex parser for market questions ───────────────────────────
# Polymarket phrases questions differently:
#   "201-225 tweets"   → (201, 225)
#   "300+ tweets"      → (300, 9999)
#   "fewer than 100"   → (0, 99)

def _parse_range_from_question(question: str) -> Optional[tuple]:
    q = question.lower()

    m = re.search(r"(\d+)\s*[-–]\s*(\d+)", q)
    if m:
        return int(m.group(1)), int(m.group(2))

    m = re.search(r"(\d+)\s*\+", q)
    if m:
        return int(m.group(1)), 9999

    m = re.search(r"fewer\s+than\s+(\d+)", q)
    if m:
        return 0, int(m.group(1)) - 1

    m = re.search(r"less\s+than\s+(\d+)", q)
    if m:
        return 0, int(m.group(1)) - 1

    return None


# ── 1.4 Orderbook and price history ─────────────────────────────────
# CLOB API provides order depth and candles.
# Useful for assessing liquidity before entering a position.

def get_orderbook(token_id: str) -> dict:
    resp = requests.get(
        f"{POLYMARKET_CLOB_API}/book",
        params={"token_id": token_id},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def get_price_history(token_id: str, fidelity: int = 60) -> list:
    resp = requests.get(
        f"{POLYMARKET_CLOB_API}/prices-history",
        params={"market": token_id, "fidelity": fidelity},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json().get("history", [])


# ── 1.5 Pretty-print markets table ──────────────────────────────────
# Displays all ranges for the event: YES/NO price, spread, volume.

def print_markets_table(event: dict):
    markets = get_event_markets(event)
    if not markets:
        print("No active range markets found.")
        return

    print(f"\n{'='*70}")
    print(f"  {event.get('title', 'Unknown Event')}")
    print(f"  Volume: ${event.get('volume', 0):,.0f}")
    print(f"{'='*70}")
    print(f"  {'Range':<15} {'YES c':<10} {'NO c':<10} {'Spread':<10} {'Volume $':<12}")
    print(f"  {'-'*57}")

    for m in markets:
        rng = f"{m['range_low']}-{m['range_high']}" if m["range_high"] < 9999 else f"{m['range_low']}+"
        yes_c = f"{m['yes_price']*100:.1f}" if m["yes_price"] else "—"
        no_c = f"{m['no_price']*100:.1f}" if m["no_price"] else "—"
        spread = f"{m['spread']:.3f}" if m["spread"] else "—"
        vol = f"${m['volume']:,.0f}"
        print(f"  {rng:<15} {yes_c:<10} {no_c:<10} {spread:<10} {vol:<12}")


# ── 1.6 Run: python polymarket_client.py ─────────────────────────────

if __name__ == "__main__":
    events = search_tweet_markets()
    if not events:
        print("No active Elon Musk tweet markets found.")
    else:
        for ev in events[:3]:
            print_markets_table(ev)
