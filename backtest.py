#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略回测：推文计数模型 vs Polymarket 价格。

数据：
  data/xtracker_posts.json           全量推文时间戳（2025-11-01 起）
  data/polymarket_resolutions.csv    已结算市场（胜出区间 + end_date）
  data/price_history_settled.jsonl   已结算市场各区间的小时级价格序列
                                     （由 collect_settled_prices.py 采集）

模型（严格 walk-forward，只用时刻 t 之前已知的信息）：
  1. 强度：小时级 UTC 时段 profile w[h]（过去 180 天）
     × 小时速率 r_eff = r_long * (r_7d / r_long)^alpha   （alpha 控制均值回归/追涨程度）
  2. 剩余推文分布：从历史同一时段锚点（t - k*24h）取长度为 R 的窗口计数 X_k，
     按 预测均值 mu / 历史均值 缩放 → 最终总数 = 已观察计数 c + X_k * scale
  3. 区间概率 P(range) = 缩放后样本落在区间内的比例
  未依赖任何未来数据（bootstrap 锚点窗口完全在 t 之前，且只取 t 前的推文）。

评估：
  A. 概率校准：Brier / LogLoss（模型 vs 市场），分剩余时间桶、分价格桶
  B. 快照交易回测：T-96h / 72h / 48h / 24h / 12h / 6h / 3h / 1h 各时点
     按 |model - market| > edge_min 方向买入 YES/NO，持有到结算，扣 cost/股
  C. 末段"已锁定"收割：
     - 死区间：c > range_high（数学上已不可能赢），但 YES 价格仍 > 0 时买 NO
     - 锁胜区间：c 已在区间内且 c + 历史最大剩余增量 <= range_high 时买 YES

输出：data/backtest_results.json + 终端摘要
用法：.venv/bin/python backtest.py
"""
import bisect
import csv
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from statistics import NormalDist

import numpy as np

from market_parse import parse_dt, window_bounds

ROOT = Path(__file__).parent
DATA = ROOT / "data"

DAY = 86400.0
HOUR = 3600.0
ALPHAS = {"blend0.5": 0.5, "recent1.0": 1.0, "long0.0": 0.0}
DEFAULT_VARIANT = "blend0.5"
SNAP_HORIZONS = [96, 72, 48, 24, 12, 6, 3, 1]   # 距结算多少小时（快照时点）
R_BUCKETS = [(0, 3), (3, 6), (6, 12), (12, 24), (24, 48), (48, 72), (72, 1e9)]
PRICE_BUCKETS = [0, 0.02, 0.05, 0.10, 0.20, 0.35, 0.50, 0.65, 0.80, 0.90, 0.95, 0.98, 1.0]


def r_bucket_label(R_hours):
    for lo, hi in R_BUCKETS:
        if lo <= R_hours < hi:
            return f"{int(lo)}-{int(min(hi, 96))}h" if hi < 1e8 else f"{int(lo)}h+"
    return "?"


def p_bucket_idx(p):
    for i in range(len(PRICE_BUCKETS) - 1):
        if PRICE_BUCKETS[i] <= p < PRICE_BUCKETS[i + 1]:
            return i
    return len(PRICE_BUCKETS) - 2


# ──────────────────────────────────────────────────────────────────────
# 模型
# ──────────────────────────────────────────────────────────────────────
class CountModel:
    def __init__(self, post_ts, profile_days=180, lookback_days=90, min_anchors=25):
        self.posts = post_ts
        self.T0 = float(post_ts[0])
        self.profile_days = profile_days
        self.lookback_days = lookback_days
        self.min_anchors = min_anchors
        self._norm = NormalDist()

    def _profile(self, t, hi):
        lo = int(np.searchsorted(self.posts, t - self.profile_days * DAY, "left"))
        seg = self.posts[lo:hi]
        if len(seg) == 0:
            return np.ones(24)
        hrs = ((seg % DAY) // HOUR).astype(int)
        cnt = np.bincount(hrs, minlength=24).astype(float)
        return 24.0 * (cnt + 1.0) / (len(seg) + 24.0)

    def _rates(self, t, hi):
        i7 = int(np.searchsorted(self.posts, t - 7 * DAY, "left"))
        r7 = max(hi - i7, 0) / 168.0
        span = min(self.lookback_days * DAY, t - self.T0)
        span = max(span, DAY)
        iL = int(np.searchsorted(self.posts, t - span, "left"))
        rL = max(hi - iL, 0) / (span / HOUR)
        return max(r7, 1e-4), max(rL, 1e-4)

    def _daily_overdisp(self, t, hi):
        lo = int(np.searchsorted(self.posts, t - self.profile_days * DAY, "left"))
        seg = self.posts[lo:hi]
        if len(seg) < 10:
            return 4.0
        day = (seg // DAY).astype(int)
        cnt = np.bincount(day - day.min()).astype(float)
        if len(cnt) < 7:
            return 4.0
        m = cnt.mean()
        v = cnt.var(ddof=1)
        return float(max(1.0, v / max(m, 1e-6)))

    def _anchors(self, t, E):
        R = E - t
        if R <= 0:
            return None
        kmin = int(math.ceil(R / DAY))
        kmax = int((t - self.T0) // DAY)
        if kmax < kmin:
            return None
        ks = np.arange(kmin, kmax + 1)
        a = t - ks * DAY
        lo = np.searchsorted(self.posts, a, "left")
        hi = np.searchsorted(self.posts, a + R, "left")
        return (hi - lo).astype(float), R

    def _future_wsum(self, t, E, w):
        sec_start, sec_end = t / HOUR, E / HOUR
        h0, h1 = int(math.floor(sec_start)), int(math.ceil(sec_end))
        hs = np.arange(h0, h1)
        overlap = np.minimum(hs + 1, sec_end) - np.maximum(hs, sec_start)
        overlap = np.clip(overlap, 0.0, 1.0)
        return float((w[hs % 24] * overlap).sum())

    def predict_all(self, t, E, c, alphas=ALPHAS):
        """返回 {name: (sorted_samples, mu, c)}。"""
        hi = int(np.searchsorted(self.posts, t, "left"))
        w = self._profile(t, hi)
        r7, rL = self._rates(t, hi)
        wsum = self._future_wsum(t, E, w)
        anch = self._anchors(t, E)
        X = None
        meanX = 0.0
        if anch is not None:
            X, _R = anch
            if len(X) >= self.min_anchors:
                meanX = float(X.mean())
            else:
                X = None

        out = {}
        for name, alpha in alphas.items():
            r_eff = rL * (r7 / rL) ** alpha
            mu = r_eff * wsum
            samples = None
            if X is not None and meanX > 1e-6:
                scale = mu / meanX
                samples = c + X * scale
            if samples is None:
                # 样本不足时的参数化回退：均值 mu，方差 = mu * overdisp
                od = self._daily_overdisp(t, hi)
                sd = math.sqrt(max(mu * od, 1e-6))
                M = 201
                z = np.array([self._norm.inv_cdf((i + 0.5) / M) for i in range(M)])
                samples = c + mu + sd * z
                samples = np.maximum(samples, c)
            samples.sort()
            out[name] = (samples, mu, c)
        return out


# ──────────────────────────────────────────────────────────────────────
# 统计累加器
# ──────────────────────────────────────────────────────────────────────
class Acc:
    __slots__ = ("n", "brier_m", "brier_k", "ll_m", "ll_k", "sum_pm", "sum_p", "sum_y", "sum_abs")

    def __init__(self):
        self.n = 0
        self.brier_m = 0.0
        self.brier_k = 0.0
        self.ll_m = 0.0
        self.ll_k = 0.0
        self.sum_pm = 0.0
        self.sum_p = 0.0
        self.sum_y = 0.0
        self.sum_abs = 0.0

    def add(self, pm, p, y):
        pm = min(max(pm, 1e-4), 1 - 1e-4)
        pk = min(max(p, 1e-4), 1 - 1e-4)
        self.n += 1
        self.brier_m += (pm - y) ** 2
        self.brier_k += (pk - y) ** 2
        self.ll_m += -(y * math.log(pm) + (1 - y) * math.log(1 - pm))
        self.ll_k += -(y * math.log(pk) + (1 - y) * math.log(1 - pk))
        self.sum_pm += pm
        self.sum_p += pk
        self.sum_y += y
        self.sum_abs += abs(pm - pk)

    def as_dict(self):
        if self.n == 0:
            return {"n": 0}
        return {
            "n": self.n,
            "brier_model": round(self.brier_m / self.n, 5),
            "brier_market": round(self.brier_k / self.n, 5),
            "logloss_model": round(self.ll_m / self.n, 5),
            "logloss_market": round(self.ll_k / self.n, 5),
            "mean_model": round(self.sum_pm / self.n, 4),
            "mean_market": round(self.sum_p / self.n, 4),
            "win_rate": round(self.sum_y / self.n, 4),
            "mean_abs_diff": round(self.sum_abs / self.n, 4),
        }


# ──────────────────────────────────────────────────────────────────────
# 数据加载
# ──────────────────────────────────────────────────────────────────────
def load_posts():
    with open(DATA / "xtracker_posts.json", encoding="utf-8") as fh:
        posts = json.load(fh)
    ts = []
    for p in posts:
        dt = parse_dt(p.get("createdAt"))
        if dt:
            ts.append(dt.timestamp())
    ts.sort()
    return np.array(ts, dtype=float)


def load_events(posts):
    T0 = float(posts[0])
    with open(DATA / "polymarket_resolutions.csv", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    events, skipped = [], {"no_window": 0, "before_data": 0, "bad_range": 0}
    seen = set()
    for r in rows:
        slug = r.get("slug", "")
        if slug in seen:
            continue
        seen.add(slug)
        bound = window_bounds(r.get("question", ""), r.get("end_date", ""))
        if not bound:
            skipped["no_window"] += 1
            continue
        start_dt, end_dt, days = bound
        S, E = start_dt.timestamp(), end_dt.timestamp()
        if S < T0:
            skipped["before_data"] += 1
            continue
        try:
            win_lo, win_hi = int(r["winning_low"]), int(r["winning_high"])
        except Exception:  # noqa: BLE001
            skipped["bad_range"] += 1
            continue
        events.append({
            "event_id": r.get("event_id", ""),
            "slug": slug,
            "title": r.get("event_title", ""),
            "question": r.get("question", ""),
            "start": S,
            "end": E,
            "days": days,
            "winner_low": win_lo,
            "winner_high": win_hi,
        })
    events.sort(key=lambda e: e["end"])
    return events, skipped


def load_settled_prices(events):
    """按 slug 挂载价格序列到事件。"""
    by_slug = defaultdict(list)
    path = DATA / "price_history_settled.jsonl"
    if not path.exists():
        return by_slug, 0, 0
    records = points = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            records += 1
            hist = rec.get("history") or []
            if not hist:
                continue
            by_slug[rec.get("event_slug", "")].append(rec)
            points += len(hist)
    return by_slug, records, points


# ──────────────────────────────────────────────────────────────────────
# 交易模拟
# ──────────────────────────────────────────────────────────────────────
def simulate_trades(obs, edge_min, cost):
    """obs: list of dict(ev, horizon, low, high, p, pm, y, variant)。
    返回聚合指标（信号级 + 事件级）。"""
    sig_n = sig_yes = sig_no = wins = 0
    pnl = cost_sum = 0.0
    rets = []
    ev_pnl = defaultdict(float)
    ev_cost = defaultdict(float)
    for o in obs:
        p, pm, y = o["p"], o["pm"], o["y"]
        edge = pm - p
        if edge > edge_min and p + cost < 1.0:
            cpx = p + cost
            payoff = y
            profit = payoff - cpx
            side = "YES"
            sig_yes += 1
        elif -edge > edge_min and (1 - p) + cost < 1.0:
            cpx = (1 - p) + cost
            payoff = 1 - y
            profit = payoff - cpx
            side = "NO"
            sig_no += 1
        else:
            continue
        sig_n += 1
        wins += int(profit > 0)
        pnl += profit
        cost_sum += cpx
        rets.append(profit / cpx)
        key = (o["ev"], o["horizon"])
        ev_pnl[key] += profit
        ev_cost[key] += cpx
    if sig_n == 0:
        return {"signals": 0}
    ev_vals = [ev_pnl[k] for k in ev_pnl]
    ev_rois = [ev_pnl[k] / ev_cost[k] for k in ev_pnl if ev_cost[k] > 0]
    return {
        "signals": sig_n,
        "signals_yes": sig_yes,
        "signals_no": sig_no,
        "win_rate": round(wins / sig_n, 4),
        "pnl_per_share": round(pnl, 3),
        "cost_total": round(cost_sum, 2),
        "roi": round(pnl / cost_sum, 4) if cost_sum else None,
        "avg_return_per_signal": round(sum(rets) / len(rets), 4),
        "events_traded": len(ev_vals),
        "event_win_rate": round(sum(1 for v in ev_vals if v > 0) / len(ev_vals), 4),
        "avg_event_pnl": round(sum(ev_vals) / len(ev_vals), 3),
        "event_roi_median": round(float(np.median(ev_rois)), 4) if ev_rois else None,
    }


def main():
    posts = load_posts()
    print(f"推文 {len(posts)} 条 | {datetime.fromtimestamp(posts[0], timezone.utc):%Y-%m-%d} "
          f"~ {datetime.fromtimestamp(posts[-1], timezone.utc):%Y-%m-%d}")

    events, skipped = load_events(posts)
    price_map, rec_cnt, pt_cnt = load_settled_prices(events)
    print(f"可用已结算窗口 {len(events)} 个（跳过: {skipped}）| 价格记录 {rec_cnt} 条 / {pt_cnt} 点")

    if rec_cnt == 0:
        print("\n尚未采集已结算市场价格历史。请先在终端运行：")
        print("    .venv/bin/python collect_settled_prices.py")
        print("采完后再运行 backtest.py。")
        return

    model = CountModel(posts)

    def count_between(a, b):
        # 与 build_dashboard_data 一致：[a, b] 双闭；t 在窗口起点之前时计数为 0
        if b < a:
            return 0
        i = int(np.searchsorted(posts, a, "left"))
        j = int(np.searchsorted(posts, b, "right"))
        return max(0, j - i)

    # 校准累加器
    cal_all = {v: Acc() for v in ALPHAS}
    cal_comp = {v: Acc() for v in ALPHAS}
    cal_R = {v: defaultdict(Acc) for v in ALPHAS}
    cal_pb = {v: [Acc() for _ in range(len(PRICE_BUCKETS) - 1)] for v in ALPHAS}
    cal_pb_mkt = [Acc() for _ in range(len(PRICE_BUCKETS) - 1)]

    snap_obs = []         # 快照观测（做交易模拟）
    harvest = defaultdict(list)   # horizon -> 机会列表
    ev_report = []
    n_ev_used = 0
    total_obs = 0

    for ev in events:
        recs = price_map.get(ev["slug"]) or []
        if not recs:
            continue
        S, E = ev["start"], ev["end"]
        ranges = []
        for rec in recs:
            lo, hi = rec.get("range_low"), rec.get("range_high")
            if lo is None or hi is None:
                continue
            pts = {}
            for pt in rec.get("history") or []:
                ts = pt.get("timestamp")
                pr = pt.get("price")
                if ts is None or pr is None:
                    continue
                ts = float(ts)
                if ts >= E:            # 结算后价格(1.0/0.0)不算
                    continue
                if pt.get("resolution_seconds") == 0:
                    continue
                if 0.0 <= pr <= 1.0:
                    pts[ts] = float(pr)
            if not pts:
                continue
            y = 1 if (lo <= ev["winner_low"] <= hi) else 0
            ranges.append({"low": lo, "high": hi, "y": y, "pts": pts, "question": rec.get("question", "")})
        if len(ranges) < 3:
            continue
        n_ev_used += 1

        union_ts = sorted({ts for r in ranges for ts in r["pts"]})
        snap_targets = {H: E - H * HOUR for H in SNAP_HORIZONS}
        snap_at = {}   # ts -> [horizons]
        for H, tgt in snap_targets.items():
            best = min(union_ts, key=lambda x: abs(x - tgt))
            if abs(best - tgt) <= 5400:      # ±1.5h 容差
                snap_at.setdefault(best, []).append(H)

        ev_t0 = ev["start"]
        final_count = count_between(S, E)
        for t in union_ts:
            R = E - t
            if R <= 0:
                continue
            c = count_between(S, t)
            avail = [(i, r["pts"][t]) for i, r in enumerate(ranges) if t in r["pts"]]
            if not avail:
                continue
            R_h = R / HOUR
            rb_lbl = r_bucket_label(R_h)
            preds = model.predict_all(t, E, c)

            pm_map = {}
            for v in ALPHAS:
                s, mu, cc = preds[v]
                n_s = len(s)
                pm_map[v] = {}
                for i, p in avail:
                    r = ranges[i]
                    cnt = int(np.searchsorted(s, r["high"], "right") -
                              np.searchsorted(s, r["low"], "left"))
                    pm = cnt / n_s
                    pm_map[v][i] = pm
                    y = r["y"]
                    cal_all[v].add(pm, p, y)
                    cal_R[v][rb_lbl].add(pm, p, y)
                    cal_pb[v][p_bucket_idx(p)].add(pm, p, y)
                    if 0.05 <= p <= 0.95:
                        cal_comp[v].add(pm, p, y)
                    if v == DEFAULT_VARIANT:
                        cal_pb_mkt[p_bucket_idx(p)].add(pm, p, y)
                    total_obs += 1

            if t in snap_at:
                for H in snap_at[t]:
                    for i, p in avail:
                        r = ranges[i]
                        snap_obs.append({
                            "ev": ev["slug"], "horizon": H, "low": r["low"], "high": r["high"],
                            "p": p, "y": r["y"], "c": c, "R_h": R_h, "t": t,
                            "pm": {v: pm_map[v][i] for v in ALPHAS},
                        })
                    # 末段锁定收割机会
                    for i, p in avail:
                        r = ranges[i]
                        dead = c > r["high"]
                        locked = False
                        max_add = None
                        if dead:
                            locked = False
                        elif r["low"] <= c <= r["high"]:
                            anch = model._anchors(t, E)
                            if anch is not None and len(anch[0]) >= 20:
                                max_add = float(anch[0].max()) * 1.1 + 1.0
                            else:
                                od = model._daily_overdisp(t, int(np.searchsorted(posts, t, "left")))
                                mu_x = max(1.0, (R / HOUR) * 1.5)
                                max_add = mu_x + 4 * math.sqrt(mu_x * od) + 2
                            if c + max_add <= r["high"]:
                                locked = True
                        if dead and p > 0.0:
                            harvest[H].append({
                                "slug": ev["slug"], "title": ev["title"], "t": t, "R_h": round(R_h, 1),
                                "c": c, "low": r["low"], "high": r["high"], "p": p,
                                "kind": "dead", "y": r["y"],
                                "profit_no": round(p, 4),
                            })
                        elif locked and p < 1.0:
                            harvest[H].append({
                                "slug": ev["slug"], "title": ev["title"], "t": t, "R_h": round(R_h, 1),
                                "c": c, "low": r["low"], "high": r["high"], "p": p,
                                "kind": "locked_win", "y": r["y"],
                                "profit_yes": round(1.0 - p, 4),
                            })

        ev_report.append({
            "slug": ev["slug"], "title": ev["title"], "start": datetime.fromtimestamp(S, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(E, timezone.utc).isoformat(), "days": ev["days"],
            "final_count": final_count, "winner_low": ev["winner_low"], "winner_high": ev["winner_high"],
            "winner_hit": bool(ev["winner_low"] <= final_count <= ev["winner_high"]),
            "ranges": len(ranges), "price_ts": len(union_ts),
        })

    print(f"回测事件 {n_ev_used} 个 | 区间观测 {total_obs} 条 | 快照观测 {len(snap_obs)} 条")

    # ── A. 概率校准 ───────────────────────────────────────────────
    calibration = {"overall": {}, "competitive_0.05_0.95": {}, "by_R": {}, "by_price_bucket": {}}
    for v in ALPHAS:
        calibration["overall"][v] = cal_all[v].as_dict()
        calibration["competitive_0.05_0.95"][v] = cal_comp[v].as_dict()
        calibration["by_R"][v] = {lbl: cal_R[v][lbl].as_dict() for lbl in
                                  [r_bucket_label(lo) for lo, _ in R_BUCKETS]}
    for v in ALPHAS:
        rows = []
        for i in range(len(PRICE_BUCKETS) - 1):
            d = cal_pb[v][i].as_dict()
            d["bucket"] = f"{PRICE_BUCKETS[i]:.2f}-{PRICE_BUCKETS[i+1]:.2f}"
            rows.append(d)
        calibration["by_price_bucket"][v] = rows

    # ── B. 快照交易 ───────────────────────────────────────────────
    snapshots = {}
    for v in ALPHAS:
        snapshots[v] = {}
        for H in SNAP_HORIZONS:
            sub = [{"ev": o["ev"], "horizon": H, "p": o["p"], "pm": o["pm"][v], "y": o["y"]}
                   for o in snap_obs if o["horizon"] == H]
            if not sub:
                continue
            res = simulate_trades(sub, edge_min=0.05, cost=0.01)
            res["obs"] = len(sub)
            res["avg_sum_p"] = round(sum(o["p"] for o in sub) / len(sub), 4)
            # 阈值/成本敏感性
            grid = []
            for em in (0.02, 0.05, 0.10, 0.15):
                for cst in (0.0, 0.005, 0.01, 0.02):
                    g = simulate_trades(sub, edge_min=em, cost=cst)
                    if g.get("signals"):
                        grid.append({"edge_min": em, "cost": cst, "signals": g["signals"],
                                     "roi": g["roi"], "pnl": g["pnl_per_share"],
                                     "win_rate": g["win_rate"]})
            res["grid"] = grid
            snapshots[v][str(H)] = res

    # 快照时各 horizon 的 Brier（模型 vs 市场，仅快照点）
    snap_brier = {}
    for H in SNAP_HORIZONS:
        sub = [o for o in snap_obs if o["horizon"] == H]
        if not sub:
            continue
        row = {"n": len(sub),
               "brier_market": round(sum((o["p"] - o["y"]) ** 2 for o in sub) / len(sub), 5)}
        for v in ALPHAS:
            row[f"brier_{v}"] = round(sum((o["pm"][v] - o["y"]) ** 2 for o in sub) / len(sub), 5)
        snap_brier[str(H)] = row

    # ── C. 末段锁定收割 ───────────────────────────────────────────
    harvest_summary = {}
    examples = []
    for H in SNAP_HORIZONS:
        items = harvest.get(H, [])
        dead = [x for x in items if x["kind"] == "dead"]
        lock = [x for x in items if x["kind"] == "locked_win"]
        dead_yes = [x for x in dead if x["p"] > 0.0]
        dead_trade = [x for x in dead if x["p"] > 0.01]   # 扣 1 分成本后仍有利
        lock_trade = [x for x in lock if x["p"] < 0.98]
        ev_set = {x["slug"] for x in dead_trade + lock_trade}
        harvest_summary[str(H)] = {
            "dead_ranges": len(dead),
            "dead_with_price": len(dead_yes),
            "dead_price_gt_1c": len(dead_trade),
            "dead_mean_price_gt0": round(sum(x["p"] for x in dead_yes) / len(dead_yes), 4) if dead_yes else 0,
            "dead_max_price": round(max((x["p"] for x in dead_yes), default=0), 4),
            "dead_profit_if_buy_no_per_share": round(sum(x["p"] - 0.01 for x in dead_trade), 3),
            "locked_win_ranges": len(lock),
            "locked_win_gt_2c": len(lock_trade),
            "locked_win_profit_if_buy_yes_per_share": round(sum(1 - x["p"] - 0.01 for x in lock_trade), 3),
            "events_with_opportunity": len(ev_set),
        }
        for x in sorted(dead_trade, key=lambda z: -z["p"])[:5]:
            examples.append({**x, "horizon": H})
    examples.sort(key=lambda x: (x["horizon"], -x["p"]))

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config": {
            "variants": ALPHAS, "default_variant": DEFAULT_VARIANT,
            "snap_horizons": SNAP_HORIZONS, "edge_min_default": 0.05, "cost_default": 0.01,
            "r_buckets": [r_bucket_label(lo) for lo, _ in R_BUCKETS],
            "price_buckets": PRICE_BUCKETS,
        },
        "data": {
            "posts": int(len(posts)),
            "posts_from": datetime.fromtimestamp(float(posts[0]), timezone.utc).isoformat(),
            "posts_to": datetime.fromtimestamp(float(posts[-1]), timezone.utc).isoformat(),
            "events_used": n_ev_used,
            "price_records": rec_cnt,
            "price_points": pt_cnt,
            "range_observations": total_obs,
            "snapshot_observations": len(snap_obs),
            "skipped_events": skipped,
        },
        "calibration": calibration,
        "snapshots": snapshots,
        "snap_brier": snap_brier,
        "harvest": harvest_summary,
        "harvest_examples": examples[:30],
        "events": ev_report,
    }
    out_path = DATA / "backtest_results.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1)
    print(f"结果已保存: {out_path}")

    # ── 终端摘要 ───────────────────────────────────────────────────
    print("\n== A. 概率校准（全部区间观测）==")
    print(f"{'variant':<12}{'n':>9}{'Brier模型':>11}{'Brier市场':>11}{'LL模型':>9}{'LL市场':>9}{'MAE差':>8}")
    for v in ALPHAS:
        d = calibration["overall"][v]
        print(f"{v:<12}{d['n']:>9}{d['brier_model']:>11.4f}{d['brier_market']:>11.4f}"
              f"{d['logloss_model']:>9.4f}{d['logloss_market']:>9.4f}{d['mean_abs_diff']:>8.3f}")
    print("\n竞合区（市场价 0.05~0.95）:")
    for v in ALPHAS:
        d = calibration["competitive_0.05_0.95"][v]
        print(f"  {v:<12} n={d['n']:<6} Brier 模型 {d['brier_model']:.4f} / 市场 {d['brier_market']:.4f} | "
              f"LL 模型 {d['logloss_model']:.4f} / 市场 {d['logloss_market']:.4f}")

    print(f"\n== A2. 按剩余时间（模型={DEFAULT_VARIANT}）==")
    print(f"{'R窗口':<10}{'n':>8}{'Brier模型':>11}{'Brier市场':>11}{'LL模型':>9}{'LL市场':>9}")
    for lbl in [r_bucket_label(lo) for lo, _ in R_BUCKETS]:
        d = calibration["by_R"][DEFAULT_VARIANT].get(lbl, {})
        if d.get("n"):
            print(f"{lbl:<10}{d['n']:>8}{d['brier_model']:>11.4f}{d['brier_market']:>11.4f}"
                  f"{d['logloss_model']:>9.4f}{d['logloss_market']:>9.4f}")

    print(f"\n== B. 快照交易（{DEFAULT_VARIANT}, edge>{result['config']['edge_min_default']}, cost={result['config']['cost_default']}/股）==")
    print(f"{'T-小时':<8}{'信号':>6}{'胜率':>7}{'总PnL/股':>10}{'ROI':>8}{'事件数':>7}{'事件胜率':>9}")
    for H in SNAP_HORIZONS:
        r = snapshots[DEFAULT_VARIANT].get(str(H))
        if not r or not r.get("signals"):
            print(f"T-{H:<6} (无信号或数据不足)")
            continue
        print(f"T-{H:<6}{r['signals']:>6}{r['win_rate']:>7.2%}{r['pnl_per_share']:>10.2f}{r['roi']:>8.2%}"
              f"{r['events_traded']:>7}{r['event_win_rate']:>9.2%}")

    print("\n== C. 末段已锁定收割 ==")
    print(f"{'T-小时':<8}{'死区间':>8}{'有价':>6}{'>1分':>6}{'均p':>8}{'最大p':>8}{'NO利润/股':>10}{'锁胜':>6}")
    for H in SNAP_HORIZONS:
        h = harvest_summary.get(str(H))
        if not h:
            continue
        print(f"T-{H:<6}{h['dead_ranges']:>8}{h['dead_with_price']:>6}{h['dead_price_gt_1c']:>6}"
              f"{h['dead_mean_price_gt0']:>8.3f}{h['dead_max_price']:>8.3f}"
              f"{h['dead_profit_if_buy_no_per_share']:>10.2f}{h['locked_win_ranges']:>6}")


if __name__ == "__main__":
    main()
