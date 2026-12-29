import { escape, empty, experimentLabel, metricTags } from "./ui.js";

// 精确解析整个值。阈值、胜场比、布尔值和任意说明文字不参与数值运算。
export function parseMetric(raw) {
  if (typeof raw !== "string" && typeof raw !== "number") return null;
  const match = String(raw).trim().match(/^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*(%|％|ms|s|h|mm|cm|km|m|°C|K|MB|GB)?(?:\s*\((?:ns|n\.s\.)\))?$/i);
  if (!match || !Number.isFinite(Number(match[1]))) return null;
  return { value: Number(match[1]), unit: match[2] === "％" ? "%" : match[2], raw: String(raw) };
}

export function seriesFor(experiments) {
  const groups = new Map();
  for (const run of experiments) {
    function visit(obj, path) {
      for (const [key, raw] of Object.entries(obj || {})) {
        const keys = [...path, key];
        if (raw && typeof raw === "object" && !Array.isArray(raw)) {
          visit(raw, keys);
          continue;
        }
        const metric = parseMetric(raw);
        if (!metric) continue;
        const id = JSON.stringify([keys, metric.unit]);
        if (!groups.has(id)) groups.set(id, { label: keys.join(" › "), unit: metric.unit, rows: [] });
        groups.get(id).rows.push({ ...metric, label: experimentLabel(run), run });
      }
    }
    visit(run.metrics, []);
  }
  return [...groups.values()].sort((a, b) => b.rows.length - a.rows.length);
}

function bars(rows, base) {
  const values = rows.map(r => r.value);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const span = max - min || 1;
  const origin = -min / span * 100;
  return `<div class="plot">${rows.map(row => {
    const width = Math.abs(row.value) / span * 100;
    const left = row.value < 0 ? origin - width : origin;
    const diff = base && Number((row.value - base.value).toPrecision(10));
    const change = !base ? "" : row === base ? "基线" :
      `${diff > 0 ? "+" : ""}${diff}${row.unit === "%" ? " 个百分点" : row.unit || ""}`;
    return `<div class="plot-line">
      <span>${escape(row.label)}</span>
      <div class="track" aria-hidden="true"><i style="left:${origin}%"></i>
        <b class="${row.value < 0 ? "below" : ""}" style="left:${left}%;width:${width}%"></b></div>
      <strong>${escape(row.raw)}${base ? `<em>${escape(change)}</em>` : ""}</strong>
    </div>`;
  }).join("")}</div>`;
}

const choices = (items, index, label) => items.map((item, i) =>
  `<option value="${i}" ${index === i ? "selected" : ""}>${escape(label(item))}</option>`).join("");

export function renderChart(root, runs, paperId, compact = false) {
  root.onchange = null;
  if (!paperId) {
    root.innerHTML = empty("请选择一篇论文，避免混合不同项目的实验指标。");
    return;
  }
  if (!runs.length) {
    root.innerHTML = empty("还没有实验，录入带数值指标的实验后即可查看图表。");
    return;
  }
  const series = seriesFor(runs);
  const numericRuns = new Set(series.flatMap(s => s.rows.map(row => row.run)));
  const defaultRun = series.length ? runs.findLastIndex(r => numericRuns.has(r)) : runs.length - 1;
  const comparable = series.filter(s => s.rows.length > 1);
  let across = !compact && comparable.length > 0;
  let idx = across ? 0 : defaultRun;
  let baseline = 0;

  function draw() {
    const group = comparable[idx];
    const run = runs[idx];
    const controls = `<div class="chart-tools">
      ${compact ? "" : `<select aria-label="比较方式" data-kind>
        <option value="run">单次实验</option>
        <option value="series" ${across ? "selected" : ""} ${!comparable.length ? "disabled" : ""}>跨实验对比</option></select>`}
      <select aria-label="${across ? "对比指标" : "选择实验"}" data-pick>
        ${across ? choices(comparable, idx, s => `${s.label} ${s.unit || ""} · ${s.rows.length} 次`) : choices(runs, idx, experimentLabel)}
      </select>
      ${across ? `<label>基线 <select aria-label="基线实验" data-base>${choices(group.rows, baseline, r => r.label)}</select></label>` : ""}
    </div>`;
    let body;
    if (across) {
      const base = group.rows[baseline];
      body = `<p class="plot-note">按录入顺序 · 同名同单位 ${group.rows.length}/${runs.length} 次 · 差值 = 当前值 − 基线。请先核对实验条件。</p>
        ${bars(group.rows, base)}
        <details><summary>核对实验设置与结论</summary>${group.rows.map(({run: r}) =>
          `<p><b>${escape(experimentLabel(r))}</b>　${escape(r.setup_summary)} · ${escape(r.conclusion)}</p>`).join("")}</details>`;
    } else {
      const units = new Map();
      for (const s of series) {
        const match = s.rows.find(row => row.run === run);
        if (!match) continue;
        if (!units.has(s.unit)) units.set(s.unit, []);
        units.get(s.unit).push({ ...match, label: s.label });
      }
      body = `<p class="plot-note">${escape(run.setup_summary)}</p>` +
        [...units].map(([unit, rows]) => (units.size > 1 ? `<small>${escape(unit || "未标单位")}</small>` : "") + bars(rows)).join("") +
        `<p class="chart-conclusion">${escape(run.conclusion)}</p>
        ${units.size ? '<p class="plot-note">各单位独立刻度 · 长度表示数值大小，不代表优劣。</p>' : '<p class="plot-note">本次实验没有可绘制的数值，以下为原始记录。</p>'}
        <details ${!units.size ? "open" : ""}><summary>原始指标</summary><div class="tags">${metricTags(run.metrics) || "未填写"}</div></details>`;
    }
    const hint = !compact && !comparable.length
      ? '<p class="plot-note">跨实验对比需要至少两次实验使用同名、同单位的数值指标。</p>' : "";
    root.innerHTML = controls + hint + body;
  }
  root.onchange = event => {
    const field = event.target;
    if (field.hasAttribute("data-kind")) {
      across = field.value === "series";
      idx = across ? 0 : defaultRun;
      baseline = 0;
    } else if (field.hasAttribute("data-pick")) {
      idx = Number(field.value);
      baseline = 0;
    } else if (field.hasAttribute("data-base")) baseline = Number(field.value);
    else return;
    const label = field.getAttribute("aria-label");
    draw();
    root.querySelector(`[aria-label="${label}"]`)?.focus({preventScroll:true});
  };
  draw();
}
