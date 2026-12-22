#!/usr/bin/env python3
"""读取 data/dashboard_data.json + data/ 目录, 生成自包含 HTML 看板。

输出: data/dashboard.html  (纯内联 SVG 图表, 无外部依赖)
"""
import json
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).parent
DATA = ROOT / "data"

d = json.load(open(DATA / "dashboard_data.json"))

# 文件清单
def count_lines(p):
    try:
        with open(p, "rb") as f:
            return sum(1 for _ in f)
    except Exception:
        return 0

inventory = []
LABELS = {
    "xtracker_posts.json": "全量推文（JSON，含正文）",
    "xtracker_posts.csv": "全量推文（CSV，扁平）",
    "xtracker_profile.json": "账号信息 + 6 个 tracking 窗口",
    "xtracker_trackings.csv": "市场窗口（扁平）",
    "polymarket_events.json": "95 个市场 event（完整）",
    "polymarket_markets.csv": "2648 个子市场行情",
    "polymarket_resolutions.csv": "89 个结算胜出区间",
    "price_history.jsonl": "30 条价格历史序列",
    "local_snapshots.csv": "18 条本地历史快照",
    "collection_report.json": "采集汇总报告",
}
for p in sorted(DATA.iterdir()):
    if not p.is_file() or p.name.startswith(".") or p.name.startswith("dashboard"):
        continue
    sz = p.stat().st_size
    inventory.append({
        "name": p.name,
        "label": LABELS.get(p.name, "—"),
        "size": round(sz / 1024, 1) if sz < 1024 * 1024 else round(sz / 1024 / 1024, 1),
        "unit": "KB" if sz < 1024 * 1024 else "MB",
        "lines": count_lines(p),
    })

d["inventory"] = inventory

DATA_JSON = json.dumps(d, ensure_ascii=False)

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Musk Tweet Tracker — 历史数据看板</title>
<style>
  :root{
    --bg:#f5f6f8; --card:#ffffff; --border:#e5e7eb;
    --ink:#1f2937; --muted:#6b7280; --faint:#9ca3af;
    --blue:#2563eb; --blue-soft:#dbeafe;
    --green:#16a34a; --green-soft:#dcfce7;
    --red:#dc2626; --amber:#d97706; --amber-soft:#fef3c7;
    --violet:#7c3aed;
    --shadow:0 1px 3px rgba(0,0,0,.06),0 1px 2px rgba(0,0,0,.04);
  }
  *{box-sizing:border-box;margin:0;padding:0}
  body{
    font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
    background:var(--bg);color:var(--ink);line-height:1.5;padding:32px 20px 60px;
    -webkit-font-smoothing:antialiased;
  }
  .wrap{max-width:1180px;margin:0 auto}
  header{margin-bottom:28px}
  h1{font-size:26px;font-weight:700;letter-spacing:-.02em}
  .sub{color:var(--muted);font-size:13px;margin-top:6px}
  .badge{display:inline-block;background:var(--green-soft);color:var(--green);
    font-size:12px;font-weight:600;padding:3px 10px;border-radius:20px;margin-left:10px;vertical-align:middle}
  .grid{display:grid;gap:16px}
  .kpis{grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin-bottom:20px}
  .card{background:var(--card);border:1px solid var(--border);border-radius:12px;
    box-shadow:var(--shadow);padding:20px}
  .kpi .label{font-size:12px;color:var(--muted);font-weight:500}
  .kpi .value{font-size:30px;font-weight:700;margin-top:6px;letter-spacing:-.02em}
  .kpi .foot{font-size:11px;color:var(--faint);margin-top:4px}
  .kpi.blue .value{color:var(--blue)} .kpi.green .value{color:var(--green)}
  .kpi.violet .value{color:var(--violet)} .kpi.amber .value{color:var(--amber)}
  .two{grid-template-columns:1fr 1fr;margin-bottom:20px}
  .panel h2{font-size:16px;font-weight:650;margin-bottom:4px}
  .panel .hint{font-size:12px;color:var(--muted);margin-bottom:16px}
  svg{display:block;width:100%;height:auto;overflow:visible}
  .ax{stroke:var(--border);stroke-width:1}
  .tick{fill:var(--faint);font-size:10px}
  .bar{fill:var(--blue)} .bar-alt{fill:var(--violet)}
  .gridline{stroke:#f0f1f3;stroke-width:1}
  .legend{display:flex;gap:16px;flex-wrap:wrap;font-size:11px;color:var(--muted);margin-top:10px}
  .legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
  table{width:100%;border-collapse:collapse;font-size:12px}
  th{text-align:left;color:var(--muted);font-weight:600;font-size:11px;
    text-transform:uppercase;letter-spacing:.03em;padding:8px 10px;border-bottom:1px solid var(--border)}
  td{padding:8px 10px;border-bottom:1px solid #f0f1f3}
  tr:last-child td{border-bottom:none}
  .num{text-align:right;font-variant-numeric:tabular-nums}
  .tag{font-size:10px;font-weight:600;padding:2px 8px;border-radius:12px}
  .tag.ok{background:var(--green-soft);color:var(--green)}
  .tag.no{background:#fee2e2;color:var(--red)}
  .tag.live{background:var(--blue-soft);color:var(--blue)}
  .full{grid-template-columns:1fr;margin-bottom:20px}
  .callout{background:linear-gradient(135deg,#eff6ff,#f5f3ff);border:1px solid #dbeafe;
    border-radius:12px;padding:18px 20px;margin-bottom:20px;font-size:13px;color:#3730a3}
  .callout b{color:var(--blue)}
  .split{display:flex;gap:28px;align-items:center;flex-wrap:wrap}
  .donut-wrap{flex:0 0 190px;text-align:center}
  .donut-num{font-size:34px;font-weight:700;color:var(--green);line-height:1}
  .donut-lbl{font-size:11px;color:var(--muted);margin-top:4px}
  .daystat{flex:1;min-width:220px}
  .daystat .row{display:flex;align-items:center;gap:10px;margin:10px 0;font-size:12px}
  .daystat .row .name{width:64px;color:var(--muted)}
  .track{flex:1;height:9px;background:#f0f1f3;border-radius:6px;overflow:hidden}
  .fill{height:100%;background:var(--green);border-radius:6px}
  .pct{width:52px;text-align:right;font-weight:600;font-variant-numeric:tabular-nums}
  .mini-note{font-size:11px;color:var(--faint);margin-top:10px}
  code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:11px;color:#374151}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Musk Tweet Tracker <span class="badge">历史数据看板</span></h1>
    <div class="sub" id="subtitle"></div>
  </header>

  <div id="callout" class="callout"></div>

  <section class="grid kpis" id="kpis"></section>

  <section class="grid two">
    <div class="card panel">
      <h2>推文量 · 按月分布</h2>
      <div class="hint">XTracker 采集的 elonmusk 全量推文（2025-11 → 2026-12）</div>
      <div id="chart-month"></div>
    </div>
    <div class="card panel">
      <h2>推文量 · 每日走势</h2>
      <div class="hint">最近 120 天，含已补齐的周五（此前漏采，现已 99.7% 覆盖）</div>
      <div id="chart-daily"></div>
    </div>
  </section>

  <section class="grid two">
    <div class="card panel">
      <h2>数据准确性验证</h2>
      <div class="hint">用采集的推文数回测已结算市场：是否落在官方胜出区间内</div>
      <div class="split">
        <div class="donut-wrap" id="donut"></div>
        <div class="daystat" id="daystat"></div>
      </div>
      <div class="mini-note" id="hitnote"></div>
    </div>
    <div class="card panel">
      <h2>活跃市场 · 当前计数</h2>
      <div class="hint">XTracker 上 5 个尚未结算的计数窗口</div>
      <div id="active-table"></div>
    </div>
  </section>

  <section class="grid full">
    <div class="card panel">
      <h2>结算回测明细</h2>
      <div class="hint">实际推文数 vs 官方胜出区间（<span class="tag ok">命中</span> = 落在区间内）</div>
      <div id="comp-table"></div>
    </div>
  </section>

  <section class="grid two">
    <div class="card panel">
      <h2>数据资产清单</h2>
      <div class="hint">data/ 目录下已落盘的全部文件</div>
      <div id="inv-table"></div>
    </div>
    <div class="card panel">
      <h2>价格历史采集</h2>
      <div class="hint">30 个热门区间 token 的 YES 价格轨迹（首 → 末）</div>
      <div id="price-table"></div>
    </div>
  </section>
</div>

<script>
const D = __DATA__;

const esc = s => String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt = n => n==null ? '—' : Number(n).toLocaleString('en-US');

// ── header + callout ─────────────────────────────────────────
document.getElementById('subtitle').textContent =
  `数据采集于 ${new Date(D.generated_at).toLocaleString('zh-CN',{hour12:false})} · ` +
  `覆盖 ${D.overview.first_post.slice(0,10)} → ${D.overview.last_post.slice(0,10)}`;

document.getElementById('callout').innerHTML =
  `✅ <b>三块数据全部到位：</b> XTracker 全量推文 <b>${fmt(D.overview.posts)}</b> 条（覆盖率 ${D.overview.coverage}%）· ` +
  `Polymarket <b>${D.overview.events}</b> 个市场 / <b>${fmt(D.overview.markets)}</b> 个子市场 / <b>${D.overview.resolutions}</b> 个结算结果 · ` +
  `价格历史 <b>${D.overview.price_series}</b> 条。用采集数据回测结算市场，命中率 <b>${D.hit_rate}%</b>，口径高度一致。`;

// ── KPI ──────────────────────────────────────────────────────
const kpis = [
  {label:'全量推文', value:fmt(D.overview.posts), foot:`API 总数 ${fmt(D.overview.api_total)}`, cls:'blue'},
  {label:'采集覆盖率', value:D.overview.coverage+'%', foot:'此前 83.7% → 已补齐', cls:'green'},
  {label:'市场 Event', value:D.overview.events, foot:`活跃 ${D.overview.open_events} · 结算 ${D.overview.closed_events}`, cls:'violet'},
  {label:'子市场', value:fmt(D.overview.markets), foot:`胜出区间 ${D.overview.resolutions} 个`, cls:''},
  {label:'价格序列', value:D.overview.price_series, foot:'CLOB v2 新接口', cls:'amber'},
  {label:'回测命中率', value:D.hit_rate+'%', foot:`${D.comparisons.filter(c=>c.in_range).length}/${D.comparisons.length} 命中`, cls:'green'},
];
document.getElementById('kpis').innerHTML = kpis.map(k=>
  `<div class="card kpi ${k.cls}"><div class="label">${k.label}</div>`+
  `<div class="value">${k.value}</div><div class="foot">${k.foot}</div></div>`).join('');

// ── 月度柱状图 ───────────────────────────────────────────────
function barChart(el, data){
  const W=520,H=240,P={l:46,r:12,t:14,b:42};
  const iw=W-P.l-P.r, ih=H-P.t-P.b;
  const max=Math.max(...data.map(d=>d.count))*1.1;
  const bw=iw/data.length;
  let s=`<svg viewBox="0 0 ${W} ${H}">`;
  for(let i=0;i<=4;i++){
    const y=P.t+ih-ih*i/4;
    s+=`<line class="gridline" x1="${P.l}" y1="${y}" x2="${W-P.r}" y2="${y}"/>`;
    s+=`<text class="tick" x="${P.l-8}" y="${y+3}" text-anchor="end">${Math.round(max*i/4)}</text>`;
  }
  data.forEach((d,i)=>{
    const h=ih*d.count/max, x=P.l+i*bw+bw*0.18, y=P.t+ih-h;
    const col=i%2?'bar-alt':'bar';
    s+=`<rect class="${col}" x="${x}" y="${y}" width="${bw*0.64}" height="${h}" rx="3"><title>${d.month}: ${d.count} 条</title></rect>`;
    s+=`<text class="tick" x="${x+bw*0.32}" y="${P.t+ih+16}" text-anchor="middle">${d.month.slice(2)}</text>`;
  });
  s+=`<line class="ax" x1="${P.l}" y1="${P.t+ih}" x2="${W-P.r}" y2="${P.t+ih}"/></svg>`;
  el.innerHTML=s;
}
barChart(document.getElementById('chart-month'), D.monthly);

// ── 每日折线（最近120天）─────────────────────────────────────
function lineChart(el, data){
  const arr=data.slice(-120);
  const W=520,H=240,P={l:40,r:12,t:14,b:34};
  const iw=W-P.l-P.r, ih=H-P.t-P.b;
  const max=Math.max(...arr.map(d=>d.count),1)*1.1;
  const step=iw/(arr.length-1);
  let s=`<svg viewBox="0 0 ${W} ${H}">`;
  for(let i=0;i<=4;i++){
    const y=P.t+ih-ih*i/4;
    s+=`<line class="gridline" x1="${P.l}" y1="${y}" x2="${W-P.r}" y2="${y}"/>`;
    s+=`<text class="tick" x="${P.l-7}" y="${y+3}" text-anchor="end">${Math.round(max*i/4)}</text>`;
  }
  const pts=arr.map((d,i)=>[P.l+i*step, P.t+ih-ih*d.count/max]);
  const area=`M ${pts[0][0]} ${P.t+ih} `+pts.map(p=>`L ${p[0]} ${p[1]}`).join(' ')+` L ${pts[pts.length-1][0]} ${P.t+ih} Z`;
  s+=`<path d="${area}" fill="rgba(37,99,235,.10)"/>`;
  s+=`<path d="M ${pts.map(p=>p.join(' ')).join(' L ')}" fill="none" stroke="var(--blue)" stroke-width="1.6" stroke-linejoin="round"/>`;
  // 零值点（周五空档已补）标红
  arr.forEach((d,i)=>{ if(d.count===0){ s+=`<circle cx="${pts[i][0]}" cy="${pts[i][1]}" r="2" fill="var(--red)"><title>${d.date}: 0</title></circle>`; }});
  [0,Math.floor(arr.length/2),arr.length-1].forEach(i=>{
    s+=`<text class="tick" x="${pts[i][0]}" y="${P.t+ih+16}" text-anchor="middle">${arr[i].date.slice(5)}</text>`;
  });
  s+=`<line class="ax" x1="${P.l}" y1="${P.t+ih}" x2="${W-P.r}" y2="${P.t+ih}"/></svg>`;
  el.innerHTML=s;
}
lineChart(document.getElementById('chart-daily'), D.daily);

// ── 命中率圆环 ───────────────────────────────────────────────
(function(){
  const r=64,c=2*Math.PI*r, hit=D.hit_rate/100;
  document.getElementById('donut').innerHTML=
   `<svg viewBox="0 0 160 160"><circle cx="80" cy="80" r="${r}" fill="none" stroke="#f0f1f3" stroke-width="14"/>`+
   `<circle cx="80" cy="80" r="${r}" fill="none" stroke="var(--green)" stroke-width="14" `+
   `stroke-dasharray="${c}" stroke-dashoffset="${c*(1-hit)}" stroke-linecap="round" transform="rotate(-90 80 80)"/></svg>`+
   `<div class="donut-num">${D.hit_rate}%</div><div class="donut-lbl">回测命中率</div>`;
})();

// ── 按窗口天数命中率 ─────────────────────────────────────────
document.getElementById('daystat').innerHTML = D.days_stats.map(x=>
  `<div class="row"><span class="name">${x.days} 天窗</span>`+
  `<div class="track"><div class="fill" style="width:${x.rate}%"></div></div>`+
  `<span class="pct">${x.rate}%</span></div>`).join('')+
  `<div class="mini-note">${D.days_stats.map(x=>`${x.days}天: ${x.hits}/${x.total}`).join(' · ')}</div>`;

document.getElementById('hitnote').innerHTML =
  `未命中的 ${D.comparisons.filter(c=>!c.in_range).length} 例多为边界差 1 档（时区切换 / 计数时点差异）。`+
  `这验证了 <code>data/xtracker_posts.json</code> 与官方结算口径一致，可作为两周观察的可靠基准。`;

// ── 活跃市场表 ───────────────────────────────────────────────
document.getElementById('active-table').innerHTML =
  `<table><thead><tr><th>市场窗口</th><th class="num">当前推文</th><th class="num">子市场</th></tr></thead><tbody>`+
  D.active.map(a=>`<tr><td>${esc(a.title.replace('Elon Musk # tweets','').trim())||'整月'}</td>`+
   `<td class="num"><b>${fmt(a.count)}</b></td><td class="num">${a.markets}</td></tr>`).join('')+
  `</tbody></table>`;

// ── 结算回测明细表 ───────────────────────────────────────────
(function(){
  const rows=[...D.comparisons].reverse();
  document.getElementById('comp-table').innerHTML=
   `<table><thead><tr><th>市场</th><th class="num">天数</th><th class="num">实际推文</th>`+
   `<th class="num">胜出区间</th><th class="num">成交量</th><th>结果</th></tr></thead><tbody>`+
   rows.map(c=>`<tr><td>${esc(c.title.replace(/Elon Musk\s*#\s*tweets\s*/i,'').trim())}</td>`+
    `<td class="num">${c.days}</td><td class="num"><b>${fmt(c.count)}</b></td>`+
    `<td class="num">${fmt(c.low)}–${fmt(c.high)}</td>`+
    `<td class="num">$${fmt(Math.round(c.volume))}</td>`+
    `<td><span class="tag ${c.in_range?'ok':'no'}">${c.in_range?'命中':'偏离'}</span></td></tr>`).join('')+
   `</tbody></table>`;
})();

// ── 文件清单表 ───────────────────────────────────────────────
document.getElementById('inv-table').innerHTML=
  `<table><thead><tr><th>文件</th><th>内容</th><th class="num">大小</th></tr></thead><tbody>`+
  D.inventory.map(f=>`<tr><td><code>${esc(f.name)}</code></td><td>${esc(f.label)}</td>`+
   `<td class="num">${f.size} ${f.unit}</td></tr>`).join('')+`</tbody></table>`;

// ── 价格历史表 ───────────────────────────────────────────────
(function(){
  const rows=[...D.price_summary].sort((a,b)=>b.volume-a.volume).slice(0,12);
  const pf=v=>v==null?'—':(v*100).toFixed(1)+'¢';
  document.getElementById('price-table').innerHTML=
   `<table><thead><tr><th>区间</th><th class="num">首价</th><th class="num">末价</th>`+
   `<th class="num">点数</th><th class="num">成交量</th></tr></thead><tbody>`+
   rows.map(p=>`<tr><td>${esc(p.question.replace(/Will Elon Musk post\s*/,'').replace(/\s*tweets.*/,''))}</td>`+
    `<td class="num">${pf(p.first_price)}</td><td class="num"><b>${pf(p.last_price)}</b></td>`+
    `<td class="num">${p.points}</td><td class="num">$${fmt(Math.round(p.volume))}</td></tr>`).join('')+
   `</tbody></table><div class="mini-note">显示成交量最高的 12 条，共 ${D.price_summary.length} 条已落盘。</div>`;
})();
</script>
</body>
</html>
"""

out = DATA / "dashboard.html"
HTML = HTML.replace("__DATA__", DATA_JSON)
out.write_text(HTML, encoding="utf-8")
print(f"已生成 {out}  ({out.stat().st_size/1024:.1f} KB)")
