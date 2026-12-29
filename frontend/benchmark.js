import { $, escape } from "./ui.js";

let names, methods, baseline, final;
let generation = 0;
const percent = x => (x * 100).toFixed(1) + "%";

function compare(metrics, key, label) {
  const max = key === "p95_ms" ? Math.max(...methods.map(m => metrics[m][key]), .001) : 1;
  return `<article><strong>${label}</strong>${methods.map(method => {
    const value = metrics[method][key];
    const display = key === "p95_ms" ? value.toFixed(2) + " ms" :
      key === "mrr10" ? value.toFixed(3) : percent(value);
    return `<div>${names[method]}<b>${display}</b></div>
      <meter class="${method}" min="0" max="${max}" value="${value}">${display}</meter>`;
  }).join("")}</article>`;
}

function outcome(row) {
  const quality = hit => row.target == null ? Number(!hit.ids.length) : hit.rank ? 1 / hit.rank : 0;
  const delta = quality(row[final]) - quality(row[baseline]);
  if (delta) return delta > 0 ? "改善" : "退步";
  return quality(row[final]) === 1 ? "持平" : "共同失误";
}

function draw({cases, corpus, metrics, repeats, models}, root) {
  names = models ? {keyword:"关键词与双语词表", vector:"E5 向量", hybrid:"混合召回", rerank:"混合 + BGE 精排"}
    : {bm25:"BM25", hybrid:"双语词表融合"};
  methods = Object.keys(names);
  baseline = methods[0];
  final = methods.at(-1);
  const byId = new Map(corpus.map(row => [row.document_id, row]));
  const count = cases.filter(row => row.target != null).length;
  const filters = ["全部", "改善", "退步", "共同失误", "同语种", "跨语种", "无答案"];
  root.innerHTML = `<p>离线快照 · ${corpus.length} 个合成片段 · ${count} 个单目标问题 · ${cases.length-count} 个无答案问题</p>
    <div id="bench-cards">${[["hit1","首位命中率 ↑"], ["hit3","前三命中率 ↑"], ["mrr10","MRR@10 ↑"],
      ["false_positive","无答案误召回率 ↓"], ["p95_ms","排序 P95 ↓"]].map(args => compare(metrics, ...args)).join("")}</div>
    <p>${models ? "固定调参集，每题每组一次，含本机数据库与模型推理，不含建库和预热。复盘比较第一组和最后一组。不可外推到私人论文。" : `每题取 ${repeats} 次排序耗时中位数，再计算 P95，不含网络、数据库或模型。`}</p>
    <div class="row"><h3>逐题复盘</h3><select id="bench-filter" aria-label="筛选案例">${filters.map(f => `<option>${f}</option>`).join("")}</select></div>
    <div id="bench-cases"></div>`;

  function passage(id) {
    const row = byId.get(id);
    return `<p><b>#${id} ${escape(row.section_title)}</b> · ${escape(row.snippet)}</p>`;
  }
  function update() {
    const f = $("#bench-filter").value;
    const rows = cases.filter(row => f === "全部" || row.group === f || outcome(row) === f);
    $("#bench-cases").innerHTML = rows.map(row => `<details>
      <summary><span class="badge">${outcome(row)}</span> ${escape(row.query)}
        <small>${methods.map(m => names[m] + " " + (row.target == null ?
          (row[m].ids.length ? "误召回" : "空结果") : (row[m].rank ? "#"+row[m].rank : "未命中"))).join("　")}</small>
      </summary>
      <strong>目标证据</strong>${row.target ? passage(row.target) : "<p>无相关片段，期望空结果。</p>"}
      <div class="bench-pair">${methods.map(m => `<article><strong>${names[m]} · 前三条</strong>
        ${row[m].ids.slice(0,3).map(passage).join("") || "<p>未返回片段</p>"}</article>`).join("")}</div>
    </details>`).join("") || "<p>本次样例中没有符合条件的问题。</p>";
  }
  $("#bench-filter").onchange = update;
  update();
}

export async function renderBenchmark() {
  const root = $("#bench-body");
  const ticket = ++generation;
  const selector = $("#bench-kind");
  selector.onchange = renderBenchmark;
  const url = new URL(`./${selector.value}.json`, import.meta.url);
  $("#bench-download").href = url.href;
  root.textContent = "正在读取离线报告…";
  try {
    const response = await fetch(url, {cache: "no-store"});
    if (!response.ok) throw new Error();
    const report = await response.json();
    if (ticket === generation) draw(report, root);
  } catch {
    if (ticket === generation) root.textContent = "报告读取失败，请检查所选评测快照。";
  }
}
