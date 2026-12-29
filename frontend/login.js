import { api, backend, hasSession, loadProfile, storeSession } from "./api.js";
import { $ } from "./ui.js";

const form = $("#login-form"), note = $("#login-note");
const submit = form.querySelector("button");
$("#login-host").textContent = backend;
$("#login-local").hidden = !localStorage.getItem("paperops.backend");
$("#login-local").onclick = () => {
  localStorage.removeItem("paperops.backend");
  location.reload();
};

async function start() {
  if (hasSession()) {
    try {
      await loadProfile();
      await import("./app.js");
      document.body.classList.remove("locked");
      return;
    } catch {
      note.textContent = "无法恢复会话，请刷新页面或重新登录。";
      submit.disabled = false;
      return;
    }
  }
  try {
    const { initialized } = await api("/auth/status");
    note.textContent = "";
    $("#first-account").hidden = initialized;
    form.hidden = !initialized;
    submit.disabled = !initialized;
    if (initialized) form.elements.username.focus();
  } catch {
    note.textContent = "暂时无法连接登录服务，请检查后端地址并重启 FastAPI。";
  }
}

form.onsubmit = async event => {
  event.preventDefault();
  note.textContent = "";
  submit.disabled = true;
  try {
    const result = await api("/auth/login", {method:"POST", body:Object.fromEntries(new FormData(form))});
    form.reset();
    storeSession(result.access_token);
    await start();
  } catch (error) {
    note.textContent = error.message;
    form.elements.password.value = "";
    submit.disabled = false;
  }
};
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
start();
