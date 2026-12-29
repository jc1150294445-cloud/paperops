import { api } from "./api.js";
import { escape as esc, icon, notify, showError } from "./ui.js";

const reviews = { confirmed: "已核对", dismissed: "已忽略", pending: "待核对" };
const labels = {complete: "本轮完成", stopped: "已停止", failed: "抽取失败，已暂停",
  config_changed: "模型配置已变化，请重新授权"};

function row(r) {
  return `<article class="gx-row">
    <div class="gx-pair"><span class="gx-state gx-${r.review}">${reviews[r.review]}</span>
      <b>${esc(r.subject)}</b><span>${esc(r.predicate)} →</span><b>${esc(r.object_name)}</b></div>
    <blockquote>${esc(r.quote)}</blockquote>
    <div class="gx-links">
      <button class="kg-read" data-doc="${r.document_id}" data-chunk="${r.chunk_index}">
        ${icon("book")}${esc(r.title)} · ${esc(r.section_title || "正文")} #${r.chunk_index}${icon("arrow")}</button>
      <div class="gx-buttons">
        ${r.review !== "dismissed" ? `<button data-locate="${r.id}">图中定位</button>` : ""}
        ${r.review !== "confirmed" ? `<button data-review="confirmed" data-id="${r.id}">确认关系</button>` : ""}
        ${r.review === "pending" ? `<button data-review="dismissed" data-id="${r.id}">忽略</button>` :
          `<button data-review="pending" data-id="${r.id}">撤销</button>`}
      </div>
    </div></article>`;
}

export function setupExtraction(host, paper, active, repaint) {
  const path = `/papers/${paper}/graph`;
  const live = () => active() && host.isConnected;
  let offset = 0, timer, rev = 0, last, busy = false;
  host.innerHTML = `<div class="gx-top">
    <button class="gx-toggle" aria-expanded="false">${icon("spark")}模型自动构图 ${icon("right")}</button>
    <span class="gx-summary" role="status">正在读取构建进度…</span>
    <button class="gx-stop outline" hidden>停止构建</button>
  </div>
  <div class="gx-body" hidden>
    <form class="gx-form">
      <label>文档范围<select name="scope" aria-label="文档范围"></select></label>
      <label>调用上限<input type="number" min="1" max="30" value="5" required name="budget"></label>
      <label class="gx-watch"><input type="checkbox" name="watch">含后续新文档</label>
      <button type="submit" class="primary" disabled>${icon("spark")}开始构建</button>
    </form>
    <p class="gx-hint">每次调用发送一个原文片段，跳过已完成片段。自动构建需授权，额度用完即停止。</p>
    <div class="gx-issues"></div>
    <div class="gx-list"></div>
    <div class="gx-pages"></div>
  </div>`;
  const find = s => host.querySelector(s);
  const form = find("form"), {scope, budget, watch} = form.elements;
  const toggle = find(".gx-toggle"), summary = find(".gx-summary"), stop = find(".gx-stop");
  const body = find(".gx-body"), submit = find("button[type=submit]");
  toggle.onclick = () => {
    body.hidden = !body.hidden;
    toggle.setAttribute("aria-expanded", String(!body.hidden));
    if (!body.hidden && !busy) refresh();
  };
  scope.onchange = () => {
    if (scope.value) watch.checked = false;
    watch.disabled = Boolean(scope.value);
  };

  function paint(data) {
    const count = key => data.documents.reduce((sum,d) => sum + d[key], 0);
    const activeRun = data.status === "active";
    const running = count("running");
    const state = running ? "抽取中" : activeRun ? (data.watch ? "自动构建中" : "排队中") :
      labels[data.status] || "未启用";
    summary.textContent = `${state} · 已处理 ${count("ready")}/${count("total")} 个片段 · ${data.total} 条关系`
      + (activeRun ? ` · 剩余 ${data.remaining} 次` : "");
    stop.hidden = !activeRun;
    const selected = scope.value;
    const options = '<option value="">整个项目</option>' + data.documents.map(d =>
      `<option value="${d.id}">${esc(d.title)} · ${d.ready}/${d.total}</option>`).join("");
    if (scope.innerHTML !== options) {
      scope.innerHTML = options;
      if (selected && data.documents.some(d => String(d.id) === selected)) scope.value = selected;
    }
    scope.onchange();
    submit.disabled = Boolean(!data.available || activeRun || running);
    find(".gx-hint").textContent = !data.available ? "模型未配置，仍可使用本地图谱和核对历史结果。" :
      "每次调用会将一个原文片段发给配置的模型，可能产生费用。优先处理较新的文档，跳过已成功的片段。模型关系需对照原文核对。";
    find(".gx-issues").innerHTML = data.documents.filter(d => d.failed || d.rejected).map(d =>
      `<p>${esc(d.title)} · ${d.failed ? esc(d.detail) + " 可重新构建。" : ""}${d.rejected ? ` 已过滤 ${d.rejected} 条重复或缺少依据的关系。` : ""}</p>`
    ).join("");
    const rows = data.items.map(row).join("");
    if (find(".gx-list").innerHTML !== rows) find(".gx-list").innerHTML = rows;
    find(".gx-pages").innerHTML = offset || data.total > 20 ?
      `<button data-page="-20" ${offset ? "" : "disabled"}>上一页</button>
       ${offset / 20 + 1} / ${Math.max(1, Math.ceil(data.total / 20))}
       <button data-page="20" ${offset + 20 >= data.total ? "disabled" : ""}>下一页</button>` : "";
  }

  async function refresh(force = false) {
    clearTimeout(timer);
    const version = ++rev;
    if (!live()) return;
    try {
      const data = await api(path + "/extraction", {filters: {offset}});
      if (!live() || version !== rev) return;
      if (offset && !data.items.length) { offset = 0; return refresh(force); }
      const signature = JSON.stringify([data.total, data.documents.map(d => [d.id, d.ready])]);
      const changed = last && signature !== last;
      last = signature;
      paint(data);
      if (data.status === "active" || data.documents.some(d => d.running)) {
        timer = setTimeout(() => refresh(), 3000);
      }
      if (force || changed) await repaint();
    } catch (error) {
      if (live() && version === rev) {
        summary.textContent = "无法更新进度，请刷新重试";
        showError(error);
      }
    }
  }

  async function change(url, method, request, update = false) {
    if (busy || !live()) return;
    busy = true;
    ++rev;
    clearTimeout(timer);
    host.inert = true;
    try {
      await api(path + url, {method, body: request});
    } catch (error) {
      if (live()) showError(error);
    } finally {
      busy = false;
      host.inert = false;
      if (live()) await refresh(update);
    }
  }
  form.onsubmit = e => {
    e.preventDefault();
    const limit = Number(budget.value);
    const range = scope.selectedOptions[0]?.textContent;
    const future = watch.checked ? "包括后续导入的文档，重启后仍会继续，直到用完额度或手动停止。" : "仅处理本次选定的现有文档。";
    if (submit.disabled || !confirm(`将「${range}」中的原文片段发送至配置的模型，最多调用 ${limit} 次，可能产生费用。${future}请确认有权发送这些材料。`)) return;
    offset = 0;
    change("/extraction", "POST", {approved: true, watch: watch.checked, budget: limit, document_id: Number(scope.value) || null});
  };
  stop.onclick = () => {
    if (confirm("停止后不再发起新调用。已发出的请求可能仍会完成并计费，是否继续？")) change("/extraction/stop", "POST");
  };
  host.addEventListener("click", async e => {
    const button = e.target.closest("button");
    if (!button || busy) return;
    const {page, review, id, locate} = button.dataset;
    if (page) { offset += Number(page); refresh(); }
    if (review) change(`/relations/${id}`, "PATCH", {review}, true);
    if (locate) {
      try {
        if (await repaint(Number(locate))) {
          body.hidden = true;
          toggle.setAttribute("aria-expanded", "false");
          document.querySelector("#kg-map")?.scrollIntoView({block:"nearest"});
        } else if (live()) notify("当前图谱快照没有这条关系，请核对原文或刷新。");
      } catch (error) { if (live()) showError(error); }
    }
  });
  refresh();
}
