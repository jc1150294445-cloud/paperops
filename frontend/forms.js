import { api, backend } from "./api.js";
import { $, escape, options, experimentLabel, icon, UserError, showError, notify, isDeveloper } from "./ui.js";

const modal = $("#modal");
const editor = $("#editor");

function field(name, label, value = "", maxLength, required = false, multiline = false) {
  const attributes = `name="${name}" ${maxLength ? `maxlength="${maxLength}"` : ""} ${required ? "required" : ""}`;
  const input = multiline
    ? `<textarea ${attributes} rows="3">${escape(value)}</textarea>`
    : `<input ${attributes} value="${escape(value)}">`;
  return `<label>${label}${input}</label>`;
}

function grid(...fields) {
  return `<div class="grid">${fields.join("")}</div>`;
}

function priority() {
  return `<label>优先级<select name="priority">
    <option value="1">1</option><option value="2" selected>2</option><option value="3">3</option>
  </select></label>`;
}

function taskFields() {
  return grid(field("title", "任务标题 *", "", 50, true), priority()) +
    '<label>截止日期（选填）<input name="due_date" type="date" min="0001-01-01" max="9999-12-31"></label>' +
    field("content", "任务内容", "", null, false, true) +
    grid(field("task_type", "任务类型", "revision", 30), field("source_ref", "来源"));
}

function addBundleTask() {
  const card = document.createElement("fieldset");
  card.innerHTML = `<legend>关联排查任务</legend>${taskFields()}
    <button type="button" class="danger">${icon("trash")}移除任务</button>`;
  card.querySelector("button").onclick = () => {
    if ($("#bundle-tasks").childElementCount > 1) card.remove();
    else $("#form-error").textContent = "打包录入需要至少一条任务。";
  };
  $("#bundle-tasks").append(card);
}

function values(container) {
  const data = {};
  for (const input of container.querySelectorAll("[name]")) {
    const value = input.value.trim();
    if (input.required && !value) throw new UserError("请填写标有 * 的必填项。");
    if (input.name === "due_date" && !value) {
      data.due_date = null;
      continue;
    }
    data[input.name] = ["paper_id", "experiment_id", "priority"].includes(input.name)
      ? (value ? Number(value) : null) : value;
  }
  return data;
}

function addMetric() {
  const row = document.createElement("div");
  row.className = "row metric-input";
  row.innerHTML = `<input aria-label="指标名称" placeholder="名称，如 RMSE">
    <input aria-label="指标值" placeholder="数值或简短说明">
    <button class="danger" type="button" aria-label="移除指标">${icon("trash")}</button>`;
  row.querySelector("button").onclick = () => row.remove();
  $("#metrics").append(row);
}

function readMetrics() {
  const entries = new Map();
  for (const row of editor.querySelectorAll(".metric-input")) {
    const [name, value] = Array.from(row.querySelectorAll("input"), input => input.value.trim());
    if (!name && !value) continue;
    if (!name || !value || entries.has(name)) throw new UserError("请填完整指标名称和值，名称不能重复。");
    entries.set(name, Number.isFinite(Number(value)) ? Number(value) : value);
  }
  return Object.fromEntries(entries);
}

function parseMetrics(value) {
  let metrics;
  try {
    metrics = JSON.parse(value || "{}");
  } catch {
    throw new UserError('指标格式有误，请填写 JSON 对象，例如 {"rmse": 1.25}。');
  }
  if (!metrics || typeof metrics !== "object" || Array.isArray(metrics)) {
    throw new UserError("指标必须是 JSON 对象。");
  }
  return metrics;
}

function openDialog(title, fields, saveLabel, submit) {
  $("#modal-title").textContent = title;
  $("#fields").innerHTML = fields;
  $("#save").disabled = false;
  $("#save").textContent = saveLabel;
  $("#form-error").textContent = "";
  $("#save").classList.toggle("destructive", saveLabel === "确认删除");
  let saving = false;
  modal.oncancel = event => { if (saving) event.preventDefault(); };
  $("#close").onclick = $("#cancel").onclick = () => { if (!saving) modal.close(); };
  editor.onsubmit = async event => {
    event.preventDefault();
    if (saving || $("#upload-file")?.disabled) return;
    saving = true;
    $("#save").disabled = true;
    $("#form-error").textContent = "";
    try {
      await submit();
      modal.close();
    } catch (error) {
      showError(error);
    } finally {
      saving = false;
      $("#save").disabled = false;
    }
  };
  modal.showModal();
}

export function editBackend(applyMode) {
  const toggle = `<label class="mode-setting"><span><strong>开发者视图</strong>
    <span>显示运行审计、工具轨迹、原始参数和检索分数</span></span>
    <input name="developer" type="checkbox" role="switch" ${isDeveloper() ? "checked" : ""}></label>`;
  const stats = isDeveloper() ? '<p id="cache-info" role="status">正在读取缓存统计…</p>' : "";
  openDialog("设置", toggle + field("backend", "后端地址", backend, null, true) + stats, "保存设置", () => {
    let url;
    try {
      url = new URL(editor.elements.backend.value.trim());
    } catch {
      throw new UserError("请输入完整的 HTTP 或 HTTPS 地址。");
    }
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
      throw new UserError("请使用不含凭据、查询参数或锚点的 HTTP 或 HTTPS 地址。");
    }
    const address = url.href.replace(/\/+$/, "");
    const enabled = editor.elements.developer.checked;
    localStorage.setItem("paperops.devMode", String(enabled));
    localStorage.setItem("paperops.backend", address);
    if (address !== backend) location.reload();
    else applyMode(enabled);
  });
  const info = $("#cache-info");
  if (info) api("/health/cache").then(data => {
    const hits = data.redis_hits + data.local_hits;
    const total = hits + data.misses;
    const mode = {local: "本地内存", redis: "Redis 模式", fallback: "Redis 暂不可用，已回退到本地"};
    info.textContent = `文档缓存 · ${mode[data.mode]} · 本进程命中 ${hits}/${total}${total ? "（" + Math.round(hits * 100 / total) + "%）" : ""} · 有效期 ${data.ttl_seconds} 秒`;
  }).catch(error => { info.textContent = error.message; });
}

export function editPaper(paper, refresh) {
  const editing = Boolean(paper);
  const data = paper || { target_tier: "二区", current_version: "v1", status: "草稿修改中" };
  openDialog(editing ? "编辑论文" : "新建论文",
    field("code", "论文代码 *", data.code, 50, true) +
    field("title", "论文标题 *", data.title, 200, true) +
    grid(field("target_tier", "目标分区", data.target_tier, 30),
      field("current_version", "当前版本", data.current_version, 30)) +
    field("status", "状态", data.status, 30) +
    field("notes", "备注", data.notes, null, false, true),
    "保存论文", async () => {
      const result = await api(editing ? `/papers/${data.id}` : "/papers", {
        method: editing ? "PATCH" : "POST", body: values($("#fields")),
      });
      modal.close();
      notify("论文已保存");
      await refresh(String(result.id));
    });
}

export function editTask(task, refresh) {
  openDialog("编辑任务", taskFields(), "保存修改", async () => {
    const changes = values($("#fields"));
    for (const key of Object.keys(changes)) {
      if (changes[key] === task[key]) delete changes[key];
    }
    if (!Object.keys(changes).length) return;
    await api(`/tasks/${task.id}`, {
      method: "PATCH", filters: { expected_version: task.version }, body: changes,
    });
    modal.close();
    notify("任务已更新");
    await refresh();
  });
  for (const input of $("#fields").querySelectorAll("[name]")) input.value = task[input.name] ?? "";
}

export function addRecord(kind, state, refresh) {
  const task = kind === "task";
  const bundle = kind === "bundle";
  const papers = `<label>所属论文${task ? "" : " *"}<select name="paper_id" ${task ? "" : "required"}>
    ${options(state.papers, state.paperId, task ? "不关联论文" : "请选择论文")}</select></label>`;
  const fields = task
    ? papers + '<label>关联实验<select name="experiment_id"></select></label>' + taskFields()
    : papers + field("run_code", "实验编号 *", "", 50, true) +
      field("setup_summary", "实验设置 *", "", null, true, true) +
      (isDeveloper() ? field("metrics", "实验指标（JSON 对象）", "{}", null, false, true) :
        `<div>实验指标<div id="metrics"></div>
          <button type="button" id="add-metric">${icon("plus")}添加指标</button></div>`) +
      field("conclusion", "实验结论", "", null, false, true);
  const extra = bundle ? `<div id="bundle-tasks"></div>
    <button class="outline" type="button" id="add-task">${icon("plus")}添加排查任务</button>` : "";
  const title = task ? "新建任务" : bundle ? "打包录入实验 + 关联排查任务" : "单独记录实验";
  const path = task ? "/tasks" : bundle ? "/experiments/with-tasks" : "/experiments";
  openDialog(title, `<div id="record">${fields}</div>${extra}`, bundle ? "提交实验与任务" : "保存", async () => {
    const record = values($("#record"));
    if (!task) record.metrics = isDeveloper() ? parseMetrics(record.metrics) : readMetrics();
    const body = bundle
      ? { experiment: record, tasks: Array.from(editor.querySelectorAll("fieldset"), values) }
      : record;
    const saved = await api(path, { method: "POST", body });
    modal.close();
    notify(bundle ? `已录入 ${saved.experiment.run_code} 并关联 ${saved.tasks.length} 条任务` : "已保存");
    await refresh(String(record.paper_id ?? ""));
  });
  if (!task && !isDeveloper()) {
    $("#add-metric").onclick = addMetric;
    addMetric();
  }
  if (bundle) {
    $("#add-task").onclick = addBundleTask;
    addBundleTask();
  }
  if (task) {
    const paper = editor.elements.paper_id;
    const experiment = editor.elements.experiment_id;
    const populate = () => {
      const records = state.experiments.filter(item => !paper.value || String(item.paper_id) === paper.value);
      experiment.innerHTML = options(records, "", "不关联实验", experimentLabel);
    };
    paper.onchange = populate;
    experiment.onchange = () => {
      const selected = state.experiments.find(item => String(item.id) === experiment.value);
      if (selected) paper.value = selected.paper_id;
    };
    populate();
  }
}

export function createDocument(state, refresh, typeName = "draft", sample = null) {
  const paper = `<label>所属论文 *<select name="paper_id" required>
    ${options(state.papers, state.paperId, "请选择论文")}</select></label>`;
  const type = `<label>文档类型<select name="doc_type">
    <option value="draft">论文草稿</option><option value="review">审稿意见</option><option value="reference">参考文献</option></select></label>`;
  openDialog("新建论文文档", grid(paper, type) +
    `<div class="import-box">
      <label>从文件提取原文<input id="upload-file" type="file" accept=".pdf,.docx,.txt,.md"></label>
      <span id="import-info" role="status">PDF、DOCX、TXT、Markdown · 最大 10 MiB。仅发送至当前后端，确认后保存文本。</span>
    </div>` +
    field("title", "文档标题 *", "", 200, true) +
    field("content", "原文 *", "", null, true, true),
    "保存文档", async () => {
      const doc = await api("/documents", { method: "POST", body: values($("#fields")) });
      modal.close();
      notify(`文档已保存，共 ${doc.chunk_count} 个片段`);
      await refresh(String(doc.paper_id));
    });
  editor.elements.doc_type.value = typeName;
  const fileInput = $("#upload-file");
  const info = $("#import-info");
  const text = editor.elements.content;
  const title = editor.elements.namedItem("title");
  if (sample) {
    title.value = sample.title;
    text.value = sample.text;
  }
  fileInput.onchange = async () => {
    const file = fileInput.files[0];
    if (!file) return;
    fileInput.value = "";
    const kind = file.name.split(".").pop().toLowerCase();
    if (!["pdf", "docx", "txt", "md"].includes(kind) || file.size > 10 * 1024 ** 2) {
      info.textContent = "请选择 10 MiB 以内的 PDF、DOCX、TXT 或 Markdown 文件。";
      return;
    }
    if (text.value.trim() && !confirm("用文件内容覆盖当前未保存的原文？")) return;
    fileInput.disabled = text.readOnly = $("#save").disabled = true;
    info.textContent = "正在提取原文，请稍候…";
    $("#form-error").textContent = "";
    try {
      const preview = await api("/documents/preview", { method: "POST", filters: { kind }, body: file });
      if (!fileInput.isConnected) return;
      if (!title.value) title.value = file.name.replace(/\.[^.]+$/, "").slice(0, 200);
      text.value = preview.content;
      info.textContent = `${file.name} · ${text.value.length} 字符 · 预计 ${preview.chunk_count} 个片段。请校对后保存。` +
        (preview.skipped_pages.length ? `未提取到文字的页码：${preview.skipped_pages.join("、")}。` : "");
    } catch (error) {
      if (fileInput.isConnected && modal.open) {
        info.textContent = "解析失败，原文未修改。";
        showError(error);
      }
    } finally {
      if (fileInput.isConnected) fileInput.disabled = text.readOnly = $("#save").disabled = false;
    }
  };
  editor.elements.content.rows = 8;
  editor.elements.content.placeholder = "粘贴论文段落或审稿意见。用 ## 章节标题 单独占一行，可自动生成目录。";
}

export function removeRecord(path, name, refresh) {
  openDialog("确认删除", `<p>删除「${escape(name)}」？此操作无法撤销。</p>`, "确认删除", async () => {
    await api(path, { method: "DELETE" });
    modal.close();
    notify("已删除");
    await refresh();
  });
}
