import { api, backend, profile, loadProfile, editable, manages } from "./api.js";
import { setupAccount, showRole } from "./account.js";
import { $, escape, initIcons, options, icon, mountain, experimentLabel, empty, showError, isDeveloper, metricTags } from "./ui.js";
import { bucket, prioritize, exportPlan } from "./planner.js";
import { editTask, editBackend, editPaper, addRecord, removeRecord } from "./forms.js";
import { setupAgent, loadRuns } from "./agent.js";
import { renderBenchmark } from "./benchmark.js";
import { setupWorkspace } from "./workspace.js";
import { renderChart } from "./charts.js";
import { setupInsights } from "./insights.js";
import { setupGraph } from "./graph.js";
import { setupFlows } from "./workflow.js";
import { setupDocuments } from "./documents.js";

const state = { papers: [], experiments: [], tasks: [], paperId: "", view: "home" };
setupAccount(state);
const paperName = id => state.papers.find(item => item.id === id)?.code || "未关联论文";
const matchesPaper = item => !state.paperId || String(item.paper_id) === state.paperId;
const experimentFilters = $("#research-filters");
const taskFilters = $("#task-filters");
const {render: renderChat, prepareReview, prepareGraph} = setupAgent(state, () => refresh(undefined, true));
const loadDocuments = setupDocuments(state, refresh);
const loadInsights = setupInsights(state, refresh, prepareReview, paperName);
const loadJournal = setupWorkspace(state, refresh);
const loadGraph = setupGraph(state, prepareGraph);
const loadFlows = setupFlows(state, refresh);
const selectionKey = `paperops.activePaper:${backend}:${profile.id}`;
let initialized = false;
let revision = 0;

function overview(paper, experiments, tasks) {
  const title = paper?.title.startsWith(paper.code + " ")
    ? paper.title.slice(paper.code.length + 1) : paper?.title || "全部论文";
  const info = paper
    ? [[ "target", paper.target_tier ], ["layers", paper.current_version]]
    : [["book", state.papers.length + " 篇论文"]];
  info.push(["flask", experiments.length + " 项实验"], ["tasks", tasks.length + " 个任务"]);
  return `${mountain()}<div class="overview-text">
    <div class="tags"><strong>${escape(paper?.code || "PaperOps")}</strong>
      ${paper?.status ? `<span class="badge phase">${escape(paper.status)}</span>` : ""}</div>
    <h1>${escape(title)}</h1>
    ${paper?.notes ? `<p>${escape(paper.notes)}</p>` : ""}
    <div class="metadata">${info.map(([symbol, text]) =>
      `<span>${icon(symbol)}${escape(text)}</span>`).join("")}</div>
    </div>`;
}

function experimentRow(item, manage = false) {
  const metrics = metricTags(item.metrics);
  return `<div class="experiment">
    <details><summary>
      <div class="row"><strong class="run-code">${escape(item.run_code)}</strong>
      ${manage || !state.paperId ? `<span class="badge">${escape(paperName(item.paper_id))}</span>` : ""}
      <time>${escape(item.created_at.slice(0, 10))}</time>${icon("right")}</div>
      <p>${escape(item.conclusion || item.setup_summary)}</p>
      ${metrics ? `<div class="tags">${metrics}</div>` : ""}
    </summary><div class="setup">实验 #${item.id} · ${escape(item.created_at)}
      <p>实验设置　${escape(item.setup_summary)}</p>
      <a href="#tasks" data-related="${item.id}">查看关联任务 ${icon("arrow")}</a></div></details>
    ${manage && manages(item.paper_id) ? `<button class="danger" data-delete-experiment="${item.id}" title="删除实验" aria-label="删除实验">${icon("trash")}</button>` : ""}
  </div>`;
}

function taskRow(task, manage = false) {
  const done = task.status === "done";
  const experiment = state.experiments.find(item => item.id === task.experiment_id);
  const bound = task.experiment_id != null;
  const link = bound ? `${experiment?.run_code || "实验"} #${task.experiment_id}` : "未关联实验";
  const dateLabel = { overdue: "逾期 ", today: "今天到期", week: "即将到期 " }[bucket(task)] || "";
  return `<div data-version="${task.version}" class="task-row ${done ? "done" : ""}">
    <label><input type="checkbox" data-toggle="${task.id}" ${editable(task.paper_id) ? "" : "disabled"} ${done ? "checked" : ""}>
      <span>${escape(task.title)}</span></label>
    <span class="badge ${bound ? "linked" : ""}" title="experiment_id: ${task.experiment_id ?? "null"}">${icon(bound ? "link" : "unlink")}${escape(link)}</span>
    <button class="deadline ${bucket(task)}" data-edit-task="${task.id}" ${editable(task.paper_id) ? "" : "disabled"} title="编辑任务与截止日期">
      ${icon("edit")}${dateLabel}${bucket(task) === "today" ? "" : escape(task.due_date || "排期")}
    </button>
    <span class="priority p${task.priority}" title="优先级 ${task.priority}">${icon("flag")} P${task.priority}</span>
    ${manage ? `<div class="actions">
      ${bound && editable(task.paper_id) ? `<button data-unlink="${task.id}">${icon("unlink")}解除关联</button>` : ""}
      <button ${manages(task.paper_id) ? "" : "hidden"} class="danger" data-delete-task="${task.id}" title="删除任务" aria-label="删除任务">${icon("trash")}</button>
    </div><div class="task-meta">${escape([paperName(task.paper_id), task.task_type, task.source_ref, task.content].filter(Boolean).join(" · "))}</div>` : ""}
  </div>`;
}

let activePeriod = "all";
$("#agenda").onclick = event => {
  const button = event.target.closest("[data-period]");
  if (!button) return;
  activePeriod = button.dataset.period;
  renderWork();
};

function renderWork() {
  const paper = state.papers.find(item => String(item.id) === state.paperId);
  const experiments = state.experiments.filter(matchesPaper).reverse();
  const tasks = state.tasks.filter(matchesPaper);
  const completed = tasks.filter(task => task.status === "done").length;
  $("#overview").innerHTML = overview(paper, experiments, tasks);
  $("#experiment-count").textContent = experiments.length;
  $("#recent").innerHTML = experiments.slice(0, 3).map(item => experimentRow(item)).join("") || empty("暂无实验记录");
  $("#progress").textContent = `${completed}/${tasks.length} 已完成`;
  const groups = { all: "全部", overdue: "已逾期", today: "今天到期", week: "未来 7 天", unscheduled: "未排期" };
  const period = key => key === "all" ? tasks : tasks.filter(task => bucket(task) === key);
  $("#agenda").innerHTML = Object.entries(groups).map(([key, label]) =>
    `<button data-period="${key}" aria-pressed="${activePeriod === key}">${label} <b>${period(key).length}</b></button>`
  ).join("");
  $("#todo").innerHTML = prioritize(period(activePeriod)).map(item => taskRow(item)).join("") || empty("该范围内暂无任务");
}

function renderPapers() {
  $("#papers").innerHTML = state.papers.map(paper => `<div class="paper-row">
    <div><strong>${escape(paper.code)}</strong><p>${escape(paper.title)}</p></div>
    <div class="tags"><span class="badge">${escape(paper.target_tier)}</span>
    <span class="badge">${escape(paper.current_version)}</span><span class="badge phase">${escape(paper.status)}</span></div>
    <button ${editable(paper.id) ? "" : "hidden"} data-edit="${paper.id}">${icon("edit")}编辑</button></div>`).join("") || empty("暂无论文");
}

function updateExperimentOptions() {
  const field = taskFilters.elements.experiment_id;
  field.innerHTML = options(state.experiments.filter(matchesPaper), field.value, "全部实验", experimentLabel);
}

function selectPaper(value) {
  if (value !== state.paperId) activePeriod = "all";
  state.paperId = value;
  showRole(value);
  for (const select of [$("#paper"), taskFilters.elements.paper_id, experimentFilters.elements.paper_id]) {
    select.innerHTML = options(state.papers, value, "全部论文");
  }
  updateExperimentOptions();
  renderWork();
  renderChat();
}

let filterVersion = 0;
let filteredTasks = [];
let visibleTasks = [];
function showTasks() {
  const query = $("#find-task").value.trim().toLowerCase();
  const period = $("#deadline").value;
  visibleTasks = prioritize(filteredTasks.filter(task =>
    (period === "all" || bucket(task) === period) &&
    [task.title, task.content, task.source_ref].some(value => (value || "").toLowerCase().includes(query))));
  $("#task-count").textContent = visibleTasks.length;
  $("#export-plan").disabled = !visibleTasks.length;
  $("#task-list").innerHTML = visibleTasks.map(item => taskRow(item, true)).join("") || empty("没有符合条件的任务");
}

$("#find-task").oninput = showTasks;
$("#export-plan").onclick = () => exportPlan(visibleTasks, paperName, state.experiments);

async function filterList() {
  const tasks = state.view === "tasks";
  const form = tasks ? taskFilters : experimentFilters;
  if (tasks) {
    filteredTasks = [];
    $("#export-plan").disabled = true;
    $("#task-list").replaceChildren();
  }
  const version = ++filterVersion;
  const target = tasks ? $("#task-list") : $("#experiments");
  try {
    const filters = Object.fromEntries(new FormData(form));
    const result = await api(tasks ? "/tasks" : "/experiments", { filters });
    if (version !== filterVersion) return;
    if (tasks) {
      filteredTasks = result.items;
      showTasks();
    } else {
      target.innerHTML = result.items.reverse().map(item => experimentRow(item, true)).join("") || empty("没有符合条件的实验");
    }
  } catch (error) {
    if (version === filterVersion) {
      target.innerHTML = empty("加载失败，请重试");
      showError(error);
    }
  }
}

function changeView(load = true) {
  if (["#audit", "#benchmark"].includes(location.hash) && !isDeveloper()) history.replaceState(null, "", "#work");
  const hash = location.hash.slice(1);
  state.view = ["home", "work", "graph", "flows", "research", "documents", "matrix", "tasks", "journal", "audit", "benchmark"].includes(hash) ? hash : "home";
  for (const section of document.querySelectorAll("main > section")) section.hidden = section.id !== state.view;
  for (const tab of document.querySelectorAll("nav a")) {
    const active = tab.hash === "#" + state.view;
    tab.classList.toggle("active", active);
    if (active) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  if (state.view === "benchmark") return renderBenchmark();
  if (!load) return;
  if (state.view === "graph") return loadGraph();
  if (state.view === "flows") return loadFlows();
  if (state.view === "audit") return loadRuns();
  if (state.view === "journal") return loadJournal();
  if (["home", "matrix"].includes(state.view)) return loadInsights();
  if (state.view === "research") renderChart($("#run-chart"), state.experiments.filter(matchesPaper), state.paperId);
  if (state.view === "documents") return loadDocuments();
  if (state.view === "research" || state.view === "tasks") return filterList();
  renderChat();
}

async function refresh(selected, keepAudit = false) {
  const version = ++revision;
  // 让刷新前发出的列表请求失效，避免较慢的响应覆盖新筛选条件。
  ++filterVersion;
  if (selected !== undefined) {
    taskFilters.reset();
    experimentFilters.reset();
  }
  $("#refresh").disabled = true;
  $("#alerts").replaceChildren();
  const health = $("#health");
  try {
    await Promise.all([api("/health"), loadProfile()]);
    if (version !== revision) return;
    health.className = "online";
    health.textContent = "后端在线";
    const [papers, experiments, tasks] = await Promise.allSettled([
      api("/papers"), api("/experiments"), api("/tasks"),
    ]);
    if (version !== revision) return;
    for (const [name, result] of Object.entries({ papers, experiments, tasks })) {
      if (result.status === "fulfilled") state[name] = result.value.items;
      else {
        state[name] = [];
        showError(result.reason);
      }
    }
    const preferred = selected ?? (initialized ? state.paperId : localStorage.getItem(selectionKey) ?? String(state.papers[0]?.id ?? ""));
    initialized ||= papers.status === "fulfilled";
    selectPaper(state.papers.some(item => String(item.id) === preferred) ? preferred : "");
    renderPapers();
    if (papers.status === "fulfilled") localStorage.setItem(selectionKey, state.paperId);
    if (!keepAudit || state.view !== "audit") await changeView();
  } catch (error) {
    if (version !== revision) return;
    health.className = "offline";
    health.textContent = "连接失败";
    showError(error);
  } finally {
    if (version === revision) $("#refresh").disabled = false;
  }
}

async function updateTask(control, id, changes) {
  control.disabled = true;
  try {
    const version = control.closest(".task-row").dataset.version;
    await api(`/tasks/${id}`, { method: "PATCH", filters: { expected_version: version }, body: changes });
    await refresh();
  } catch (error) {
    if (control.type === "checkbox") control.checked = !control.checked;
    showError(error);
  } finally {
    control.disabled = false;
  }
}

function switchPaper(value) {
  localStorage.setItem(selectionKey, value);
  taskFilters.elements.experiment_id.value = "";
  selectPaper(value);
  if (state.view === "graph") loadGraph();
  if (state.view === "flows") loadFlows();
  if (state.view === "journal") loadJournal();
  if (["home", "matrix"].includes(state.view)) loadInsights();
  if (state.view === "research") renderChart($("#run-chart"), state.experiments.filter(matchesPaper), state.paperId);
  if (state.view === "documents") loadDocuments();
  if (["research", "tasks"].includes(state.view)) filterList();
}

function applyMode(enabled) {
  document.documentElement.classList.toggle("developer", enabled);
  if (!enabled) $("#runs").replaceChildren();
  changeView(false);
  renderChat();
}

initIcons();
$("#address").textContent = backend;
$("#connection").onclick = () => editBackend(applyMode);
$("#refresh").onclick = () => refresh();
$("#paper").onchange = event => switchPaper(event.target.value);
window.addEventListener("hashchange", () => changeView());
for (const form of [taskFilters, experimentFilters]) {
  form.onsubmit = event => {
    event.preventDefault();
    filterList();
  };
  form.onchange = event => {
    if (event.target.name === "paper_id") switchPaper(event.target.value);
    else if (event.target.tagName === "SELECT") filterList();
  };
  form.querySelector("[type=reset]").onclick = event => {
    event.preventDefault();
    form.reset();
    switchPaper("");
  };
}

$("main").addEventListener("change", event => {
  const control = event.target;
  if (control.dataset.toggle) updateTask(control, control.dataset.toggle, { status: control.checked ? "done" : "todo" });
});

$("main").addEventListener("click", event => {
  const control = event.target.closest("button, a");
  if (!control) return;
  const data = control.dataset;
  if (data.form === "paper") editPaper(null, refresh);
  else if (data.form) addRecord(data.form, state, refresh);
  if (data.editTask) {
    const tasks = state.view === "tasks" ? filteredTasks : state.tasks;
    editTask(tasks.find(task => task.id === Number(data.editTask)), refresh);
  }
  if (data.edit) editPaper(state.papers.find(paper => paper.id === Number(data.edit)), refresh);
  if (data.unlink) updateTask(control, data.unlink, { experiment_id: null });
  if (data.deleteTask) {
    const task = filteredTasks.find(item => item.id === Number(data.deleteTask));
    removeRecord(`/tasks/${task.id}`, task.title, refresh);
  }
  if (data.deleteExperiment) {
    const row = state.experiments.find(item => item.id === Number(data.deleteExperiment));
    removeRecord(`/experiments/${data.deleteExperiment}`, row?.run_code || data.deleteExperiment, refresh);
  }
  if (data.related) {
    // 新实验可能先出现在筛选列表中，等全量列表刷新后再用正式名称替换选项。
    taskFilters.reset();
    taskFilters.elements.paper_id.value = state.paperId;
    const experiment = taskFilters.elements.experiment_id;
    if (!Array.from(experiment.options).some(option => option.value === data.related)) {
      experiment.add(new Option(`实验 #${data.related}`, data.related));
    }
    experiment.value = data.related;
    $("#task-list").replaceChildren();
    $("#task-count").textContent = "";
  }
});

applyMode(localStorage.getItem("paperops.devMode") === "true");
selectPaper("");
renderPapers();
refresh();
