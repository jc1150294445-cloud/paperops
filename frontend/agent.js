import { api, backend, streamApi, profile } from "./api.js";
import { setupSkills, skillTag } from "./skills.js";
import { $, escape, icon, json, plane, showError, empty, isDeveloper, metricTags, notify } from "./ui.js";

const history = new Map();
const labels = {
  completed: "已完成", awaiting_confirmation: "待审批", failed: "失败",
  max_steps_exceeded: "达到步数上限", pending: "待审批", executed: "已执行", rejected: "已拒绝",
};
const statuses = status => `<span class="badge ${escape(status)}">${escape(labels[status] || status)}</span>`;

function trace(run) {
  const usage = run.usage || run;
  return `<details class="trace"><summary>工具轨迹 · ${run.tool_trace.length} 次调用 · ${usage.total_tokens} Token</summary>
    <p>${usage.steps_used} 步 · 输入 ${usage.prompt_tokens} / 输出 ${usage.completion_tokens} Token · ${usage.duration_ms} ms</p>
    ${run.tool_trace.map(item => `<strong>${escape(item.tool_name)}</strong> · ${item.duration_ms} ms
      ${json({参数: item.arguments, 摘要: item.result_summary})}`).join("")}</details>`;
}

function references(trace, context) {
  const badges = new Set();
  if (context?.reused && context.facts) {
    badges.add(`沿用实验 ${context.facts.run_code} · #${context.facts.id}`);
  }
  const sections = new Set(trace.flatMap(step =>
    (step.result_summary.sources || []).map(source => source.document_id)));
  for (const {tool_name, result_summary} of trace) {
    for (const item of result_summary.sources || []) {
      if (item.document_id) {
        const audit = context?.citations;
        if (audit && (audit.status !== "matched" ||
          !audit.matched.some(([doc, chunk]) => doc === item.document_id && chunk === item.chunk_index))) continue;
        const check = context?.verification;
        if (tool_name === "search_paper_docs" && check && (check.status === "blocked" ||
            !check.accepted?.some(([doc, chunk]) => doc === item.document_id && chunk === item.chunk_index))) continue;
        badges.add(`《${item.document_title}》· ${item.section_title || "正文"} #${item.chunk_index}`);
      } else if (tool_name === "list_experiments") badges.add(`实验 ${item.run_code} · #${item.id}`);
      else if (tool_name === "graph_neighbors") badges.add(`知识图谱 · ${item.relation}${item.inferred ? "（线索）" : ""}`);
      else if (tool_name === "list_tasks") badges.add(`任务 #${item.id} · ${item.title}`);
      else if (tool_name === "list_paper_docs" && !sections.has(item.id)) badges.add(`目录 · ${item.title}`);
    }
  }
  if (!badges.size) return "";
  const tags = Array.from(badges, label => `<span class="badge">${escape(label)}</span>`);
  return `<div class="sources">参考依据<div class="tags">${tags.slice(0, 4).join("")}</div>
    ${tags.length > 4 ? `<details><summary>另有 ${tags.length - 4} 条</summary>
      <div class="tags">${tags.slice(4).join("")}</div></details>` : ""}</div>`;
}

function fields(pairs) {
  return `<dl>${pairs.filter(([, value]) => value != null).map(([label, value]) =>
    `<dt>${label}</dt><dd>${escape(value || "清空")}</dd>`).join("")}</dl>`;
}

function experimentCard(item) {
  return `<h4>待记录实验 · ${escape(item.run_code)}</h4>
    ${fields([["所属论文", `#${item.paper_id}`], ["实验设置", item.setup_summary], ["结论", item.conclusion || null]])}
    <div class="tags">${metricTags(item.metrics)}</div>`;
}

function taskCard(item, editing = false) {
  const task = editing ? item : { priority: 2, task_type: "revision", ...item };
  const type = task.task_type === "revision" ? "论文修订" : task.task_type;
  const status = task.status === "done" ? "已完成" : task.status === "todo" ? "待办" : null;
  const link = task.experiment_id != null ? `#${task.experiment_id}` :
    editing && task.experiment_id === null ? "解除关联" : null;
  return fields([
    ["标题", task.title], ["优先级", task.priority && `P${task.priority}`], ["类型", type],
    ["截止日期", editing && task.due_date === null ? "取消截止日期" : task.due_date],
    ["内容", task.content], ["状态", status], ["来源", task.source_ref],
    ["所属论文", task.paper_id != null ? `#${task.paper_id}` : null], ["关联实验", link],
  ]);
}

function proposal(name, args) {
  if (name === "record_experiment_with_tasks") {
    return `${experimentCard(args.experiment)}<h4>将自动创建 ${args.tasks.length} 条关联任务</h4>
      <ol>${args.tasks.map(item => `<li>${taskCard(item)}</li>`).join("")}</ol>`;
  }
  if (name === "create_experiment") return experimentCard(args);
  if (name === "update_task") return `<h4>修改任务 #${escape(args.task_id)}</h4>${taskCard(args, true)}`;
  return `<h4>新建任务</h4>${taskCard(args)}`;
}

function decisionText({status, result, tool_name}) {
  if (status === "rejected") return "已拒绝，未写入任何记录。";
  if (status === "failed") return result?.error || "执行失败，请检查关联记录。";
  if (result?.experiment) return `已记录实验 ${result.experiment.run_code}，并创建 ${result.tasks.length} 条关联任务。`;
  if (result?.run_code) return `已记录实验 ${result.run_code}。`;
  return `已${tool_name === "update_task" ? "更新" : "创建"}任务「${result?.title}」。`;
}

function approval(action) {
  const pending = action.status === "pending";
  return `<section class="approval ${pending ? "pending" : ""}" data-action-id="${action.id}">
    <div class="row"><strong>${pending ? "请确认以下操作" : "审批结果"}</strong>${statuses(action.status)}</div>
    ${pending ? proposal(action.tool_name, action.arguments) : `<p>${escape(decisionText(action))}</p>`}
    ${isDeveloper() ? `<details><summary>查看原始参数 JSON</summary>${json(action.arguments)}</details>
      ${!pending && action.result && Object.keys(action.result).length
        ? `<details><summary>查看执行结果 JSON</summary>${json(action.result)}</details>` : ""}` : ""}
    ${pending ? `<div class="actions"><button class="outline" data-decision="no">拒绝</button>
      <button class="primary" data-decision="yes">批准执行</button></div>` : ""}
    </section>`;
}

function teamSummary(team) {
  if (!team) return "";
  if (team.actual === "single") return '<small>本轮由单 Agent 处理</small>';
  return `<div class="team-results">${team.agents.map(agent =>
    `<span class="badge">${agent.ok ? "✓" : "未完成"} ${escape(agent.label)}
      ${isDeveloper() ? ` · ${agent.calls} 次 · ${agent.total_tokens} Token · ${agent.duration_ms} ms` : ""}</span>`
  ).join("")}</div>`;
}

function citations(items) {
  if (!items.length) return "";
  const cards = items.map(item => {
    const meta = [item.year, item.venue, item.authors.join(", ")].filter(Boolean).join(" · ");
    const doi = encodeURIComponent(item.doi).replaceAll("%2F", "/");
    return `<article class="citation">
      <label class="pick-paper"><input type="checkbox" value="${escape(item.doi)}"><strong>${escape(item.title)}</strong></label>
      <small>${escape(meta)}</small>
      <a href="https://doi.org/${escape(doi)}" target="_blank" rel="noopener noreferrer">DOI · ${escape(item.doi)} ↗</a>
      <small role="status"></small>
    </article>`;
  }).join("");
  return `<div class="citation-list">${cards}
    <div class="import-actions">
      <button type="button" data-pick>全选</button>
      <button type="button" data-import class="primary">下载并加入知识库</button>
    </div>
    <small role="status">勾选后导入可用的开放全文，可能是预印本。</small></div>`;
}

function setupImports(state) {
  document.addEventListener("click", async event => {
    const button = event.target.closest("[data-import], [data-pick]");
    if (!button) return;
    const group = button.closest(".citation-list");
    const boxes = [...group.querySelectorAll('input[type="checkbox"]')];
    const selected = boxes.filter(box => box.checked);
    if (button.hasAttribute("data-pick")) {
      boxes.forEach(box => box.checked = selected.length !== boxes.length);
      return;
    }
    const info = group.querySelector(":scope > small");
    const paper = state.papers.find(row => String(row.id) === String(state.paperId));
    if (!selected.length) { info.textContent = "请先勾选文献。"; return; }
    if (!paper) { info.textContent = "请先在顶部选择目标论文，再导入。"; return; }
    const names = selected.map(box => box.nextElementSibling.textContent);
    if (!confirm(`将 ${selected.length} 篇加入「${paper.code}」？\n\n${names.join("\n")}\n\n将向 OpenAlex 查询 DOI，下载开放 PDF 并保存解析文本。`)) return;
    const controls = group.querySelectorAll("input,button");
    controls.forEach(el => el.disabled = true);
    info.textContent = "正在提交后台导入…";
    try {
      const result = await api("/documents/literature/jobs", {
        method: "POST", body: { paper_id: paper.id, dois: selected.map(box => box.value), approved: true },
      });
      for (const box of selected) box.checked = false;
      info.textContent = `${paper.code} · 已提交 ${result.job_ids.length} 项，可关闭网页。请在「论文文档」查看后台进度。`;
    } catch (error) {
      info.textContent = error.message;
    } finally {
      controls.forEach(el => el.disabled = false);
    }
  });
}

function setupLookup() {
  const dialog = $("#lookup");
  const results = $("#lookup-results");
  $("#keyword-search").onclick = () => dialog.showModal();
  $("#close-lookup").onclick = () => dialog.close();
  $("#lookup-form").onsubmit = async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const submit = form.querySelector(".primary");
    if (submit.disabled) return;
    submit.disabled = true;
    results.textContent = "正在检索…";
    const body = { query: form.elements.query.value.trim() };
    const doi = body.query.replace(/^https:\/\/doi\.org\//i, "");
    if (/^10\.\d{4,9}\/\S+$/.test(doi)) {
      results.innerHTML = citations([{ title: "按 DOI 获取开放全文", doi, authors: [] }]);
      submit.disabled = false;
      return;
    }
    if (form.elements.year.value) body.from_year = Number(form.elements.year.value);
    try {
      const { items } = await api("/documents/literature", { method: "POST", body });
      results.innerHTML = citations(items) || "没有匹配题录，请尝试英文关键词。";
    } catch (error) {
      results.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  };
}

function evidenceNote(meta) {
  const check = meta?.verification;
  const revision = meta?.revision_reason;
  const reviews = meta?.critic || [];
  const facts = meta?.fact_checks || [];
  const recovery = meta?.recovery || [];
  const stopped = meta?.budget?.stop;
  if (!check && !revision && !reviews.length && !facts.length && !recovery.length && !stopped) return "";
  const rows = (check?.rounds || []).map((round, i) => {
    const outcome = round.missing.length ? "缺少 " + round.missing.join("、") : "已覆盖检索条件";
    return `<li>${i ? "补查 " + i : "首次检索"} · ${round.accepted} 个匹配片段 · ${escape(outcome)}</li>`;
  });
  if (check?.cross_language) rows.push("<li>结合精排结果核对跨语种原文</li>");
  if (revision && !reviews.some(r => r.status === "rejected")) rows.push(`<li>计划检查 · ${escape(revision)}</li>`);
  for (const fact of facts) {
    const result = fact.issues.length ? fact.issues.join("；") : "一致";
    rows.push(`<li>第 ${Number(fact.round)} 版 · 核对 ${Number(fact.checked)} 个数值 · ${escape(result)}</li>`);
  }
  for (const review of reviews) {
    const note = review.status === "passed" ? "通过" : review.issues.join("；");
    const added = review.added == null ? "" : ` · 新增 ${Number(review.added)} 条依据`;
    rows.push(`<li>第 ${Number(review.round)} 版独立审查 · ${escape(note)}${added}</li>`);
  }
  for (const note of recovery) rows.push(`<li>自动修复 · ${escape(note)}</li>`);
  if (stopped) rows.push(`<li>${escape(stopped)}</li>`);
  const label = stopped ? "本轮规划已暂停" : reviews.length ? (reviews.at(-1).status === "passed" ? "独立审查通过" : "计划未通过独立审查") :
    recovery.length ? "查看修复记录" : check?.status === "blocked" ? "证据不足，已暂停" :
    check?.status === "recovered" ? `已补查 ${check.retries} 次${revision ? " · 已复核计划" : ""}` :
    revision ? "已复核计划" : "已检查原文匹配情况";
  return rows.length ? `<details class="plan-note"><summary>${label}</summary><ol>${rows.join("")}</ol></details>` : "";
}

function citationNote(audit) {
  if (!audit) return "";
  const note = audit.status === "blocked" ? "这次的引用没有全部核对上"
    : audit.status === "matched" ? `已核对 ${audit.matched.length} 处引用位置 · 结论需对照原文确认`
    : "未标出可核对的原文出处";
  const nli = audit.nli;
  const message = {
    supported: "已检查的陈述与所引原文相符",
    conflict: "发现可能与原文矛盾的陈述",
    uncertain: "部分陈述仍需对照原文核实",
    unavailable: "语义模型暂不可用，仅完成规则检查",
    disabled: "语义核验已关闭",
    unchecked: "本次引用未做语义核验",
  }[nli?.status];
  return `<small class="citation-note">${escape(note)}${message ? "<br>" + escape(message) : ""}</small>`;
}

function refillButton(index) {
  return index == null ? "" : `<button class="refill" type="button" data-refill="${index}">${icon("edit")}填回问题</button>`;
}

function interrupted(item, index) {
  const note = item.text ? "连接中断了，以上是已收到的部分内容。可以刷新页面查看是否保存了完整回复。"
    : item.error.replace(/\s*X-Request-ID:.*$/, "") + " 原问题已保留，可以编辑后再发。";
  return `<div class="reply"><b>${icon("spark")} PaperOps Agent</b>
    ${item.text ? `<p>${escape(item.text)}</p>` : ""}<p>${escape(note)}</p>${refillButton(index)}
    ${isDeveloper() ? `<small>${escape(item.error)}</small>` : ""}</div>`;
}

function answer(run, index) {
  const meta = run.context_meta;
  const partial = meta?.fallback;
  const retry = partial || run.status === "failed" || meta?.citations?.status === "blocked";
  const output = run.answer || run.final_answer || run.error_message || "这次没有收到完整的回答。请稍后再试。";
  return `<div class="reply"><b>${icon("spark")} PaperOps Agent ${skillTag(meta?.skill)}</b>
    <p>${escape(output)}</p>
    ${retry ? refillButton(index) : ""}
    ${(run.answer || run.final_answer) && !partial && !retry ? '<button data-save-note class="subtle">摘录到项目记忆</button>' : ""}
    ${citations(run.tool_trace.find(step => step.tool_name === "search_literature")?.result_summary.sources || [])}
    ${run.context_meta?.mode === "review" && run.context_meta.team ? '<button type="button" data-export-review>导出 Markdown</button>' : ""}
    ${run.context_meta?.plan ? `<details class="plan-note"><summary>${escape(run.context_meta.plan.label)} · 查看依据</summary>
      ${escape(run.context_meta.plan.reason)}<br>${run.context_meta.plan.steps.map(escape).join(" → ")}</details>` : ""}
    ${run.context_meta?.routing?.escalated ? "<small>首次校验未通过，已升级审查流程</small>" : ""}
    ${run.context_meta?.memory_ids?.length ? `<small>已参考 ${run.context_meta.memory_ids.length} 条项目记忆</small>` : ""}
    ${partial ? "" : citationNote(meta?.citations)}
    ${evidenceNote(run.context_meta)}
    ${teamSummary(meta?.team)}${partial ? "" : references(run.tool_trace, meta)}
    ${isDeveloper() && run.context_meta?.mode ? `<details class="trace"><summary>上下文 · ${escape(run.context_meta.label)} · ${run.context_meta.history_turns} 轮历史</summary>
      ${json(run.context_meta)}</details>` : ""}
    ${isDeveloper() ? trace(run) : ""}
    ${run.context_meta?.window && run.pending_actions.length ? `<ol class="plan-calendar">${run.pending_actions.map(action =>
      `<li><time>${escape(action.arguments.due_date)}</time><strong>${escape(action.arguments.title)}</strong>
      <span>${escape(action.arguments.content)}</span></li>`).join("")}</ol>` : ""}
    ${run.pending_actions.map(approval).join("")}</div>`;
}

function liveReply(item) {
  if (item.text) {
    return `<div class="reply"><b>${icon("spark")} PaperOps Agent</b>
      <p class="typing">${escape(item.text)}</p></div>`;
  }
  const progress = item.progress.map(step => {
    if (step.role) {
      const status = step.ok == null ? "正在" : step.ok ? "✓ " : "未完成 · ";
      const usage = isDeveloper() && step.duration_ms != null ? ` · ${step.total_tokens} Token · ${step.duration_ms} ms` : "";
      return `<span>${status}${escape(step.label)}${usage}</span>`;
    }
    const timing = step.duration_ms == null ? "" : ` · ${step.duration_ms} ms`;
    const debug = isDeveloper() ? `<code>${escape(step.tool_name)}${escape(timing)}</code>` : "";
    const status = step.ok === false ? "（未完成）" : "";
    return `<span>${escape(step.label)}${status}${debug}</span>`;
  });
  if (item.route) {
    const debug = isDeveloper() ? ` · ${escape(item.route.mode)}` : "";
    progress.unshift(`<span>${escape(item.route.routing?.label || item.route.label)}${debug}</span>`);
    if (item.route.skill) progress.unshift(skillTag(item.route.skill));
  }
  if (!progress.length || item.thinking) progress.push("<span>正在分析问题</span>");
  return `<div class="progress-line" role="status">${progress.join(" → ")}…</div>`;
}

const demoSteps = [
  ["查数据", "查询 R61 的南向提升是多少"],
  ["找依据", "结合审稿意见分析 R61 的南向结果，引用原文并区分已知事实和待验证原因"],
  ["定任务", "结合审稿意见和 R61 制定下周南向复核计划，只提一条任务，列出验收条件"],
];

function welcome(paper, experiments) {
  const topic = paper?.code || "全部论文";
  const example = experiments.find(e => e.paper_id === paper?.id && e.run_code === "R61")
    || experiments.findLast(e => e.paper_id === paper?.id && /^R\d+(?:-R?\d+)?$/i.test(e.run_code));
  const prompts = [
    ["chart", `汇总 ${topic} 的实验与待办`],
    ["flask", example ? `查询 ${example.run_code} 的实验指标` : "列出高优先级待办"],
    ["tasks", example ? `结合审稿意见和 ${example.run_code} 制定下周复核计划，列出验收条件` : "审稿人提出了哪些修改要求？请标明原文出处"],
    ...(example ? [["graph", `用知识图谱查看 ${example.run_code} 关联的文档和任务，区分记录与线索`]] : []),
    ["file", "帮我找近三年时空图神经网络预测交通流的论文"],
  ];
  return `<div class="welcome">${plane}
    <h3>今天想研究什么？</h3>
    <p>${paper ? "查实验、核对原文，再把下一步变成任务。" : "先在顶部选择论文，或到「论文与实验」新建论文。"}</p>
    <button class="subtle" type="button" data-guide>第一次使用？查看学生指南与三分钟演示</button>
    <div class="prompts">${prompts.map(([symbol, prompt]) =>
      `<button data-prompt="${escape(prompt)}">${icon(symbol)}<span>${escape(prompt)}</span>${icon("arrow")}</button>`
    ).join("")}</div></div>`;
}

function storageKey(key) {
  return `paperops.conversation:${backend}:${profile.id}:${key || "all"}`;
}

function thread(key) {
  if (!history.has(key)) {
    const saved = localStorage.getItem(storageKey(key));
    history.set(key, { id: saved || crypto.randomUUID(), items: [], draft: "", waiting: false,
      restore: Boolean(saved) });
  }
  return history.get(key);
}

export function setupAgent(state, refresh) {
  const composer = $("#composer");
  const message = $("#message");
  const conversation = $("#conversation");
  const current = () => state.papers.find(item => String(item.id) === state.paperId);
  let activeKey;
  const modes = composer.querySelectorAll("[data-mode]");
  let agentMode = "auto";
  setupLookup();
  setupImports(state);
  const placeholder = message.placeholder;
  $("#topic-example").onclick = () => {
    message.value = "帮我找 2023 年以来用时空图神经网络做交通流预测的 5 篇论文";
    message.dispatchEvent(new Event("input"));
    message.focus();
  };
  let revision = 0;
  function fillExample(text) {
    if (message.value.trim() && message.value !== text && !confirm("用示例替换当前未发送的草稿？")) return;
    message.value = text;
    message.oninput();
    message.focus();
  }
  $("#review-example").onclick = () => fillExample("请对比所选论文的方法创新、实验数据集、评价指标与局限，指出值得验证的研究方向。");
  const skills = setupSkills(id => {
    clearPlan();
    if (id === "literature-review") {
      if (agentMode !== "review") selectMode("review");
    } else if (!id || (id !== "off" && ["review", "literature"].includes(agentMode))) {
      selectMode("auto");
    }
    message.focus();
  }, fillExample);
  async function listReferences(ids = []) {
    const version = ++revision;
    const list = $("#review-list");
    $("#review-feedback").textContent = "";
    list.textContent = "正在读取参考文献…";
    if (!state.paperId) {
      list.textContent = "请先在顶部选择目标论文，再点击文献综述。";
      return;
    }
    try {
      const {items} = await api("/documents", { filters: {paper_id: state.paperId, doc_type: "reference"} });
      if (version !== revision) return;
      list.innerHTML = items.length < 2 ? "请先通过找文献或论文文档导入至少两篇参考文献。" :
        items.map(doc => `<label class="pick-paper"><input type="checkbox" value="${doc.id}" ${ids.includes(doc.id) ? "checked" : ""}>
          <span>${escape(doc.title)} · ${doc.chunk_count} 个片段</span></label>`).join("");
    } catch (error) {
      if (version === revision) list.textContent = error.message;
    }
  }
  $("#review-list").addEventListener("change", () => {
    $("#review-feedback").textContent = "";
  });
  const preview = $("#preview-plan");
  const plan = $("#query-plan");
  let ticket = 0;
  function clearPlan() {
    ticket++;
    plan.hidden = true;
    preview.disabled = false;
  }
  composer.addEventListener("input", clearPlan);
  function selectMode(mode, ids = []) {
    clearPlan();
    if (skills.name && skills.name !== "off" &&
        (mode === "literature" || (mode === "review") !== (skills.name === "literature-review"))) {
      skills.clear();
    }
    $("#review-picker").hidden = mode !== "review";
    if (mode === "review") listReferences(ids);
    $("#discovery").hidden = mode !== "literature";
    message.placeholder = mode === "review" ? "想比较哪些方法或实验？" : mode === "literature" ? "描述方向、年份和期望篇数…" : placeholder;
    agentMode = mode;
    for (const button of modes) button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    $("#mode-hint").textContent = mode === "auto" ? "按问题选择资料与分工" : mode === "review" ? "方法对比 · 实证分析 · 综述核验" : mode === "literature" ? "公开题录" : mode === "multi" ? "按需协作 · 可能消耗更多额度" : "日常问答";
  }
  selectMode(agentMode);
  for (const button of modes) button.onclick = () => selectMode(button.dataset.mode);

  async function restore(key, chat) {
    chat.restore = false;
    chat.waiting = true;
    try {
      const result = await api(`/agent/conversations/${encodeURIComponent(chat.id)}`, { filters: { paper_id: key } });
      chat.items = result.items.map(run => ({ question: run.user_message, run }));
    } catch (error) {
      showError(error);
    } finally {
      chat.waiting = false;
      if (key === state.paperId) render();
    }
  }

  function render() {
    const key = state.paperId;
    const chat = thread(key);
    if (chat.restore) restore(key, chat);
    const paper = current();
    $("#context").textContent = paper?.code || "全部论文";
    $("#new-chat").disabled = chat.waiting;
    composer.querySelector(".send").disabled = chat.waiting;
    for (const button of modes) button.disabled = chat.waiting;
    skills.disable(chat.waiting);
    if (activeKey !== key && activeKey !== undefined) {
      skills.clear();
      if (["review", "literature"].includes(agentMode)) selectMode("auto");
    }
    if (activeKey !== key) {
      clearPlan();
      message.value = chat.draft;
    }
    activeKey = key;
    conversation.innerHTML = chat.items.length ? chat.items.map((item, index) =>
      `<div class="question">${escape(item.question)}</div>
       ${item.run ? answer(item.run, index) : item.error ? interrupted(item, index) :
        `<div class="live">${liveReply(item)}</div>`}`
    ).join("") : welcome(paper, state.experiments);
    if (chat.items.length) {
      const questions = conversation.querySelectorAll(".question");
      const question = questions[questions.length - 1];
      // 粘贴长篇原文后直接定位到回复，避免整屏只剩下用户问题。
      const target = question.offsetHeight > conversation.clientHeight / 2
        ? question.nextElementSibling : question;
      conversation.scrollTop += target.getBoundingClientRect().top - conversation.getBoundingClientRect().top - 15;
    }
  }

  const guide = $("#guide");
  function openGuide() {
    const paper = current();
    const ready = paper?.code === "VISION-DEMO" && state.experiments.some(e =>
      e.paper_id === paper.id && e.run_code === "R61");
    $("#guide-hint").textContent = ready
      ? "已选 VISION-DEMO。请先确认示例审稿意见仍在。以下按钮只填入问题，不自动发送。"
      : "在顶部选择 VISION-DEMO，确认有 R61 实验和示例审稿意见后再打开指南。";
    $("#guide-prompts").innerHTML = demoSteps.map(([name, prompt], i) =>
      `<button type="button" data-step="${i}" ${!ready || thread(state.paperId).waiting ? "disabled" : ""}>
        <strong>${escape(name)}</strong><span>${escape(prompt)}</span></button>`).join("");
    guide.showModal();
  }
  $("#show-guide").onclick = openGuide;
  guide.onclick = event => {
    if (event.target.closest("a")) guide.close();
    const step = event.target.closest("button[data-step]");
    if (!step || step.disabled || current()?.code !== "VISION-DEMO" || thread(state.paperId).waiting) return;
    if (message.value.trim() && !confirm("用演示问题替换当前未发送的草稿？")) return;
    guide.close();
    skills.clear();
    location.hash = "work";
    selectMode("auto");
    message.value = demoSteps[Number(step.dataset.step)][1];
    message.oninput();
    message.focus();
  };

  $("#new-chat").onclick = () => {
    clearPlan();
    skills.clear();
    if (agentMode === "review") selectMode("auto");
    localStorage.removeItem(storageKey(state.paperId));
    history.delete(state.paperId);
    message.value = "";
    render();
    message.focus();
  };
  message.oninput = () => {
    clearPlan();
    thread(state.paperId).draft = message.value;
  };
  message.onkeydown = event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      composer.requestSubmit();
    }
  };
  conversation.onclick = event => {
    if (event.target.closest("[data-guide]")) return openGuide();
    const refill = event.target.closest("[data-refill]");
    if (refill) {
      const chat = thread(state.paperId);
      if (chat.waiting) return notify("请等当前回复结束后再填回问题。");
      const item = chat.items[Number(refill.dataset.refill)];
      if (!item || (message.value.trim() && !confirm("用原问题替换当前未发送的草稿？"))) return;
      const meta = item.run?.context_meta;
      const ids = item.ids || item.run?.tool_trace.find(s => s.tool_name === "review_sources")?.arguments.document_ids || [];
      const mode = item.mode || (meta?.mode === "review" ? "review" : "auto");
      // 填回只恢复草稿，联网检索仍须重新确认。
      skills.restore(item.skill || (meta?.skill?.source === "manual" ? meta.skill : null));
      selectMode(mode === "literature" ? "auto" : mode, ids);
      message.value = item.question;
      message.oninput();
      message.focus();
      return;
    }
    if (event.target.closest("[data-export-review]")) {
      const text = event.target.closest(".reply").querySelector("p").textContent;
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([text], {type: "text/markdown;charset=utf-8"}));
      link.download = "PaperOps-review.md";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      return;
    }
    const button = event.target.closest("[data-prompt]");
    if (!button) return;
    clearPlan();
    message.value = button.dataset.prompt;
    message.oninput();
    message.focus();
  };
  function requestBody() {
    const key = state.paperId;
    const chat = thread(key);
    const question = message.value.trim();
    if (!question || chat.waiting) return;
    const body = { message: question, agent_mode: agentMode, conversation_id: chat.id, paper_id: key ? Number(key) : null };
    if (skills.name) body.skill = skills.name;
    if (agentMode === "review") {
      $("#review-feedback").textContent = "";
      body.document_ids = [...$("#review-list").querySelectorAll("input:checked")].map(box => Number(box.value));
      if (!key || body.document_ids.length < 2 || body.document_ids.length > 5) {
        $("#review-feedback").textContent = "请选择目标论文和 2–5 篇参考文献。";
        return;
      }
    }
    return body;
  }
  preview.onclick = async () => {
    if (!message.reportValidity()) return;
    const body = requestBody();
    if (!body) return;
    const currentTicket = ++ticket;
    preview.disabled = true;
    plan.hidden = false;
    plan.textContent = "正在检查查询范围…";
    try {
      const data = await api("/agent/plan", {method: "POST", body});
      if (ticket !== currentTicket) return;
      const heading = data.label === data.skill?.label ? "" : `<strong>${escape(data.label)}</strong> · `;
      plan.innerHTML = `${skillTag(data.skill)} ${heading}${escape(data.reason)}
        <div>${data.steps.map(escape).join(" → ")}</div>
        ${data.roles?.length ? `<small>协作分工 · ${data.roles.map(escape).join(" / ")}</small>` : ""}
        <small>仅预览 · 未调用模型，未执行操作。发送后可能按需补查。</small>`;
    } catch (error) {
      if (ticket === currentTicket) plan.textContent = error.message;
    } finally {
      if (ticket === currentTicket) preview.disabled = false;
    }
  };
  composer.onsubmit = async event => {
    event.preventDefault();
    const body = requestBody();
    if (!body) return;
    clearPlan();
    const key = state.paperId;
    const chat = thread(key);
    const question = body.message;
    if (agentMode === "auto") {
      const currentTicket = ++ticket;
      const send = composer.querySelector(".send");
      if (send.disabled) return;
      send.disabled = true;
      try {
        const next = await api("/agent/plan", { method: "POST", body });
        if (currentTicket !== ticket || state.paperId !== key || state.view !== "work" || chat.waiting) return;
        if (next.route === "literature") {
          if (!confirm(`要联网找文献吗？模型会从本次问题提取关键词，发往 Crossref，不附带历史或本地文档。请勿输入敏感信息。\n\n${question}`)) return;
          body.agent_mode = "literature";
        } else if (next.route === "review") {
          selectMode("review");
          $("#review-feedback").textContent = "请勾选要对比的参考文献，再次发送。原问题已保留。";
          return;
        } else if (next.route === "planning" && !key) {
          plan.hidden = false;
          plan.textContent = "请先在顶部选择目标论文，再提交计划。";
          return;
        }
      } catch (error) {
        if (currentTicket === ticket) {
          plan.hidden = false;
          plan.textContent = error.message.replace(/\s*X-Request-ID:.*$/, "") + " 问题已留在输入框里。";
        }
        return;
      } finally {
        send.disabled = thread(state.paperId).waiting;
      }
    }
    localStorage.setItem(storageKey(key), chat.id);
    const item = { question, text: "", progress: [], thinking: true,
      skill: skills.current, mode: body.agent_mode, ids: body.document_ids };
    skills.clear();
    if (["review", "literature"].includes(agentMode)) selectMode("auto");
    chat.items.push(item);
    chat.waiting = true;
    chat.draft = message.value = "";
    render();
    try {
      item.run = await streamApi("/agent/chat/stream", body, async (event, data) => {
        if (event === "context") item.route = data;
        else if (event === "evidence" || event === "critic" || event === "fact_check" || event === "recovery" || event === "budget") {
          item.thinking = false;
          item.progress.push({label: data.label, tool_name: event});
        } else if (event === "agent_start") {
          item.thinking = false;
          item.progress.push(data);
        } else if (event === "agent_result") {
          const step = item.progress.find(entry => entry.role === data.role);
          if (step) Object.assign(step, data);
        } else if (event === "step") item.thinking = true;
        else if (event === "tool_start") {
          item.thinking = false;
          item.progress.push(data);
        } else if (event === "tool_result") Object.assign(item.progress.at(-1), data);
        else if (event === "answer_chunk") item.text += data.delta;
        else return;

        // 切换论文后只更新原会话的状态，不覆盖其他论文的对话。
        if (state.paperId !== key || state.view !== "work") return;
        const live = conversation.querySelector(".live");
        if (!live) return;
        const follow = conversation.scrollHeight - conversation.clientHeight - conversation.scrollTop < 65;
        const paragraph = live.querySelector(".typing");
        if (paragraph) paragraph.append(document.createTextNode(data.delta));
        else live.innerHTML = liveReply(item);
        if (follow) conversation.scrollTop = conversation.scrollHeight;
        // 合并到同一网络包的文本仍分帧显示，长回答逐步加速。
        if (event === "answer_chunk" && !document.hidden && item.text.length < 2400) {
          await new Promise(resolve => setTimeout(resolve, item.text.length < 640 ? 32 : 10));
        }
      });
    } catch (error) {
      item.error = error.message;
      if (key !== state.paperId || state.view !== "work") showError(error);
    } finally {
      chat.waiting = false;
      if (key === state.paperId) render();
      if (state.view === "audit") await loadRuns();
    }
  };

  document.addEventListener("click", async event => {
    const button = event.target.closest("[data-decision]");
    if (!button) return;
    const card = button.closest(".approval");
    const id = card.dataset.actionId;
    const buttons = card.querySelectorAll("button");
    buttons.forEach(control => control.disabled = true);
    try {
      const action = await api(`/agent/actions/${id}/confirm`, {
        method: "POST", body: { approved: button.dataset.decision === "yes" },
      });
      for (const chat of history.values()) {
        for (const item of chat.items) {
          const stored = item.run?.pending_actions.find(entry => entry.id === action.id);
          if (stored) Object.assign(stored, action);
        }
      }
      document.querySelectorAll(`[data-action-id="${id}"]`).forEach(node => {
        node.outerHTML = approval(action);
      });
      await refresh();
    } catch (error) {
      showError(error);
    } finally {
      buttons.forEach(control => control.disabled = false);
    }
  });
  function prepareReview(ids) {
    if (thread(state.paperId).waiting) {
      notify("请等待当前对话结束后再发起综述。");
      return;
    }
    if (message.value.trim() && !confirm("用文献对比问题替换当前未发送的草稿？")) return;
    location.hash = "work";
    skills.clear();
    selectMode("review", ids);
    message.value = "";
    $("#review-example").click();
    requestAnimationFrame(() => message.focus());
  }
  function prepareGraph(label) {
    const chat = thread(state.paperId);
    if (chat.waiting) return notify("请等待当前对话结束后再提问。");
    if (chat.draft.trim() && !confirm("用图谱问题替换当前未发送的草稿？")) return;
    location.hash = "work";
    skills.clear();
    selectMode("auto");
    message.value = `只读，用知识图谱查看“${label}”的关联记录，区分直接记录与文本线索。`;
    message.oninput();
    requestAnimationFrame(() => message.focus());
  }
  return { render, prepareReview, prepareGraph };
}

let auditVersion = 0;
export async function loadRuns() {
  if (!isDeveloper()) return;
  const version = ++auditVersion;
  const table = $("#runs");
  try {
    const data = await api("/agent/runs", { filters: { limit: $("#limit").value } });
    if (version !== auditVersion || !isDeveloper()) return;
    table.innerHTML = data.items.map(run => `<tr data-run="${run.id}">
      <td><button aria-expanded="false">${icon("right")}${escape(run.created_at)}</button></td>
      <td>${statuses(run.status)}</td><td><code>${escape(run.request_id)}</code></td>
      <td>${run.steps_used}</td><td>${run.total_tokens}</td><td>${run.duration_ms} ms</td>
      <td>${escape(run.model)}</td></tr>`).join("") ||
      `<tr><td colspan="7">${empty("尚无 Agent 运行记录")}</td></tr>`;
  } catch (error) {
    showError(error);
  }
}

$("#runs").onclick = async event => {
  const row = event.target.closest("[data-run]");
  if (!row) return;
  const control = row.querySelector("button");
  if (control.disabled) return;
  if (control.getAttribute("aria-expanded") === "true") {
    row.nextElementSibling.remove();
    control.setAttribute("aria-expanded", "false");
    return;
  }
  control.disabled = true;
  try {
    const run = await api(`/agent/runs/${row.dataset.run}`);
    if (!row.isConnected) return;
    control.setAttribute("aria-expanded", "true");
    row.insertAdjacentHTML("afterend", `<tr class="detail"><td colspan="7">
      <p>${escape(run.user_message)}</p>${answer(run)}</td></tr>`);
  } catch (error) {
    showError(error);
  } finally {
    control.disabled = false;
  }
};
$("#limit").onchange = loadRuns;
