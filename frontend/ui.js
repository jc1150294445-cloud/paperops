export const $ = selector => document.querySelector(selector);
export const isDeveloper = () => document.documentElement.classList.contains("developer");

function metricValue(value) {
  if (Array.isArray(value)) return value.map(metricValue).join("、");
  if (value && typeof value === "object") {
    return Object.entries(value).map(([key, item]) => `${key} ${metricValue(item)}`).join(" · ");
  }
  return value ?? "—";
}

export function metricTags(metrics) {
  return Object.entries(metrics || {}).map(([name, value]) =>
    `<span class="metric">${escape(name)} <b>${escape(metricValue(value))}</b></span>`
  ).join("");
}
export const escape = value => String(value ?? "").replace(/[&<>"']/g, char => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);

const paths = {
  graph: "M9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0M4 4a2 2 0 1 0 4 0a2 2 0 1 0 -4 0M17 6a2 2 0 1 0 4 0a2 2 0 1 0 -4 0M3 19a2 2 0 1 0 4 0a2 2 0 1 0 -4 0M16 20a2 2 0 1 0 4 0a2 2 0 1 0 -4 0M7 6L10 10M14 10L17 7M10 14L7 17M14 14L17 18",
  file: "M5 2H14L20 8V22H5ZM14 2V8H20M9 12H16M9 16H16",
  search: "M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M15 15L21 21",
  book: "M12 6Q7 3 2 5V19Q7 17 12 20Q17 17 22 19V5Q17 3 12 6V20",
  flask: "M9 3H15M10 3V10L4 19Q3 21 6 21H18Q21 21 20 19L14 10V3M8 14H16",
  layout: "M3 3H10V10H3ZM14 3H21V10H14ZM3 14H10V21H3ZM14 14H21V21H14Z",
  tasks: "M20 12V19Q20 21 18 21H5Q3 21 3 19V6Q3 4 5 4H15M8 11L12 15L22 4",
  history: "M3 5V10H8M3 10A9 9 0 1 1 4 17M12 7V12L15 14",
  settings: "M3 7H7M11 7H21M3 17H13M17 17H21M7 7A2 2 0 1 0 11 7A2 2 0 1 0 7 7M13 17A2 2 0 1 0 17 17A2 2 0 1 0 13 17",
  refresh: "M21 4V10H15M3 20V14H9M4 9A8.5 8.5 0 0 1 20.5 10M3.5 14A8.5 8.5 0 0 0 20 15",
  right: "M9 5L16 12L9 19", up: "M12 20V4M5 11L12 4L19 11",
  arrow: "M6 18L18 6M7 6H18V17", close: "M6 6L18 18M6 18L18 6",
  plus: "M5 12H19M12 5V19", layers: "M12 3L2 8L12 13L22 8ZM2 12L12 17L22 12M2 16L12 21L22 16",
  spark: "M10 4Q11 12 19 13Q11 14 10 22Q9 14 1 13Q9 12 10 4ZM19 2V8M16 5H22",
  shield: "M12 2L20 5V11Q20 18 12 22Q4 18 4 11V5ZM8 12L11 15L16 9",
  chart: "M4 20V12M10 20V5M16 20V9M22 20V3",
  link: "M9 15L15 9M11 6L13 4A5 5 0 0 1 20 11L17 14M7 10L4 13A5 5 0 0 0 11 20L13 18",
  unlink: "M9 6L12 3M15 2L15 6M18 8L22 8M5 10L3 12A5 5 0 0 0 10 19L12 17M3 3L21 21",
  target: "M21 12A9 9 0 1 1 3 12A9 9 0 1 1 21 12M16 12A4 4 0 1 1 8 12A4 4 0 1 1 16 12",
  flag: "M5 21V4Q9 2 13 4T21 4V14Q17 16 13 14T5 14",
  calendar: "M3 5H21V21H3ZM7 3V7M17 3V7M3 10H21",
  edit: "M3 21L4 16L17 3L21 7L8 20ZM14 6L18 10",
  trash: "M3 6H21M6 6L7 21H17L18 6M9 6V3H15V6M10 10V17M14 10V17",
};

export function icon(name) {
  return `<svg aria-hidden="true" class="icon" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`;
}

export function initIcons() {
  document.querySelectorAll("[data-icon]").forEach(node => node.innerHTML = icon(node.dataset.icon));
}

export function options(items, value, empty, label = item => item.code) {
  return [`<option value="">${escape(empty)}</option>`, ...items.map(item =>
    `<option value="${item.id}" ${String(item.id) === String(value) ? "selected" : ""}>${escape(label(item))}</option>`
  )].join("");
}

export const experimentLabel = item => `${item.run_code} · #${item.id}`;
export const empty = message => `<div class="empty">${escape(message)}</div>`;
export const json = value => `<pre>${escape(JSON.stringify(value, null, 2))}</pre>`;

export function mountain() {
  // 用等高线绘制论文卡片的背景。
  const lines = Array.from({length: 43}, (_, index) => {
    const t = index / 42;
    return `<path d="M-30 ${95 + t * 95} C60 ${25 + t * 75} 74 ${212 - t * 40} 157 ${102 + t * 58}
      S249 ${35 + t * 146} 330 ${56 + t * 67} S405 ${-20 + t * 123} 510 ${17 + t * 110}"/>`;
  });
  return `<svg class="mountain" viewBox="0 0 410 170" preserveAspectRatio="none" aria-hidden="true">
    <g fill="none" stroke="currentColor" stroke-width=".85">${lines.join("")}</g></svg>`;
}

export const plane = `<svg class="plane" viewBox="0 0 220 128" aria-hidden="true">
  <defs>
    <linearGradient id="fold" x2="0.9" y2="1"><stop stop-color="#b2a0ff"/><stop offset="1" stop-color="#6140de"/></linearGradient>
    <linearGradient id="wing" x1="1" x2="0" y2="1"><stop stop-color="#8f73ff"/><stop offset="1" stop-color="#dcd5ff"/></linearGradient>
  </defs>
  <path d="M5 105C32 127 84 114 68 93S35 97 59 106Q83 115 104 87" fill="none" stroke="#a39ae7" stroke-width="1.6" stroke-dasharray="4 5" stroke-linecap="round"/>
  <path d="M64 51L170 15L106 66Z" fill="url(#wing)"/>
  <path d="M106 66L170 15L107 94Z" fill="#6043ce"/>
  <path d="M107 94L116 71L137 77Z" fill="#9079ec"/>
  <path d="M116 71L170 15L150 91Z" fill="url(#fold)"/>
  <path d="M106 66L170 15L116 71L107 94Z" fill="#4c30bb"/>
  <path d="M86 17Q86 25 94 25Q86 25 86 33Q86 25 78 25Q86 25 86 17M181 66Q181 76 191 76Q181 76 181 86Q181 76 171 76Q181 76 181 66" fill="#9677ee"/>
  <circle cx="54" cy="68" r="2.8" fill="#cec2ff"/><circle cx="185" cy="42" r="2.5" fill="#c1b2fc"/>
</svg>`;

let noticeTimer;
export function notify(message) {
  clearTimeout(noticeTimer);
  $("#notice").textContent = message;
  $("#notice").hidden = false;
  noticeTimer = setTimeout(() => $("#notice").hidden = true, 3500);
}

export function showError(error) {
  const message = error instanceof UserError ? error.message : "操作失败，请刷新页面重试。";
  if ($("#modal").open) {
    $("#form-error").textContent = message;
    return;
  }
  const alert = document.createElement("div");
  alert.className = "alert";
  alert.innerHTML = `<span>${escape(message)}</span><button aria-label="关闭提示">${icon("close")}</button>`;
  alert.querySelector("button").onclick = () => alert.remove();
  $("#alerts").append(alert);
}

export class UserError extends Error {}
