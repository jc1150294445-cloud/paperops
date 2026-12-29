import { api } from "./api.js";
import { $, escape, icon } from "./ui.js";

const icons = {
  "academic-polishing": "edit", "peer-review": "search", "literature-review": "book",
  "ablation-analysis": "chart", "rebuttal-writing": "file",
};

export function skillTag(skill) {
  if (!skill) return "";
  return `<span class="skill-tag">${skill.source === "manual" ? "技能" : "自动匹配"} · ${escape(skill.label)}</span>`;
}

export function setupSkills(onChoose, fillExample) {
  const picker = $("#skill-picker");
  const open = $("#choose-skill");
  const list = $("#skill-list");
  const status = $("#skill-status");
  const example = $("#skill-example");
  let items = [], selected = null, revision = 0;

  function select(skill) {
    selected = skill;
    $("#skill-label").textContent = skill?.label || "科研技能";
    open.classList.toggle("active", Boolean(skill));
    open.title = skill?.description || "选择本次提问使用的科研技能";
    example.hidden = !skill?.example;
    $("#review-example").hidden = skill?.name === "literature-review";
  }

  open.onclick = async () => {
    const version = ++revision;
    list.replaceChildren();
    status.textContent = "正在读取技能…";
    picker.showModal();
    try {
      const data = await api("/agent/skills");
      if (version !== revision || !picker.open) return;
      items = data.items;
      list.innerHTML = items.map(item =>
        `<button type="button" data-skill="${escape(item.name)}" aria-pressed="${item.name === selected?.name}">
          <span class="skill-icon">${icon(icons[item.name] || "layers")}</span>
          <span class="skill-summary"><strong>${escape(item.label)}</strong>${escape(item.description)}</span>
          ${icon(item.name === selected?.name ? "tasks" : "right")}
        </button>`
      ).join("");
      status.textContent = data.unavailable.length
        ? "部分技能无法加载，请检查对应的 SKILL.md。" : "自动对话会按问题匹配技能，预览计划可查看结果。";
    } catch (error) {
      if (version === revision) status.textContent = error.message;
    }
  };
  picker.onclick = event => {
    const button = event.target.closest("[data-skill]");
    if (!button) return;
    const id = button.dataset.skill;
    const item = id === "off" ? { name: "off", label: "不用技能" } : items.find(s => s.name === id);
    picker.close();
    select(item || null);
    onChoose(id);
  };
  example.onclick = () => {
    if (selected?.example) fillExample(selected.example);
  };
  return {
    get name() { return selected?.name; },
    get current() { return selected; },
    restore(skill) { select(items.find(item => item.name === skill?.name) || skill || null); },
    clear() { select(null); },
    disable(value) { open.disabled = example.disabled = value; },
  };
}
