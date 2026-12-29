import { api, manages } from "./api.js";
import { createDocument, removeRecord } from "./forms.js";
import { $, icon, escape, empty, showError, isDeveloper } from "./ui.js";

export function typeName(type) {
  if (type === "reference") return "参考文献";
  if (type === "review") return "审稿意见";
  if (type === "draft") return "论文草稿";
  return type;
}

function documentRow(doc, paper) {
  return `<div class="library-row">
    <span class="paper-icon">${icon("file")}</span>
    <div>
      <button class="doc-title" data-doc="${doc.id}">${escape(doc.title)}</button>
      <div class="tags"><span class="badge">${escape(typeName(doc.doc_type))}</span>
        <span>${escape(paper)}</span>
      </div>
      <time>${escape(doc.created_at)}</time>
      ${doc.source_doi ? `<div class="source-links">
        <a href="https://doi.org/${escape(encodeURIComponent(doc.source_doi).replaceAll("%2F", "/"))}" target="_blank" rel="noopener noreferrer">出版记录 ↗</a>
        ${doc.source_url?.startsWith("https://") ? `<a href="${escape(doc.source_url)}" target="_blank" rel="noopener noreferrer">全文 PDF ↗</a>` : ""}
        <span>${doc.chunk_count} 个片段</span></div>` : ""}
      <button class="doc-title open-outline" data-doc="${doc.id}">${doc.sections.length} 个章节 · 查看大纲 ${icon("arrow")}</button>
    </div>
    <button ${manages(doc.paper_id) ? "" : "hidden"} class="danger" data-remove-doc="${doc.id}" aria-label="删除文档" title="删除文档">${icon("trash")}</button>
  </div>`;
}

const strategies = {keyword:"关键词", vector:"E5 向量", hybrid:"混合召回", rerank:"BGE 精排"};

function hitRow(hit, paper) {
  return `<article class="hit">
    <div class="row"><span class="badge section-name">${escape(hit.section_title || "正文")}</span>
      <span>${escape(paper)} · 片段 #${hit.chunk_index}</span>
      <strong class="dev-only">${strategies[hit.retrieval] || strategies.keyword} ${hit.score.toFixed(4)}</strong></div>
    <blockquote>${escape(hit.snippet)}</blockquote>
    <div class="hit-links">${icon("file")}<span>${escape(hit.document_title)}</span>
      <button class="doc-title" data-doc="${hit.document_id}" data-chunk="${hit.chunk_index}">精读本节</button>
      <button class="doc-title" data-doc="${hit.document_id}" data-full>精读整篇 ${icon("arrow")}</button>
    </div>
  </article>`;
}

function openReader(doc, paper, target, full) {
  const reader = $("#reader");
  const text = $("#reader-text");
  const outline = $("#outline");
  let version = 0;
  $("#reader-title").textContent = doc.title;
  $("#reader-info").textContent = [paper, typeName(doc.doc_type), doc.sections.length + " 节", doc.created_at].join(" · ");
  outline.innerHTML = doc.sections.map((section, index) => `
    <button data-section="${index}" title="${escape(section.preview)}">
      <span>${String(index + 1).padStart(2, "0")}</span>${escape(section.section_title)}</button>`
  ).join("") + `<button data-section="-1">${icon("file")}精读整篇</button>`;

  async function read(index, focus) {
    const request = ++version;
    const section = doc.sections[index];
    text.scrollTop = 0;
    for (const link of outline.querySelectorAll("button")) {
      link.setAttribute("aria-pressed", String(Number(link.dataset.section) === index));
    }
    text.textContent = "正在读取原文…";
    try {
      const path = `/documents/${doc.id}`;
      if (!section) {
        const record = await api(path);
        if (request === version) text.textContent = record.content;
        return;
      }
      const first = section.start_chunk;
      const start = first + Math.floor(((focus ?? first) - first) / 10) * 10;
      const { items } = await api(path + "/chunks", {
        filters: { start_chunk: start, end_chunk: section.end_chunk },
      });
      if (request !== version) return;
      const end = items.at(-1).chunk_index;
      text.innerHTML = `<h3>${escape(section.section_title)}</h3>` +
        items.map(item => `<div class="passage" data-index="${item.chunk_index}">
          <small>片段 #${item.chunk_index}</small><p>${escape(item.content)}</p></div>`).join("") +
        `<div class="actions">
          ${start > first ? `<button data-page="${start - 10}">上一页</button>` : ""}
          ${end < section.end_chunk ? `<button data-page="${end + 1}">继续阅读 ${icon("arrow")}</button>` : ""}
        </div>`;
      text.onclick = event => {
        const page = event.target.closest("[data-page]");
        if (page) read(index, Number(page.dataset.page));
      };
      const selected = text.querySelector(`[data-index="${focus}"]`);
      if (selected) {
        selected.classList.add("highlighted");
        if (focus > start) selected.scrollIntoView({block: "start"});
      }
    } catch (error) {
      if (request === version) text.textContent = error.message;
    }
  }
  outline.onclick = event => {
    const button = event.target.closest("[data-section]");
    if (button) read(Number(button.dataset.section));
  };
  reader.onclose = () => { ++version; };
  reader.showModal();
  reader.scrollTop = outline.scrollTop = 0;
  const section = doc.sections.findIndex(s => s.start_chunk <= target && target <= s.end_chunk);
  read(full ? -1 : Math.max(0, section), target);
  outline.querySelector('[aria-pressed="true"]').scrollIntoView({block: "nearest"});
}

export function setupDocuments(state, refresh) {
  const form = $("#search-documents");
  const results = $("#hits");
  const list = $("#library");
  const reader = $("#reader");
  const paper = id => state.papers.find(item => item.id === id)?.code || "全部论文";
  let documents = [];
  let libraryVersion = 0;
  let queryVersion = 0;
  let statusVersion = 0;
  async function retrievalStatus() {
    const version = ++statusVersion;
    const target = $("#retrieval-state");
    target.textContent = "正在检查索引…";
    try {
      const info = await api("/documents/retrieval/status", {filters:{paper_id:state.paperId}});
      if (version !== statusVersion) return;
      for (const option of $("#retrieval-strategy").options) {
        option.disabled = !["auto","keyword"].includes(option.value) && (info.mode === "keyword" || (option.value === "rerank" && info.mode !== "rerank"));
      }
      if ($("#retrieval-strategy").selectedOptions[0]?.disabled) $("#retrieval-strategy").value = "auto";
      target.textContent = info.ready
        ? `默认 · ${strategies[info.mode]} · 已索引 ${info.indexed}/${info.total} 个片段`
        : "使用关键词检索 · 未启用本地向量索引";
    } catch (error) {
      if (version === statusVersion) target.textContent = error.message;
    }
  }
  $("#retrieval-strategy").onchange = resetResults;
  $("#verify-evidence").onchange = resetResults;

  async function loadLibrary() {
    const version = ++libraryVersion;
    const filters = { paper_id: state.paperId, doc_type: $("#document-type").value };
    list.innerHTML = empty("正在加载文档…");
    $("#doc-count").textContent = "";
    try {
      const data = await api("/documents", { filters });
      if (version !== libraryVersion) return;
      documents = data.items.reverse();
      $("#doc-count").textContent = data.total;
      list.innerHTML = documents.map(doc => documentRow(doc, paper(doc.paper_id))).join("") ||
        empty("当前范围暂无文档，可新建文档并粘贴原文。");
    } catch (error) {
      if (version !== libraryVersion) return;
      list.innerHTML = empty("文档加载失败，请刷新重试。");
      showError(error);
    }
  }

  function resetResults() {
    ++queryVersion;
    form.querySelector("button").disabled = false;
    results.innerHTML = empty("输入问题，查看相关原文和出处。");
  }

  form.onsubmit = async event => {
    event.preventDefault();
    const query = form.elements.query.value.trim();
    if (!query) {
      results.innerHTML = empty("请输入检索内容。");
      return;
    }
    const version = ++queryVersion;
    const body = { query, top_k: Number(form.elements.top_k.value) };
    if ($("#verify-evidence").checked) body.verify_evidence = true;
    if (isDeveloper()) body.strategy = $("#retrieval-strategy").value;
    if (state.paperId) body.paper_id = Number(state.paperId);
    form.querySelector("button").disabled = true;
    results.innerHTML = empty("正在检索…");
    try {
      const data = await api("/documents/search", { method: "POST", body });
      if (version !== queryVersion) return;
      retrievalStatus();
      const check = data.verification;
      const note = check?.status === "blocked" ? "没有片段满足筛选条件。可关闭严格筛选查看候选，或换用原文语言。"
        : check?.cross_language ? "发现跨语种匹配，请对照原文核实。"
        : check?.status === "recovered" ? "改写问题后找到相关片段，请对照原文核实。"
        : "以下片段符合筛选条件，请对照原文核实。";
      const rounds = check?.rounds.map((r,i) => (i ? "补查" : "初查") + " · 保留 " + r.accepted + "/" + r.candidates).join("　");
      const hits = data.items.map(hit => hitRow(hit, paper(hit.paper_id))).join("");
      results.innerHTML = (check ? `<div class="verification-note">${note}<small>${escape(rounds)}</small></div>` : "") +
        (hits || (check ? "" : empty("没有匹配片段，试试其他关键词或切换论文。")));
    } catch (error) {
      if (version !== queryVersion) return;
      results.innerHTML = empty("检索失败，请重试。");
      showError(error);
    } finally {
      if (version === queryVersion) form.querySelector("button").disabled = false;
    }
  };

  $("main").addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button) return;
    const { doc, removeDoc } = button.dataset;
    if (removeDoc) {
      const record = documents.find(item => item.id === Number(removeDoc));
      removeRecord(`/documents/${removeDoc}`, record.title, load);
    }
    if (doc) {
      const source = state.view;
      const scope = state.paperId;
      button.disabled = true;
      try {
        const record = await api(`/documents/${doc}/outline`);
        if (!button.isConnected || state.view !== source || scope !== state.paperId || reader.open) return;
        openReader(record, paper(record.paper_id), Number(button.dataset.chunk) || 1, button.hasAttribute("data-full"));
      } catch (error) {
        showError(error);
      } finally {
        button.disabled = false;
      }
    }
  });

  $("#reader-close").onclick = () => reader.close();
  $("#document-type").onchange = loadLibrary;
  $("#add-document").onclick = () => createDocument(state, async id => {
    $("#document-type").value = "";
    await refresh(id);
  });

  const panel = $("#imports");
  const jobs = $("#job-list");
  const labels = {queued: "等待中", running: "下载解析中", created: "已加入", existing: "已存在", failed: "失败"};
  let timer, jobVersion = 0;
  async function loadJobs(update = false) {
    clearTimeout(timer);
    const version = ++jobVersion;
    if (state.view !== "documents") return;
    const key = state.paperId;
    try {
      const {items} = await api("/documents/literature/jobs", {filters: {paper_id: key}});
      if (version !== jobVersion || state.view !== "documents" || state.paperId !== key) return;
      const active = items.filter(item => ["queued", "running"].includes(item.status)).length;
      const failures = items.filter(item => item.status === "failed").length;
      panel.hidden = !items.length;
      $("#job-count").textContent = `后台导入 · ${active} 待完成 · ${failures} 失败 · 显示 ${items.length} 项`;
      const previous = jobs.dataset.completed;
      jobs.dataset.completed = items.filter(item => item.status === "created").map(item => item.id).sort().join(",");
      if (update && jobs.dataset.completed !== previous) await loadLibrary();
      if (version !== jobVersion) return;
      jobs.innerHTML = items.map(item => `<div class="job-item">
        <span class="badge">${labels[item.status]}</span>
        <div>${escape(paper(item.paper_id))} · ${escape(item.doi)}
          <small>${escape(item.detail || "已提交")} · 尝试 ${item.attempts} 次</small></div>
        ${item.status === "failed" ? `<button type="button" data-retry="${item.id}">重试</button>` : ""}
      </div>`).join("");
      jobs.onclick = async event => {
        const button = event.target.closest("[data-retry]");
        if (!button) return;
        const row = items.find(item => item.id === Number(button.dataset.retry));
        if (!row || !confirm(`重新导入 ${row.doi} 到 ${paper(row.paper_id)}？`)) return;
        button.disabled = true;
        try {
          await api("/documents/literature/jobs", {method: "POST",
            body: {paper_id: row.paper_id, dois: [row.doi], approved: true}});
          await loadJobs(true);
        } catch (error) {
          showError(error);
          button.disabled = false;
        }
      };
      if (active) timer = setTimeout(() => loadJobs(true), 3000);
    } catch (error) {
      if (version === jobVersion && state.view === "documents") showError(error);
    }
  }

  function load() {
    retrievalStatus();
    panel.hidden = true;
    loadJobs();
    resetResults();
    $("#search-scope").textContent = paper(Number(state.paperId));
    return loadLibrary();
  }
  return load;
}
