import { api } from "./api.js";
import { $, escape, empty, metricTags, notify, showError, UserError } from "./ui.js";
import { localDay } from "./planner.js";
import { createDocument } from "./forms.js";

const samples = [
  {
    title: "Deep Residual Learning for Image Recognition · 阅读笔记",
    text: `## 来源
He 等，CVPR 2016。以下为公开论文的中文阅读笔记，非论文原文。
https://openaccess.thecvf.com/content_cvpr_2016/papers/He_Deep_Residual_Learning_CVPR_2016_paper.pdf
## 研究方法
残差块学习相对输入的变化，再通过捷径连接与输入相加。
## 数据集
论文在 ImageNet 和 CIFAR-10 等数据集上分析网络深度。
## 实验结果
作者观察到深层残差网络比相应的普通网络更容易优化。
## 贡献
将深层网络优化问题重新表达为残差学习。`,
  },
  {
    title: "Going Deeper with Convolutions · 阅读笔记",
    text: `## 来源
Szegedy 等，CVPR 2015。以下为公开论文的中文阅读笔记，非论文原文。
https://openaccess.thecvf.com/content_cvpr_2015/papers/Szegedy_Going_Deeper_With_2015_CVPR_paper.pdf
## 研究方法
Inception 模块并行使用不同尺度的卷积和池化，通过降维控制计算量。
## 数据集
作者在 ILSVRC 2014 图像分类和目标检测任务上验证网络。
## 实验结果
论文报告了 GoogLeNet 在分类与检测两项挑战上的表现。
## 贡献
在给定计算预算下共同扩展网络宽度和深度。`,
  },
];

function download(name, text, type) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], {type: type + ";charset=utf-8"}));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function setupCSV(state, refresh) {
  const box = $("#csv-box");
  const input = $("#csv-file");
  const preview = $("#csv-preview");
  const save = $("#csv-confirm");
  let paper, payload, sequence = 0;
  $("#csv-template").onclick = () => download("PaperOps-example.csv",
    "\uFEFF实验编号,实验设置,结论,RMSE,accuracy\r\nR71,模拟基线,教学数据,2.4,84%\r\nR72,模拟对照,教学数据,2.1,86%", "text/csv");
  $("#csv-open").onclick = () => {
    paper = state.paperId;
    if (!paper) return notify("请先在顶部选择目标论文。");
    $("#csv-target").textContent = "导入到 " + state.papers.find(p => String(p.id) === paper).code;
    input.value = "";
    payload = null;
    save.disabled = true;
    preview.replaceChildren();
    box.showModal();
  };
  box.oncancel = event => { if (input.disabled) event.preventDefault(); };
  $("#csv-close").onclick = () => box.close();
  box.onclose = () => { sequence++; payload = null; };
  input.onchange = async () => {
    const ticket = ++sequence;
    const file = input.files[0];
    save.disabled = true;
    payload = null;
    preview.textContent = "";
    if (!file) return;
    preview.textContent = "正在校验…";
    try {
      if (file.size > 1048576) throw new UserError("文件不能超过 1 MiB。");
      const bytes = await file.arrayBuffer();
      let text;
      try { text = new TextDecoder("utf-8", {fatal:true}).decode(bytes); }
      catch { text = new TextDecoder("gb18030", {fatal:true}).decode(bytes); }
      if (ticket !== sequence) return;
      const body = {paper_id:Number(paper), text};
      const data = await api("/experiments/csv", {method:"POST", body});
      if (ticket !== sequence) return;
      preview.innerHTML = `<strong>共 ${data.total} 条 · 预览前 ${data.preview.length} 条</strong>` +
        data.preview.map(r => `<article><b>${escape(r.run_code)}</b>　${escape(r.setup_summary)}
          <p>${escape(r.conclusion)}</p><div class="tags">${metricTags(r.metrics)}</div></article>`).join("");
      payload = body;
      save.disabled = false;
    } catch (error) {
      if (ticket === sequence) preview.textContent = error instanceof UserError ? error.message : "请检查文件内容和字符编码。";
    }
  };
  save.onclick = async () => {
    if (!payload || state.paperId !== paper) return;
    save.disabled = input.disabled = $("#csv-close").disabled = true;
    try {
      const data = await api("/experiments/csv", {method:"POST", body:{...payload, confirm:true}});
      box.close();
      notify(`已导入 ${data.imported} 条实验。`);
      await refresh(paper);
    } catch (error) {
      preview.textContent = error.message;
    } finally {
      input.disabled = $("#csv-close").disabled = false;
    }
  };
}

export function setupWorkspace(state, refresh) {
  setupCSV(state, refresh);
  for (const button of document.querySelectorAll("[data-sample]")) {
    button.onclick = () => createDocument(state, refresh, "reference", samples[button.dataset.sample]);
  }
  const form = $("#note-form");
  const field = form.elements;
  const notes = $("#notes");
  const date = $("#report-day");
  const report = $("#report-text");
  const copy = $("#copy-week");
  const save = $("#download-week");
  const labels = {goal:"研究目标", decision:"实验决策", preference:"协作偏好"};
  let scope, editing, rows = [], noteTicket = 0, reportTicket = 0, start;
  const current = key => state.view === "journal" && state.paperId === key;
  const path = key => `/papers/${key}/memories`;
  date.value = localDay();
  form.onreset = () => { editing = null; };
  function setScope(key) {
    if (key === scope) return;
    scope = key;
    form.reset();
    rows = [];
    report.value = "";
    date.value = localDay();
  }

  async function loadNotes(key) {
    const ticket = ++noteTicket;
    notes.innerHTML = empty("正在读取记忆…");
    $("#memory-count").textContent = "";
    try {
      const result = await api(path(key));
      if (!current(key) || ticket !== noteTicket) return;
      rows = result.items;
      $("#memory-count").textContent = `${rows.length} 条 · ${rows.filter(n => n.enabled).length} 条授权`;
      notes.innerHTML = rows.map(n => `<article>
        <div class="row"><span class="badge">${escape(labels[n.category])}</span>
        <small class="${n.enabled ? "linked" : ""}">${n.enabled ? "可供 Agent 参考" : "仅本地"}</small></div>
        <p>${escape(n.content)}</p>
        <div class="actions"><button data-note="${n.id}">编辑</button>
        <button class="danger" data-forget="${n.id}">删除</button></div></article>`).join("") ||
        empty("还没有记忆。可以手动记录，或从工作台摘录一段回复。");
    } catch (error) {
      if (current(key) && ticket === noteTicket) { notes.innerHTML = empty("读取失败"); showError(error); }
    }
  }
  form.onsubmit = async event => {
    event.preventDefault();
    const key = scope;
    if (!key || !current(key)) return;
    const body = {content:field.content.value.trim(), category:field.category.value, enabled:field.enabled.checked};
    if (!body.content) return notify("请输入记忆内容。");
    const button = form.querySelector(".primary");
    button.disabled = true;
    try {
      await api(path(key) + (editing ? "/" + editing : ""), {method:editing ? "PUT" : "POST", body});
      if (current(key)) { form.reset(); await loadNotes(key); notify("记忆已保存"); }
    } catch (error) { showError(error); }
    finally { button.disabled = false; }
  };
  notes.onclick = async event => {
    const control = event.target.closest("button");
    if (!control) return;
    const key = scope;
    const note = rows.find(n => n.id === Number(control.dataset.note || control.dataset.forget));
    if (!note || !current(key)) return;
    if (control.dataset.note) {
      editing = note.id;
      field.category.value = note.category;
      field.content.value = note.content;
      field.enabled.checked = note.enabled;
      field.content.focus();
    } else if (confirm("从项目记忆中删除此条？历史回答不会被删除。")) {
      try {
        await api(path(key) + "/" + note.id, {method:"DELETE"});
        if (current(key)) {
          if (editing === note.id) form.reset();
          await loadNotes(key);
        }
      } catch (error) { showError(error); }
    }
  };
  $("#conversation").addEventListener("click", event => {
    const button = event.target.closest("[data-save-note]");
    if (!button) return;
    if (!state.paperId) return notify("请先选择论文项目。");
    setScope(state.paperId);
    if (field.content.value && !confirm("替换记忆编辑区中未保存的草稿？")) return;
    form.reset();
    const text = button.closest(".reply").querySelector("p").textContent;
    field.content.value = Array.from(text).slice(0,400).join("");
    location.hash = "journal";
    notify(Array.from(text).length > 400 ? "已摘录前 400 字，请核对后保存。" : "已填入草稿，请核对后保存。");
    requestAnimationFrame(() => field.content.focus());
  });

  async function loadWeek() {
    const key = scope;
    const ticket = ++reportTicket;
    copy.disabled = save.disabled = report.disabled = true;
    report.value = "正在汇总本周记录…";
    if (!date.value) date.value = localDay();
    try {
      const result = await api(`/papers/${key}/weekly`, {filters:{day:date.value}});
      if (!current(key) || ticket !== reportTicket) return;
      start = result.start;
      report.value = result.markdown;
      copy.disabled = save.disabled = report.disabled = false;
    } catch (error) {
      if (current(key) && ticket === reportTicket) { report.value = ""; showError(error); }
    }
  }
  date.onchange = loadWeek;
  $("#this-week").onclick = () => { date.value = localDay(); loadWeek(); };
  for (const [id, days] of [["#last-week",-7],["#next-week",7]]) {
    $(id).onclick = () => { date.stepUp(days); loadWeek(); };
  }
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(report.value); notify("周报已复制"); }
    catch { report.select(); notify("已选中周报，请按 Ctrl+C 复制。"); }
  };
  save.onclick = () => download(`PaperOps-week-${scope}-${start}.md`, report.value, "text/markdown");
  return () => {
    setScope(state.paperId);
    $("#journal-empty").hidden = Boolean(scope);
    $(".journal-grid").hidden = !scope;
    if (scope) return Promise.all([loadNotes(scope), loadWeek()]);
  };
}
