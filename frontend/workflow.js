import { api } from "./api.js";
import { $, escape as esc, showError, empty } from "./ui.js";

const stages = {search:"检索题录", select:"筛选文献", import:"导入全文", compare:"对比原文",
  gap:"提炼问题", plan:"设计实验", approval:"确认任务", done:"已完成"};
const statuses = {queued:"排队中", running:"执行中", paused:"已暂停", failed:"需处理",
  waiting:"等待确认", completed:"已完成", cancelled:"已取消"};
const fields = {method:"方法", dataset:"数据", results:"结果", contribution:"贡献", limitations:"局限", excerpt:"摘录"};
const button = (id, text, kind = "outline") =>
  `<button type="button" class="${kind}" data-flow-action="${id}">${text}</button>`;
const status = f => f.pause_requested ? "当前步骤结束后暂停" : statuses[f.status];

function timeline(f) {
  const keys = Object.keys(stages).filter(k => f.source === "online" || !["search","import"].includes(k));
  return `<ol class="flow-path">${keys.map((k,i) => `<li class="${k === f.stage ? "now" : i < keys.indexOf(f.stage) ? "past" : ""}">
    <b>${i < keys.indexOf(f.stage) ? "✓" : i+1}</b>${stages[k]}</li>`).join("")}</ol>`;
}

function choose(f, docs) {
  const candidates = f.data.candidates || [];
  const existing = new Set(docs.map(d => d.source_doi?.toLowerCase()));
  const online = candidates.map((c,i) => {
    const saved = existing.has(c.doi.toLowerCase());
    const href = "https://doi.org/" + encodeURIComponent(c.doi).replaceAll("%2F","/");
    return `<div class="flow-option"><label><input type="checkbox" name="doi" value="${i}" ${saved ? "disabled" : ""}>
      <span>${esc(c.title)}<small>${esc([c.year,c.venue,...(c.authors || []).slice(0,2)].filter(Boolean).join(" · "))}</small>
      <small>${saved ? "已在库中，请在下方选择" : c.matched.length ? "标题匹配 " + esc(c.matched.join(" / ")) : "请核对相关性"}</small></span></label>
      <a href="${esc(href)}" target="_blank" rel="noopener noreferrer">DOI ↗</a></div>`;
  }).join("");
  return `<h3>选择 2–5 篇文献 <span id="flow-selected">已选 0 篇</span></h3>
    ${f.source === "online" ? `<p>检索词　${esc(f.data.query)} · 按标题关键词命中数排序</p>
      ${online || empty("没有可用题录。可以改用知识库文献，或更换研究方向重新检索。")}` : ""}
    <h4>项目知识库</h4>
    ${docs.map(d => `<div class="flow-option"><label><input name="doc" type="checkbox" value="${Number(d.id)}">
      <span>${esc(d.title)}<small>${Number(d.chunk_count)} 个片段</small></span></label></div>`).join("") ||
      '<p>暂无参考文献。请到 <a href="#documents">论文文档</a> 导入授权全文，类型选择「参考文献」。</p>'}
    <p>确认后，仅对选中的新题录尝试下载开放全文并入库。分析会将研究方向和所选文献的部分摘录发送给已配置的模型。</p>
    ${button("select","确认选文并分析","primary")}`;
}

function evidence(data) {
  if (!data.sources) return "";
  const groups = data.document_ids.map(id => {
    const rows = Object.entries(data.sources).filter(([,r]) => r.document_id === id);
    return `<article><b>${esc(rows[0]?.[1].title)}</b>
      ${rows.map(([key,r]) => `<div class="flow-quote ${data.gap?.refs.includes(key) ? "used" : ""}">
        <strong>${esc(key)} · ${fields[r.dimension]}</strong><p>${esc(r.quote)}</p>
        <small>${esc(r.section_title)} · 片段 #${Number(r.chunk_index)}</small></div>`).join("")}</article>`;
  });
  return `<details class="flow-comparison" ${data.plan ? "" : "open"}>
    <summary>对比 ${groups.length} 篇原文 · 高亮为问题依据</summary><div>${groups.join("")}</div></details>`;
}

function proposal(data) {
  const g = data.gap, p = data.plan;
  if (!g) return "";
  return `<div class="flow-gap"><b>待验证的研究问题</b><h3>${esc(g.question)}</h3>
    <p>${esc(g.rationale)}</p><small>依据 ${esc(g.refs.join(" · "))}　仅限所选材料，需人工核实</small></div>
    ${p ? `<h3>实验计划</h3><dl>${[["研究假设",p.hypothesis],["对照基线",p.baseline],["变量控制",p.variable],["评价标准",p.metric]]
      .map(([k,v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    <h3>${data.task_ids ? "已创建" : "拟创建"}的任务</h3>
    ${p.steps.map((s,i) => `<div class="flow-step"><b>${i+1}. ${esc(s.title)}</b>
      <span class="badge">P${Number(s.priority)}</span><p>${esc(s.deliverable)}</p></div>`).join("")}` : ""}`;
}

function render(f, docs) {
  const {stage, data, status:s} = f;
  const controls = [];
  if (["queued","running"].includes(s) && !f.pause_requested) controls.push(button("pause","暂停"));
  if (s === "paused") controls.push(button("resume","继续","primary"));
  if (s === "failed") controls.push(button("retry","重试本步骤","primary"));
  if (s === "waiting" && stage === "approval") controls.push(button("approve","批准创建任务","primary"));
  if (["failed","paused","waiting"].includes(s) && !["search","select"].includes(stage))
    controls.push(button("reselect","重新选文"));
  if (!["running","completed","cancelled"].includes(s)) controls.push(button("cancel","结束流程","danger"));
  if (data.plan) controls.push(button("export","导出计划"));
  return `<div class="row"><h2>${esc(f.topic)}</h2><span class="badge" role="status">${status(f)}</span></div>
    ${timeline(f)}
    ${s === "cancelled" ? "<p>流程已结束，已入库的文献仍然保留。</p>" : ""}
    ${s === "completed" ? '<a href="#tasks">到任务管理跟进实验 →</a>' : ""}
    ${data.dois?.length ? `<p>开放全文已导入 ${data.imported.length}/${data.dois.length} 篇
      ${stage === "import" ? " · 当前 DOI " + esc(data.dois[data.imported.length]) : ""}</p>` : ""}
    ${f.detail ? `<p class="flow-alert">${esc(f.detail)}</p>` : ""}
    ${s === "waiting" && stage === "select" ? choose(f, docs) : ""}
    ${evidence(data)}${proposal(data)}
    <div class="actions">${controls.join("")}</div>`;
}

function download(f) {
  const {gap,plan,sources} = f.data;
  const text = [f.topic, "待验证的研究问题",gap.question,gap.rationale,
    "研究假设",plan.hypothesis,"对照与变量",plan.baseline,plan.variable,"评价标准",plan.metric,
    ...plan.steps.map((s,i) => (i+1)+". "+s.title+" · P"+s.priority+"\n"+s.deliverable),
    "所选文献依据",...gap.refs.map(id => {
      const r = sources[id];
      return id+" 《"+r.title+"》 · "+r.section_title+" #"+r.chunk_index+"\n"+r.quote;
    })].join("\n\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text],{type:"text/plain;charset=utf-8"}));
  link.download = "PaperOps-workflow-"+f.id+".txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function setupFlows(state, refresh) {
  const form = $("#flow-create"), root = $("#flow-detail"), history = $("#flow-history");
  const selected = new Map();
  let current, timer, revision = 0, busy = false;
  const active = (paper, ticket) => ticket === revision && paper === state.paperId && state.view === "flows";
  function notice() {
    $("#flow-notice").textContent = form.elements.source.value === "online" ?
      "将研究方向交给模型提取关键词，再查询 Crossref。下载前由你选文。" : "从已有参考文献开始，选文确认后再调用模型。";
  }
  form.elements.source.onchange = notice;
  notice();
  function count() {
    const label = $("#flow-selected");
    if (!label) return;
    const n = root.querySelectorAll("input:checked").length;
    label.textContent = "已选 "+n+" 篇";
    root.querySelector('[data-flow-action="select"]').disabled = n < 2 || n > 5;
  }
  root.onchange = count;
  async function load(poll=false) {
    clearTimeout(timer);
    const ticket = ++revision, key = state.paperId;
    form.querySelector("button").disabled = !key || busy;
    if (!poll) {
      current = null;
      history.replaceChildren();
      root.innerHTML = empty(key ? "读取工作流…" : "请先在顶部选择一篇论文。");
    }
    if (!key) return;
    const filters = {paper_id:key};
    try {
      const {items} = await api("/workflows",{filters});
      if (!active(key,ticket)) return;
      const id = items.find(f => f.id === selected.get(key))?.id || items[0]?.id;
      history.innerHTML = items.map(f => `<button data-open-flow="${Number(f.id)}" aria-pressed="${f.id===id}">
        ${esc(f.topic)}<small>#${Number(f.id)} · ${stages[f.stage]} · ${status(f)}</small></button>`).join("") || empty("暂无工作流");
      if (!id) {
        root.innerHTML = '<h2>从研究方向到实验计划</h2><p>选择已有参考文献，或让 Agent 检索题录。对比原文后，系统会提出待验证问题和实验方案，批准后才创建任务。</p>';
        return;
      }
      selected.set(key,id);
      const f = await api("/workflows/"+id,{filters});
      if (!active(key,ticket)) return;
      const docs = f.stage === "select" && f.status === "waiting"
        ? (await api("/documents",{filters:{paper_id:key,doc_type:"reference"}})).items : [];
      if (!active(key,ticket)) return;
      if (!poll || current?.version !== f.version || current?.id !== id) {
        current = f;
        root.innerHTML = render(f, docs);
        count();
      }
      if (["queued","running"].includes(f.status)) timer = setTimeout(() => {
        if (active(key,ticket)) load(true);
      }, 1800);
    } catch (error) {
      if (active(key,ticket)) {
        current = null;
        root.innerHTML = empty("暂时无法读取，请点击顶部刷新。");
        showError(error);
      }
    }
  }
  history.onclick = e => {
    const b = e.target.closest("[data-open-flow]");
    if (b && !busy) { selected.set(state.paperId,Number(b.dataset.openFlow)); load(); }
  };
  async function submit(path,body) {
    if (busy) return;
    busy = true;
    clearTimeout(timer);
    ++revision;
    const key = state.paperId;
    form.querySelector("button").disabled = true;
    try {
      const result = await api(path,{method:"POST",body,filters:path==="/workflows"?{}:{paper_id:key}});
      selected.set(key,result.id);
      if (key === state.paperId && state.view === "flows") {
        if (path === "/workflows") form.elements.topic.value = "";
        if (result.status === "completed") await refresh();
        else await load();
      }
    } catch (error) {
      showError(error);
      if (key === state.paperId && state.view === "flows") await load();
    } finally {
      busy = false;
      form.querySelector("button").disabled = !state.paperId;
    }
  }
  form.onsubmit = e => {
    e.preventDefault();
    const topic = form.elements.topic.value.trim(), source = form.elements.source.value;
    if (!state.paperId || !topic) return;
    if (source === "online" && !confirm("允许将本次研究方向发送给模型并用关键词查询 Crossref 吗？")) return;
    submit("/workflows",{topic,source,paper_id:Number(state.paperId),approved:true});
  };
  root.onclick = e => {
    const action = e.target.closest("[data-flow-action]")?.dataset.flowAction;
    if (!action || !current || busy || Number(state.paperId)!==current.paper_id) return;
    if (action === "export") return download(current);
    const body = {action,version:current.version};
    if (action === "select") {
      body.document_ids = [...root.querySelectorAll('[name="doc"]:checked')].map(el=>Number(el.value));
      body.dois = [...root.querySelectorAll('[name="doi"]:checked')].map(el=>current.data.candidates[Number(el.value)].doi);
      if (!confirm((body.dois.length ? "将下载所选开放全文并保存。" : "")+"确认将研究方向和所选原文摘录交给模型分析吗？")) return;
      body.approved = true;
    }
    if (action === "approve") {
      if (!confirm("确认向当前论文添加 "+current.data.plan.steps.length+" 条实验任务吗？")) return;
      body.approved = true;
    }
    if (["cancel","reselect"].includes(action) && !confirm("确定结束当前分析吗？已入库文献会保留。")) return;
    submit("/workflows/"+current.id+"/actions",body);
  };
  return () => load();
}
