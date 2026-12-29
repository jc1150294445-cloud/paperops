import { api, editable } from "./api.js";
import { $, escape, icon, empty, mountain, showError } from "./ui.js";
import { renderChart } from "./charts.js";
import { typeName } from "./documents.js";
import { createDocument } from "./forms.js";
import { bucket, prioritize, localDay } from "./planner.js";

const dimensions = [
  ["method", "研究方法"], ["dataset", "数据集"], ["results", "指标与结果"],
  ["contribution", "创新与贡献"], ["limitations", "局限与展望"],
];

function stat(href, symbol, title, value, note) {
  return `<a href="#${href}"><span class="tile-icon">${icon(symbol)}</span>
    <div><span>${title}</span><strong>${value}</strong><p>${note}</p></div>${icon("right")}</a>`;
}

function home(state, paperName) {
  const paper = state.papers.find(p => String(p.id) === state.paperId);
  const filter = item => !paper || item.paper_id === paper.id;
  const runs = state.experiments.filter(filter);
  const tasks = state.tasks.filter(filter);
  const todo = prioritize(tasks.filter(t => t.status !== "done"));
  const late = todo.filter(t => bucket(t) === "overdue").length;
  const today = todo.filter(t => bucket(t) === "today").length;
  const done = tasks.length - todo.length;
  const name = paper?.title.startsWith(paper.code + " ") ? paper.title.slice(paper.code.length + 1) : paper?.title;
  $("#project-summary").innerHTML = `<div class="project-banner panel">
      ${mountain()}
      <div class="banner-copy">
        <div class="tags">${icon("book")}${escape(paper?.code || "全部论文")} <span>·</span> ${localDay()}</div>
        <h1>${escape(name || (state.papers.length ? "科研项目总览" : "创建你的第一个科研项目"))}</h1>
        <p>${paper ? escape([paper.status, paper.current_version, paper.target_tier].filter(Boolean).join("　·　")) :
          state.papers.length ? `共 ${state.papers.length} 个项目，在顶部选择论文查看独立分析。` : "先填写论文编号和标题，再导入参考文献或记录实验。"}</p>
        <div class="actions">
          ${paper ? `<a class="banner-main" href="#work">${icon("spark")}进入科研工作台</a>
            <button data-form="experiment">${icon("plus")}记录实验</button>` :
          `<button class="banner-main" data-form="paper">${icon("plus")}新建论文</button>`}
          ${paper ? `<a href="#journal">${icon("calendar")}查看周报</a>` : ""}
          <button id="home-guide">使用指南</button>
        </div>
      </div>
      <div class="task-ring" style="--ratio:${tasks.length ? 100 * done / tasks.length : 0}%">
        <strong>${tasks.length ? Math.round(100 * done / tasks.length) + "%" : "—"}</strong><span>任务完成率</span>
      </div>
    </div>
    <div class="stat-grid">
      ${stat("tasks", "tasks", "待办任务", todo.length, `${late} 项逾期 · ${today} 项今天到期`)}
      ${stat("research", "flask", "实验记录", runs.length, "查看指标与基线差值")}
      ${stat("matrix", "layers", "参考文献", "—", "正在读取…")}
      ${stat("documents", "file", "全部文档", "—", "正在读取…")}
    </div>`;
  $("#home-guide").onclick = () => $("#show-guide").click();
  renderChart($("#snapshot"), runs, state.paperId, true);
  $("#up-next").innerHTML = todo.slice(0, 4).map(t => `<button class="next-row" ${editable(t.paper_id) ? "" : "disabled"} data-edit-task="${t.id}">
    <span class="priority p${t.priority}">${icon("flag")} P${t.priority}</span>
    <span>${escape(t.title)}${!paper ? `<p>${escape(paperName(t.paper_id))}</p>` : ""}</span>
    <time class="${bucket(t)}">${escape(t.due_date || "未排期")}${bucket(t) === "overdue" ? " · 逾期" : ""}</time>
    ${icon("right")}</button>`).join("") + (todo.length ? "" : empty("暂无待办，可添加下一个研究目标。")) +
    `<a href="#tasks" class="all-tasks">已完成 ${done} / ${tasks.length} · 管理任务 ${icon("arrow")}</a>`;
  $("#recent-docs").innerHTML = empty("正在读取文档…");
}

function homeDocuments(docs, paperName, showProject) {
  const refs = docs?.filter(doc => doc.doc_type === "reference").length;
  const update = (view, value, note) => {
    const tile = $(`.stat-grid a[href="#${view}"]`);
    tile.querySelector("strong").textContent = value ?? "—";
    tile.querySelector("p").textContent = docs ? note : "暂未获取文档";
  };
  update("matrix", refs, refs >= 2 ? "打开文献对比矩阵" : "导入参考文献");
  update("documents", docs?.length, `含 ${docs?.filter(d => d.doc_type === "review").length} 份审稿意见`);
  $("#recent-docs").innerHTML = docs?.slice(-4).reverse().map(doc =>
    `<button class="next-row" data-doc="${doc.id}"><span class="badge">${escape(typeName(doc.doc_type))}</span>
      <span>${escape(doc.title)}${showProject ? `<p>${escape(paperName(doc.paper_id))}</p>` : ""}</span>
      <time>${escape(doc.created_at.slice(0,10))}</time>${icon("right")}</button>`).join("") ||
    empty(docs ? "还没有资料，前往文档库导入论文或审稿意见。" : "文档加载失败，请刷新重试。");
}

function exportMatrix(items) {
  const md = value => String(value).replaceAll("\\", "\\\\").replace(/[|<>\[\]*_`]/g, c => "&#" + c.charCodeAt(0) + ";").replace(/\s+/g, " ");
  const row = values => "| " + values.join(" | ") + " |";
  const lines = ["# 文献对比 · 原文摘录", "", row(["维度", ...items.map(d => md(d.title))]),
    row(Array(items.length + 1).fill("---"))];
  for (const [key, name] of dimensions) {
    lines.push(row([name, ...items.map(d => {
      const cell = d.cells[key];
      return cell ? md(`${cell.quote}（${cell.section_title} · #${cell.chunk_index}）`) : "未定位";
    })]));
  }
  lines.push("", ...items.map(d => `- #${d.id} ${md(d.title)} ${md(d.source_doi || "")}`));
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([lines.join("\n")], {type:"text/markdown;charset=utf-8"}));
  link.download = `PaperOps-matrix-${localDay()}.md`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function renderMatrix(items, prepareReview) {
  const result = $("#comparison");
  result.innerHTML = `<div class="panel-head"><h2>原文对照 <small>${items.length} 篇</small></h2>
    <div class="actions"><button class="outline" id="download-matrix">导出 Markdown</button>
    <button class="primary" id="review-selected">${icon("spark")}带到工作台写综述</button></div></div>
    <p>点击章节核对原文。「未定位」表示未找到匹配摘录。发送综述请求前，请确认材料可以提供给模型。</p>
    <div class="scroll" tabindex="0"><table><thead><tr><th scope="col">维度</th>
    ${items.map(d => `<th scope="col"><button data-doc="${d.id}">${escape(d.title)} ${icon("arrow")}</button>${escape(d.source_doi)}</th>`).join("")}
    </tr></thead><tbody>${dimensions.map(([key, label]) =>
      `<tr><th scope="row">${label}</th>${items.map(doc => {
        const cell = doc.cells[key];
        return `<td>${cell ? `<p>${escape(cell.quote)}</p><button data-doc="${doc.id}" data-chunk="${cell.chunk_index}">
          ${escape(cell.section_title)} · #${cell.chunk_index}</button>` : "<span>未定位</span>"}</td>`;
      }).join("")}</tr>`).join("")}</tbody></table></div>`;
  result.hidden = false;
  $("#download-matrix").onclick = () => exportMatrix(items);
  $("#review-selected").onclick = () => prepareReview(items.map(d => d.id));
}

export function setupInsights(state, refresh, prepareReview, paperName) {
  const list = $("#reference-list");
  const compare = $("#compare");
  const result = $("#comparison");
  let version = 0;
  const selected = () => [...list.querySelectorAll("input:checked")].map(box => Number(box.value));

  function sync() {
    ++version;
    const count = selected().length;
    $("#picked").textContent = `已选 ${count} / 5`;
    for (const box of list.querySelectorAll("input")) box.disabled = count >= 5 && !box.checked;
    compare.disabled = count < 2 || count > 5;
    compare.textContent = "生成矩阵";
    result.hidden = true;
    result.replaceChildren();
  }

  list.onchange = sync;
  $("#add-reference").onclick = () => createDocument(state, refresh, "reference");
  compare.onclick = async () => {
    const id = ++version;
    const body = {paper_id: Number(state.paperId), document_ids: selected()};
    compare.disabled = true;
    compare.textContent = "正在提取…";
    result.hidden = true;
    try {
      const data = await api("/documents/compare", {method:"POST", body});
      if (version !== id || state.view !== "matrix") return;
      renderMatrix(data.items, prepareReview);
      result.scrollIntoView({block:"nearest"});
    } catch (error) {
      if (id === version) showError(error);
    } finally {
      if (version === id) {
        compare.disabled = false;
        compare.textContent = "生成矩阵";
      }
    }
  };

  return async function load() {
    const matrix = state.view === "matrix";
    const view = state.view;
    const scope = state.paperId;
    const previous = scope === list.dataset.scope ? selected() : [];
    if (matrix) {
      list.dataset.scope = scope;
      list.innerHTML = empty(scope ? "正在读取参考文献…" : "请先在顶部选择一个论文项目。");
      sync();
      if (!scope) return;
    } else {
      home(state, paperName);
    }
    const id = ++version;
    const current = () => version === id && view === state.view && scope === state.paperId;
    try {
      const {items} = await api("/documents", {filters:{paper_id:scope, doc_type:matrix ? "reference" : ""}});
      if (!current()) return;
      if (!matrix) return homeDocuments(items, paperName, !scope);
      list.innerHTML = items.slice().reverse().map(d => `<label>
        <input type="checkbox" value="${d.id}" ${previous.includes(d.id) ? "checked" : ""}>
        <span>${escape(d.title)}<span>${escape(d.source_doi || d.created_at.slice(0,10))} · ${d.chunk_count} 个片段</span></span>
      </label>`).join("") + (items.length < 2 ? `<p>还需导入 ${2 - items.length} 篇参考文献。可以上传 PDF、粘贴正文，或在<a href="#work">科研工作台</a>找文献。</p>` : "");
      sync();
    } catch (error) {
      if (!current()) return;
      if (matrix) list.innerHTML = empty("参考文献加载失败，请刷新重试。");
      else homeDocuments(null, paperName, !scope);
      showError(error);
    }
  };
}
