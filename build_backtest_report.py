#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 data/backtest_results.json，生成自包含回测报告 data/backtest.html（纯内联，无外部依赖）。"""
import html
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
R = json.load(open(DATA / "backtest_results.json", encoding="utf-8"))

CFG = R["config"]
DATA_D = R["data"]
CAL = R["calibration"]
SNAP = R["snapshots"]
HARV = R["harvest"]
EXAMPLES = R.get("harvest_examples", [])
EVENTS = R.get("events", [])
DEFAULT_V = CFG["default_variant"]
HORIZONS = [str(h) for h in CFG["snap_horizons"]]


def esc(x):
    return html.escape(str(x))


def pct(x):
    return "—" if x is None else f"{x*100:.2f}%"


def num(x, d=2):
    return "—" if x is None else f"{x:,.{d}f}"


def table(headers, rows, align_right=None):
    align_right = align_right or set(range(len(headers)))
    out = ["<table><thead><tr>"]
    for i, h in enumerate(headers):
        cls = ' class="num"' if i in align_right else ""
        out.append(f"<th{cls}>{esc(h)}</th>")
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>")
        for i, c in enumerate(row):
            cls = ' class="num"' if i in align_right else ""
            out.append(f"<td{cls}>{c}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def bar(v, vmax, color="#2563eb"):
    if v is None or vmax <= 0:
        return ""
    w = max(0.0, min(100.0, abs(v) / vmax * 100))
    return (f'<span class="bar-track"><span class="bar-fill" '
            f'style="width:{w:.1f}%;background:{color}"></span></span>')


# ── KPI ───────────────────────────────────────────────────────────────
cal_comp = CAL["competitive_0.05_0.95"][DEFAULT_V]
cal_all = CAL["overall"][DEFAULT_V]
snap24 = SNAP.get(DEFAULT_V, {}).get("24") or {}
harv24 = HARV.get("24") or {}

kpis = [
    ("blue", "回测市场", f'{DATA_D["events_used"]}', "已结算 · 推文覆盖完整"),
    ("violet", "区间观测", f'{DATA_D["range_observations"]:,}', f'小时价格点 {DATA_D["price_points"]:,}'),
    ("blue", "Brier 模型", f'{cal_all.get("brier_model", 0):.4f}', f'竞合区 {cal_comp.get("brier_model", 0):.4f}'),
    ("violet", "Brier 市场", f'{cal_all.get("brier_market", 0):.4f}', f'竞合区 {cal_comp.get("brier_market", 0):.4f}'),
    ("amber", "T-24h 策略 ROI", pct(snap24.get("roi")) if snap24.get("signals") else "—",
     f'信号 {snap24.get("signals", 0)} · 胜率 {pct(snap24.get("win_rate"))}'),
    ("green", "T-24h 死区间", f'{harv24.get("dead_price_gt_1c", 0)}/{harv24.get("dead_ranges", 0)}',
     f'YES 价 >1分，均 {harv24.get("dead_mean_price_gt0", 0):.3f}'),
]
kpi_html = "".join(
    f'<div class="card kpi {cls}"><div class="label">{esc(l)}</div>'
    f'<div class="value">{v}</div><div class="foot">{esc(f)}</div></div>'
    for cls, l, v, f in kpis)

# ── 1. 校准 ───────────────────────────────────────────────────────────
var_rows = []
for v in CFG["variants"]:
    a = CAL["overall"][v]
    c = CAL["competitive_0.05_0.95"][v]
    if not a.get("n"):
        continue
    var_rows.append([
        f'<b>{esc(v)}</b>' + (' <span class="tag live">默认</span>' if v == DEFAULT_V else ""),
        f'{a["n"]:,}',
        f'{a["brier_model"]:.4f}', f'{a["brier_market"]:.4f}',
        f'{a["logloss_model"]:.4f}', f'{a["logloss_market"]:.4f}',
        f'{c["brier_model"]:.4f}', f'{c["brier_market"]:.4f}',
        f'{a["mean_abs_diff"]:.4f}',
    ])
var_table = table(
    ["模型变体", "观测数", "Brier 模型", "Brier 市场", "LogLoss 模型", "LogLoss 市场",
     "竞合 Brier 模型", "竞合 Brier 市场", "|模型-市场| 均值"], var_rows)

r_labels = CFG["r_buckets"]
byr_rows = []
max_b = max([CAL["by_R"][DEFAULT_V].get(l, {}).get("brier_market", 0) for l in r_labels] + [1e-9])
for l in r_labels:
    d = CAL["by_R"][DEFAULT_V].get(l, {})
    if not d.get("n"):
        continue
    byr_rows.append([
        esc(l), f'{d["n"]:,}',
        f'{d["brier_model"]:.4f} ' + bar(d["brier_model"], max_b, "#2563eb"),
        f'{d["brier_market"]:.4f} ' + bar(d["brier_market"], max_b, "#94a3b8"),
        f'{d["logloss_model"]:.4f}', f'{d["logloss_market"]:.4f}',
        f'{d["mean_abs_diff"]:.4f}',
    ])
byr_table = table(["剩余时间", "观测数", f"Brier 模型（{esc(DEFAULT_V)}）", "Brier 市场",
                   "LL 模型", "LL 市场", "|差|均值"], byr_rows)

pb_rows = []
for row in CAL["by_price_bucket"][DEFAULT_V]:
    if not row.get("n"):
        continue
    pb_rows.append([
        esc(row["bucket"]), f'{row["n"]:,}',
        f'{row["mean_model"]:.3f}', f'{row["mean_market"]:.3f}', f'{row["win_rate"]:.3f}',
        f'{row["brier_model"]:.4f}', f'{row["brier_market"]:.4f}',
    ])
pb_table = table(["市场价区间", "n", "模型均值", "市场均值", "实际胜率", "Brier 模型", "Brier 市场"], pb_rows)

# ── 2. 快照交易 ────────────────────────────────────────────────────────
snap_rows = []
for h in HORIZONS:
    s = SNAP.get(DEFAULT_V, {}).get(h)
    if not s:
        snap_rows.append([f"T-{h}h", "无数据"] + ["—"] * 8)
        continue
    if not s.get("signals"):
        snap_rows.append([f"T-{h}h", f'{s.get("obs", 0)}', "0"] + ["—"] * 7)
        continue
    roi = s.get("roi") or 0
    roi_cls = "up" if roi > 0 else ("down" if roi < 0 else "")
    snap_rows.append([
        f"T-{h}h", f'{s.get("obs", 0):,}', f'{s["signals"]}',
        f'{s.get("signals_yes", 0)}/{s.get("signals_no", 0)}',
        pct(s.get("win_rate")),
        f'{s["pnl_per_share"]:+.2f}',
        f'<span class="{roi_cls}">{pct(roi)}</span>',
        f'{s.get("events_traded", 0)} · {pct(s.get("event_win_rate"))}',
        num(s.get("avg_return_per_signal") and s["avg_return_per_signal"] * 100, 2) + "%",
    ])
snap_table = table(
    ["快照时点", "观测数", "信号数", "YES/NO", "单信号胜率", "总PnL/股", "ROI(成本)",
     "事件数 · 事件胜率", "单信号均回报"], snap_rows)

# 敏感性：T-24 网格
grid_rows = []
s24 = SNAP.get(DEFAULT_V, {}).get("24") or {}
for g in s24.get("grid", []):
    if g["signals"] < 5:
        continue
    roi = g["roi"] or 0
    cls = "up" if roi > 0 else "down"
    grid_rows.append([
        f'{g["edge_min"]:.2f}', f'{g["cost"]:.3f}',
        f'{g["signals"]}', pct(g["win_rate"]),
        f'{g["pnl"]:+.2f}', f'<span class="{cls}">{pct(roi)}</span>',
    ])
grid_table = table(["edge_min", "cost/股", "信号数", "胜率", "PnL/股", "ROI"], grid_rows)

# ── 3. 末段收割 ────────────────────────────────────────────────────────
harv_rows = []
for h in HORIZONS:
    x = HARV.get(h)
    if not x:
        continue
    harv_rows.append([
        f"T-{h}h", f'{x["dead_ranges"]}', f'{x["dead_with_price"]}', f'{x["dead_price_gt_1c"]}',
        f'{x["dead_mean_price_gt0"]:.3f}', f'{x["dead_max_price"]:.3f}',
        f'{x["dead_profit_if_buy_no_per_share"]:+.2f}',
        f'{x["locked_win_ranges"]}', f'{x["events_with_opportunity"]}',
    ])
harv_table = table(
    ["快照时点", "死区间数", "仍有报价", "价>1分", "均价", "最高价", "买NO利润/股", "锁胜区间", "有机会事件"], harv_rows)

ex_rows = []
for x in EXAMPLES:
    ex_rows.append([
        f'T-{x["horizon"]}h', esc(x["title"]), f'{x["low"]}-{x["high"]}', f'{x["c"]}',
        f'{x["p"]:.4f}', f'{x["profit_no"]:.4f}', f'{x["R_h"]}h',
    ])
ex_table = table(["时点", "市场", "区间", "当时计数", "YES 价", "买NO每股利润", "剩余"], ex_rows) if ex_rows else "<p class='hint'>暂无</p>"

# ── 4. 事件明细 ────────────────────────────────────────────────────────
ev_rows = []
for e in EVENTS:
    hit = e["winner_hit"]
    tag = '<span class="tag ok">命中</span>' if hit else '<span class="tag no">偏离</span>'
    ev_rows.append([
        esc(e["start"][:10]), esc(e["end"][:10]), f'{e["days"]}d',
        esc(e["title"]),
        f'{e["final_count"]}', f'{e["winner_low"]}-{e["winner_high"]}', tag,
        f'{e["ranges"]}', f'{e["price_ts"]}',
    ])
ev_table = table(["起点", "终点", "天数", "市场", "实际计数", "胜出区间", "校验", "区间数", "价格点"], ev_rows)

CSS = """
:root{--bg:#f5f6f8;--card:#fff;--border:#e5e7eb;--ink:#1f2937;--muted:#6b7280;--faint:#9ca3af;
--blue:#2563eb;--green:#16a34a;--red:#dc2626;--amber:#d97706;--violet:#7c3aed;
--shadow:0 1px 3px rgba(0,0,0,.06),0 1px 2px rgba(0,0,0,.04)}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:var(--bg);color:var(--ink);line-height:1.5;padding:32px 20px 60px;-webkit-font-smoothing:antialiased}
.wrap{max-width:1180px;margin:0 auto}
header{margin-bottom:24px}
h1{font-size:26px;font-weight:700;letter-spacing:-.02em}
.sub{color:var(--muted);font-size:13px;margin-top:6px}
.badge{display:inline-block;background:#fef3c7;color:#b45309;font-size:12px;font-weight:600;
padding:3px 10px;border-radius:20px;margin-left:10px;vertical-align:middle}
.grid{display:grid;gap:16px}
.kpis{grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;box-shadow:var(--shadow);padding:20px}
.kpi .label{font-size:12px;color:var(--muted);font-weight:500}
.kpi .value{font-size:28px;font-weight:700;margin-top:6px;letter-spacing:-.02em}
.kpi .foot{font-size:11px;color:var(--faint);margin-top:4px}
.kpi.blue .value{color:var(--blue)}.kpi.green .value{color:var(--green)}
.kpi.violet .value{color:var(--violet)}.kpi.amber .value{color:var(--amber)}
.panel{margin-bottom:20px}
.panel h2{font-size:16px;font-weight:650;margin-bottom:4px}
.hint{font-size:12px;color:var(--muted);margin-bottom:14px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;
letter-spacing:.03em;padding:8px 10px;border-bottom:1px solid var(--border);white-space:nowrap}
td{padding:7px 10px;border-bottom:1px solid #f0f1f3;vertical-align:middle}
tr:last-child td{border-bottom:none}
.num{text-align:right;font-variant-numeric:tabular-nums}
.tag{font-size:10px;font-weight:600;padding:2px 8px;border-radius:12px;white-space:nowrap}
.tag.ok{background:#dcfce7;color:#16a34a}.tag.no{background:#fee2e2;color:#dc2626}
.tag.live{background:#dbeafe;color:#2563eb}
.callout{background:linear-gradient(135deg,#eff6ff,#f5f3ff);border:1px solid #dbeafe;border-radius:12px;
padding:16px 20px;margin-bottom:20px;font-size:13px;color:#3730a3;line-height:1.7}
.callout b{color:var(--blue)}
.caveat{font-size:12px;color:#4b5563;line-height:1.8}
.caveat li{margin-left:18px}
.bar-track{display:inline-block;width:70px;height:7px;background:#f0f1f3;border-radius:5px;vertical-align:middle;overflow:hidden}
.bar-fill{display:block;height:100%;border-radius:5px}
.up{color:var(--red);font-weight:650}.down{color:var(--green);font-weight:650}
.pill{display:inline-block;font-size:11px;padding:1px 8px;border-radius:10px;background:#f3f4f6;color:#374151;margin-right:4px}
@media(max-width:760px){.kpis{grid-template-columns:repeat(2,1fr)}h1{font-size:20px}}
"""

HTML_DOC = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Musk Tweet Tracker — 策略回测报告</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<header>
  <h1>Musk Tweet Tracker <span class="badge">策略回测</span></h1>
  <div class="sub">生成于 {esc(R["generated_at"])} · 推文 {DATA_D["posts"]:,} 条（{esc(DATA_D["posts_from"][:10])} ~ {esc(DATA_D["posts_to"][:10])}）
  · 已结算市场 {DATA_D["events_used"]} 个 · 价格点 {DATA_D["price_points"]:,} 个（1 小时桶）</div>
</header>

<div class="callout">
  <b>怎么读这份报告：</b>用「只看过去推文」的计数模型，在已结算的 {DATA_D["events_used"]} 个市场上逐小时估计各区间概率，
  对比同一时刻 Polymarket 的实际价格。A 部分看哪个概率更接近真实结果（Brier/LogLoss 越低越好）；
  B 部分模拟「模型与市场出现偏差时按偏差方向买入，持有到结算」的收益（已扣每股 cost）；
  C 部分找「计数已越过区间上限（必输）但 YES 仍有报价」这类近乎无风险的末段机会。
</div>

<section class="grid kpis">{kpi_html}</section>

<section class="card panel">
  <h2>A. 概率校准 · 模型 vs 市场</h2>
  <div class="hint">全部小时内观测（含盘前）；竞合区指市场价 0.05~0.95 的区间——极端价区间对总分影响大，竞合区更能看出真实差异</div>
  {var_table}
</section>

<section class="card panel">
  <h2>A2. 按剩余时间分层（{esc(DEFAULT_V)}）</h2>
  <div class="hint">Brier 越低越好；柱长按市场 Brier 归一</div>
  {byr_table}
</section>

<section class="card panel">
  <h2>A3. 按市场价分层（{esc(DEFAULT_V)}）</h2>
  <div class="hint">检查模型在不同价位是否系统性高估/低估</div>
  {pb_table}
</section>

<section class="card panel">
  <h2>B. 快照交易回测（{esc(DEFAULT_V)}，edge &gt; {CFG["edge_min_default"]:.2f}，cost={CFG["cost_default"]:.2f}/股）</h2>
  <div class="hint">每个时点对每个区间只判断一次：模型概率 − 市场价 &gt; threshold 买 YES，反向买 NO，持有到结算。<span class="up">红=正收益</span> / <span class="down">绿=负收益</span></div>
  {snap_table}
</section>

<section class="card panel">
  <h2>B2. 参数敏感性（T-24h）</h2>
  <div class="hint">edge_min = 触发阈值（概率差）；cost = 每股额外成本（近似半个价差+滑点）</div>
  {grid_table if grid_rows else "<p class='hint'>无足够信号</p>"}
</section>

<section class="card panel">
  <h2>C. 末段「已锁定」收割机会</h2>
  <div class="hint">死区间 = 当时计数已经 &gt; 区间上限（数学上不可能赢），但 YES 仍有报价 → 买 NO 扣 1 分成本后的利润；
  锁胜区间 = 计数已在区间内且历史最大剩余增量也不足以冲出上限</div>
  {harv_table}
</section>

<section class="card panel">
  <h2>C2. 死区间高估案例（按剩余价排序）</h2>
  <div class="hint">当时这些区间已经必输，市场仍给了正价格——越晚越接近无风险</div>
  {ex_table}
</section>

<section class="card panel">
  <h2>D. 回测事件明细</h2>
  <div class="hint">仅包含推文数据完整覆盖（起点 ≥ 2025-11-01）且已结算的窗口</div>
  {ev_table}
</section>

<section class="card panel">
  <h2>方法与口径说明</h2>
  <div class="caveat"><ul>
    <li><b>窗口对齐</b>：Polymarket API 的 startDate 是市场创建时间、不是计数起点；窗口长度 N 从 question 的「from Mon D to Mon D」解析，再用可靠的 end_date 反推 start = end − N 天。</li>
    <li><b>模型</b>：只用时刻 t 之前的推文。小时级 UTC 时段 profile（过去 180 天）× 小时速率 r_eff = r_long × (r_7d / r_long)^alpha；剩余 R 小时的增量分布取历史同一时段锚点（t − k·24h）的 R 小时窗口计数，按预测均值缩放；最终总数 = 已观察计数 c + 缩放增量。alpha=0.5 为均值回归半衰，alpha=1 纯追最近 7 天，alpha=0 恒定用 90 天均值。</li>
    <li><b>价格</b>：data-api.polymarket.com/v2/prices-history 的 1 小时桶价格（近似最后成交/中间价）；结算后的点（resolution_seconds=0）已剔除。</li>
    <li><b>交易成本假设</b>：快照回测按每股固定 cost 计（默认 1 分），买 YES 成本 = 市价 + cost，买 NO 成本 = (1 − 市价) + cost；未模拟盘口深度、滑点与成交概率，实际可执行性需用实时盘口再验证。</li>
    <li><b>Brier / LogLoss</b>：对每条 (事件, 时刻, 区间) 观测计算，市场与模型同一批观测对比；概率裁剪到 [0.0001, 0.9999] 防 log(0)。</li>
    <li><b>C 部分</b>：死区间判定 c(t) &gt; range_high 是精确的（计数单调不减）；锁胜用历史 R 小时最大计数×1.1+1 作为剩余增量上界，属统计置信而非数学必然。</li>
  </ul></div>
</section>

</div></body></html>
"""

out = DATA / "backtest.html"
out.write_text(HTML_DOC, encoding="utf-8")
print(f"已生成 {out} ({len(HTML_DOC):,} chars)")
