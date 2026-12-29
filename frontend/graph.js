import { setupExtraction } from "./extraction.js";
import { api } from "./api.js";
import { $, escape as esc, empty, icon, showError } from "./ui.js";

const types = {
  problem: ["问题", "target", "#aa522c"],
  concept: ["概念", "book", "#3c718c"],
  paper: ["项目", "book", "#6746d9"],
  document: ["文档", "file", "#2e65c5"],
  workflow: ["工作流", "layers", "#9b47b3"],
  experiment: ["实验", "flask", "#6551ce"],
  method: ["方法", "spark", "#ac4579"],
  dataset: ["数据集", "layers", "#167086"],
  metric: ["指标", "chart", "#0b8476"],
  task: ["任务", "tasks", "#bd6617"],
};
const statuses = {todo: "待办", done: "已完成", running: "运行中", failed: "失败", queued: "排队中",
  paused: "已暂停", completed: "已完成", cancelled: "已取消", waiting: "待确认"};
const other = (edge, id) => edge.source === id ? edge.target : edge.source;
const fold = value => value.normalize("NFKC").toLowerCase().trim();

// Traverse either direction, but never explain a link by shared project membership alone.
function shortest(adj, start, end, root) {
  const queue = [start], previous = new Map([[start, null]]);
  for (const id of queue) {
    if (id === end) {
      const path = [];
      for (let key = id; key; key = previous.get(key)?.parent) {
        path.unshift({key, edge: previous.get(key)?.edge});
      }
      return path;
    }
    for (const edge of adj.get(id)) {
      const next = other(edge, id);
      if (previous.has(next) || (next === root && next !== end)) continue;
      previous.set(next, {parent: id, edge});
      queue.push(next);
    }
  }
  return [];
}

function token(node) {
  const [name, symbol, color] = types[node.kind];
  return `<span class="kg-token" style="--tint:${color}">${icon(symbol)}${name}</span>`;
}

function origin(edge) {
  return `${edge.quote ? `<blockquote>${esc(edge.quote)}</blockquote>` : ""}
    ${edge.document_id ? `<button class="kg-read" data-doc="${edge.document_id}" data-chunk="${edge.chunk_index}">
      ${icon("book")}<span>${esc(edge.section_title || "正文")} · #${edge.chunk_index}</span>${icon("arrow")}</button>` : ""}`;
}

function graphView(data, host, prepareGraph, focusId, inferred = true) {
  const nodes = new Map(data.nodes.map(n => [n.id, n]));
  const root = nodes.get(data.root);
  let selected = data.root, adj, page = 0, start = null, target = null, history = [];
  const perPage = 12;
  host.innerHTML = `<div class="panel kg-panel">
    <div class="kg-head">
      <div><h2>${icon("graph")}项目知识图谱</h2><span id="kg-stats"></span></div>
      <div class="kg-tools">
        <div class="kg-lookup">
          <label>${icon("search")}<input id="kg-search" type="search" autocomplete="off" aria-label="搜索节点" placeholder="搜索实验、指标、文档…"></label>
          <div id="kg-matches" hidden></div>
        </div>
        <label><input id="kg-inferred" type="checkbox" checked>显示文本线索</label>
        <button id="kg-export" class="outline">导出图谱</button>
      </div>
    </div>
    ${data.truncated.length ? '<p class="kg-notice">项目较大，部分记录或关系未载入。搜索和路径仅覆盖本次快照。</p>' : ""}
    <div class="kg-main">
      <div class="kg-left">
        <div class="kg-controls"><button id="kg-back">← 返回</button>
          <button id="kg-root">${icon("target")}项目中心</button>
          <span class="kg-legend"><i></i>记录<i></i>线索</span>
        </div>
        <div id="kg-route" role="status"></div>
        <div id="kg-map"></div>
        <div id="kg-page"></div>
      </div>
      <aside id="kg-detail" aria-label="节点详情"></aside>
    </div>
  </div>`;
  $("#kg-inferred").checked = inferred;
  const input = $("#kg-search"), menu = $("#kg-matches");
  function index() {
    adj = new Map(data.nodes.map(n => [n.id, []]));
    const visible = data.edges.filter(e => !e.inferred || $("#kg-inferred").checked);
    for (const edge of visible) {
      adj.get(edge.source).push(edge);
      adj.get(edge.target).push(edge);
    }
    $("#kg-stats").textContent = `${root.label} · ${nodes.size} 个节点 · ${visible.length} 条关系`;
  }
  function lookup() {
    const term = fold(input.value);
    const found = data.nodes.filter(n => fold(n.label).includes(term) || fold(n.id) === term)
      .sort((a,b) => Number(fold(b.label) === term) - Number(fold(a.label) === term));
    menu.hidden = false;
    menu.innerHTML = found.slice(0, 60).map(n =>
      `<button data-node="${esc(n.id)}">${token(n)}<span>${esc(n.label)}</span>${n.record_id ? `#${n.record_id}` : ""}</button>`
    ).join("") || empty("没有匹配的节点");
    if (found.length > 60) menu.insertAdjacentHTML("beforeend", "<p>显示前 60 项，请输入更完整的名称</p>");
  }
  input.oninput = input.onfocus = lookup;
  input.onkeydown = e => {
    if (e.key === "Escape") menu.hidden = true;
    if (e.key === "Enter" && !e.isComposing) menu.querySelector("button")?.click();
  };
  $(".kg-lookup").onfocusout = e => {
    if (!$(".kg-lookup").contains(e.relatedTarget)) menu.hidden = true;
  };

  function draw(items) {
    const map = $("#kg-map");
    const focus = nodes.get(selected);
    const left = [], right = [];
    for (const item of items) {
      const incoming = item.edge.target === selected || item.node.kind === "task";
      const limit = Math.ceil(items.length / 2);
      (right.length >= limit || (incoming && left.length < limit) ? left : right).push(item);
    }
    const height = Math.max(444, Math.max(left.length, right.length) * 88 + 40);
    const lines = [], buttons = [];
    function card(n, x, y, edge) {
      const [name, symbol, tint] = types[n.kind];
      const value = edge?.value;
      const hint = value != null ? `${name} · ${value}` :
        n.kind === "task" ? `任务 · ${statuses[n.state] || "待办"}` : name;
      buttons.push(`<button class="kg-node${edge ? "" : " kg-center"}" data-node="${esc(n.id)}"
        style="--tint:${tint};left:${x}%;top:${y}px" title="${esc(n.label)}" aria-pressed="${!edge}">
        ${icon(symbol)}<span><small>${esc(hint)}</small><b>${esc(n.label)}</b></span></button>`);
    }
    card(focus, 50, height / 2);
    for (const group of [left, right]) {
      const x = group === left ? 14 : 86, bend = group === left ? 32 : 68;
      const spacing = Math.min(128, (height - 24) / group.length);
      group.forEach(({node, edge}, i) => {
        const y = height / 2 + (i - (group.length - 1) / 2) * spacing;
        lines.push(`<path d="M 50 ${height/2} C ${bend} ${height/2}, ${bend} ${y}, ${x} ${y}"
          class="${edge.inferred ? "hint" : ""}"><title>${esc(edge.relation)}</title></path>`);
        card(node, x, y, edge);
      });
    }
    map.innerHTML = `<div class="kg-canvas" style="height:${height}px">
      <svg viewBox="0 0 100 ${height}" preserveAspectRatio="none" aria-hidden="true">${lines.join("")}</svg>
      ${buttons.join("")}</div>`;
    map.scrollLeft = (map.scrollWidth - map.clientWidth) / 2;
  }

  function renderPath() {
    const route = $("#kg-route");
    route.hidden = !start;
    if (!start) return;
    const path = target && shortest(adj, start, target, data.root);
    const title = `从 ${esc(nodes.get(start).label)} ${target ? "到 " + esc(nodes.get(target).label) : "出发，点击或搜索另一个节点"}`;
    route.innerHTML = `<div class="row"><strong>${title}</strong><button id="kg-stop">退出路径</button></div>`;
    if (!target) return;
    if (!path.length) {
      route.insertAdjacentHTML("beforeend", "<p>当前范围内没有找到路径。路径不会把项目本身作为中转。</p>");
      return;
    }
    route.insertAdjacentHTML("beforeend", `<div class="kg-chain">${path.map(({key, edge}) =>
      `${edge ? `<span class="${edge.inferred ? "kg-dash" : ""}">${edge.inferred ? "线索 · " : ""}${esc(edge.relation)}</span>` : ""}
      <button data-node="${esc(key)}">${esc(nodes.get(key).label)}</button>`
    ).join("")}</div>`);
  }

  function render() {
    const focus = nodes.get(selected);
    const groups = new Map();
    for (const edge of adj.get(selected)) {
      const id = other(edge, selected);
      if (!groups.has(id)) groups.set(id, {node: nodes.get(id), edge, edges: []});
      groups.get(id).edges.push(edge);
    }
    const links = [...groups.values()];
    const priority = ["document", "workflow", "experiment", "task", "method", "dataset", "metric", "problem", "concept", "paper"];
    links.sort((a,b) => priority.indexOf(a.node.kind) - priority.indexOf(b.node.kind));
    const visible = links.slice(page * perPage, (page + 1) * perPage);
    draw(visible);
    $("#kg-back").disabled = !history.length;
    $("#kg-page").innerHTML = links.length > perPage ?
      `<button id="kg-prev" ${page ? "" : "disabled"}>上一页</button>${page + 1} / ${Math.ceil(links.length / perPage)}
       <button id="kg-next" ${(page+1)*perPage < links.length ? "" : "disabled"}>下一页</button>` :
      links.length ? "点击节点探索相邻关系 · 在详情中查看出处" : "暂无可见关系，可尝试显示文本线索或添加项目记录";
    const detail = $("#kg-detail");
    const meta = [focus.record_id && "#" + focus.record_id, focus.version, statuses[focus.state],
      focus.priority && `优先级 ${focus.priority}`, focus.due].filter(Boolean).join(" · ");
    detail.innerHTML = `<div class="kg-focus">
      <div class="row">${token(focus)}<span>${esc(meta)}</span></div>
      <h3>${esc(focus.label)}</h3>
      ${focus.summary ? `<p>${esc(focus.summary)}</p>` : ""}
      ${focus.conclusion ? `<p>${esc(focus.conclusion)}</p>` : ""}
      <div class="kg-actions">
        <button class="primary" id="kg-find">${icon("graph")}查找路径</button>
        ${focus.kind === "document" ? `<button class="outline" data-doc="${focus.record_id}" data-full>精读原文</button>` : ""}
        <button id="kg-ask" class="outline">${icon("spark")}问 Agent</button>
      </div></div>
      <h4>直接关联 <span>${links.length}</span></h4>
      ${visible.map(({node, edges}) => `<div class="kg-related">
        <button data-node="${esc(node.id)}">${token(node)}<b>${esc(node.label)}</b>${icon("right")}</button>
        ${edges.map(e => `<div class="kg-evidence">
          <span>${e.origin === "model" ? (e.review === "confirmed" ? "模型 · 已核对 · " : "模型 · 待核对 · ") : e.inferred ? "线索 · " : ""}${esc(e.relation)}</span>
          ${e.document_title ? `<div>${esc(nodes.get(e.source).label)} → ${esc(nodes.get(e.target).label)} · 《${esc(e.document_title)}》</div>` : ""}
          ${e.value != null ? `<strong>${esc(e.value)}</strong>` : ""}
          ${origin(e)}</div>`).join("")}</div>`).join("") || empty("当前节点还没有可见关联")}`;
    detail.scrollTop = 0;
    renderPath();
  }
  function select(id, remember = true) {
    if (!nodes.has(id)) return;
    if (remember && id !== selected) history = [...history.slice(-39), selected];
    selected = id;
    page = 0;
    menu.hidden = true;
    input.value = "";
    if (start && !target && id !== start) target = id;
    render();
  }
  $("#kg-inferred").onchange = () => { index(); page = 0; render(); };
  $("#kg-export").onclick = () => {
    const snapshot = {...data, edges: data.edges.filter(e => !e.inferred || $("#kg-inferred").checked)};
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(snapshot, null, 2)], {type: "application/json"}));
    link.download = `paperops-graph-${root.id.split(":")[1]}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 3000);
  };
  $(".kg-panel").onclick = event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.node) return select(button.dataset.node);
    switch (button.id) {
      case "kg-root": return select(data.root);
      case "kg-back": return select(history.pop(), false);
      case "kg-prev": page--; break;
      case "kg-next": page++; break;
      case "kg-find": start = selected; target = null; renderPath(); return;
      case "kg-stop": start = target = null; renderPath(); return;
      case "kg-ask": {
        const label = nodes.get(selected).label.replace(/[“”《》"]/g, " ").trim().slice(0, 100);
        prepareGraph(label);
        return;
      }
      default: return;
    }
    render();
  };
  index();
  // Start with the experiment that connects the most records.
  const experiments = data.nodes.filter(n => n.kind === "experiment");
  experiments.sort((a,b) => adj.get(b.id).length - adj.get(a.id).length);
  select(nodes.has(focusId) ? focusId : experiments[0]?.id || data.root, false);
}

export function setupGraph(state, prepareGraph) {
  const host = $("#graph");
  let revision = 0;
  return async () => {
    const version = ++revision, id = state.paperId;
    const active = () => version === revision && id === state.paperId && state.view === "graph";
    if (!id) {
      host.innerHTML = empty("请在顶部选择一篇论文，查看该项目的知识图谱。");
      return;
    }
    host.innerHTML = empty("正在整理项目关系…");
    try {
      const endpoint = `/papers/${id}/graph`;
      const initial = await api(endpoint);
      if (!active()) return;
      host.innerHTML = '<div class="gx panel"></div><div id="kg-view"></div>';
      const view = $("#kg-view");
      graphView(initial, view, prepareGraph);
      let latest = 0;
      setupExtraction($(".gx"), id, active, async relationId => {
        const sequence = ++latest;
        const data = await api(endpoint);
        if (!active() || sequence !== latest) return false;
        const match = relationId && data.edges.find(e => e.relation_id === relationId && e.document_title);
        if (relationId && !match) return false;
        const focus = match?.source || $(".kg-center")?.dataset.node;
        graphView(data, view, prepareGraph, focus, Boolean(match) || $("#kg-inferred").checked);
        return true;
      });
    } catch (error) {
      if (!active()) return;
      host.innerHTML = empty("暂时无法加载项目关系，请点击顶部刷新。");
      showError(error);
    }
  };
}
