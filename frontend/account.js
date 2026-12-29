import { api, profile, role, manages, editable, clearSession, loadProfile } from "./api.js";
import { $, escape as esc } from "./ui.js";

const names = {admin:"系统管理员", owner:"项目负责人", editor:"编辑", viewer:"只读", none:"未选择项目"};
const panel = $("#account-panel"), feedback = $("#account-feedback");
const password = (name, placeholder) => `<input type="password" name="${name}" required
  minlength="${name === "current" ? 1 : 12}" maxlength="128" autocomplete="${name === "current" ? "current-password" : "new-password"}"
  placeholder="${placeholder}" aria-label="${placeholder}">`;
const username = '<input name="username" minlength="3" maxlength="48" required placeholder="用户名" aria-label="用户名" autocomplete="off">';

export function showRole(pid) {
  $("#account").textContent = `${profile.username} · ${names[role(pid)]}`;
  document.body.classList.toggle("read-only", !editable(pid));
  document.body.classList.toggle("no-manage", !manages(pid));
}

function roleSelect(selected = "viewer") {
  return `<select name="role" aria-label="项目角色">${(profile.admin ? ["viewer","editor","owner"] : ["viewer","editor"])
    .map(key => `<option value="${key}" ${selected === key ? "selected" : ""}>${names[key]}</option>`).join("")}</select>`;
}

function roster(items) {
  return items.map(m => `<div class="ac-line"><strong>${esc(m.username)}${m.enabled ? "" : " · 已停用"}</strong>
    ${m.role === "owner" && !profile.admin ? names.owner : `<form data-act="member">
      <input type="hidden" name="username" value="${esc(m.username)}">${roleSelect(m.role)}<button>保存</button>
    </form><button data-remove-member="${m.id}" class="danger">移除</button>`}</div>`).join("") ||
    "<p>尚未添加成员，系统管理员始终可以访问。</p>";
}

function users(items) {
  return items.map(u => `<div class="ac-line"><strong>${esc(u.username)}</strong>
    ${u.admin ? "系统管理员" : `<button data-reset-user="${u.id}">重置密码</button>
    <button data-enable-user="${u.id}" data-enabled="${!u.enabled}" class="outline">${u.enabled ? "停用" : "启用"}</button>`}</div>`).join("");
}

export function setupAccount(state) {
  const content = $("#account-content");
  let pid, project, busy = false;
  const members = () => `/papers/${pid}/members`;
  async function render() {
    const current = state.papers.find(p => String(p.id) === pid);
    const canGrant = current && manages(pid);
    const [team, all] = await Promise.all([
      canGrant ? api(members()) : null, profile.admin ? api("/auth/users") : null,
    ]);
    project = current?.code;
    content.innerHTML = `<section><h3>${current ? esc(project) + " · " + names[role(pid)] : "项目权限"}</h3>
      <p>${current ? "只读可查阅，编辑可录入和运行 Agent，负责人还可删除记录和管理成员。" : "在顶部选择项目后管理成员。新建项目后，你将自动成为负责人。"}</p>
      ${team ? `<form data-act="member" id="grant-member">${username}${roleSelect()}<button class="primary">添加 / 更新</button></form>
        <div class="ac-scroll">${roster(team.items)}</div>` : ""}</section>
      ${all ? `<section><h3>系统账号</h3><p>新账号默认看不到已有项目。创建后在上方添加项目成员。</p>
        <form data-act="create" id="create-user">${username}${password("password","初始密码，至少 12 位")}<button class="primary">创建账号</button></form>
        <div class="ac-scroll">${users(all.items)}</div></section>` : ""}
      <details><summary>修改我的密码</summary><form data-act="change">
        ${password("current","当前密码")}${password("password","新密码，至少 12 位")}<button class="primary">修改并退出</button>
      </form></details>`;
  }
  async function perform(fn) {
    if (busy) return;
    busy = true;
    feedback.classList.remove("success");
    feedback.textContent = "";
    try { await fn(); }
    catch (error) { feedback.textContent = error.message; }
    finally { busy = false; }
  }
  $("#account").onclick = () => perform(async () => {
    pid = state.paperId;
    content.innerHTML = "";
    $("#account-name").textContent = profile.username;
    panel.showModal();
    await loadProfile();
    showRole(pid);
    await render();
  });
  $("#close-account").onclick = () => panel.close();
  $("#logout").onclick = () => perform(async () => {
    await api("/auth/logout", {method:"POST"});
    clearSession();
  });
  content.onsubmit = event => {
    event.preventDefault();
    const form = event.target, action = form.dataset.act;
    const body = Object.fromEntries(new FormData(form));
    perform(async () => {
      if (action === "change") {
        await api("/auth/password", {method:"POST", body});
        clearSession();
        return;
      }
      if (action === "create") await api("/auth/users", {method:"POST", body});
      if (action === "reset") await api(`/auth/users/${form.dataset.id}`, {method:"PATCH", body});
      if (action === "member") await api(members(), {method:"PUT", body});
      form.reset();
      await render();
      feedback.classList.add("success");
      feedback.textContent = action === "member" ? `已更新 ${project} 的项目权限` : "账号已更新";
    });
  };
  content.onclick = event => {
    const button = event.target.closest("button");
    if (!button || button.form) return;
    const {removeMember, enableUser, enabled, resetUser} = button.dataset;
    if (resetUser) {
      button.outerHTML = `<form data-act="reset" data-id="${resetUser}">${password("password","新密码，至少 12 位")}<button>确认重置</button></form>`;
      return;
    }
    if (!confirm(removeMember ? "移除此成员的项目访问权？" : "修改账号状态并注销其当前会话？")) return;
    perform(async () => {
      if (removeMember) await api(`${members()}/${removeMember}`, {method:"DELETE"});
      if (enableUser) await api(`/auth/users/${enableUser}`, {method:"PATCH", body:{enabled:enabled === "true"}});
      await render();
    });
  };
}
