import { UserError } from "./ui.js";

export const backend = localStorage.getItem("paperops.backend") ||
  (location.pathname.startsWith("/console/") ? location.origin : "http://127.0.0.1:8000");


const sessionKey = "paperops.session:" + backend;
let token = sessionStorage.getItem(sessionKey);
export let profile;

export function storeSession(value) {
  token = value;
  sessionStorage.setItem(sessionKey, value);
}

export function clearSession() {
  token = null;
  sessionStorage.removeItem(sessionKey);
  location.reload();
}

export function role(pid) {
  return profile?.admin ? "admin" : profile?.roles[pid] || "none";
}

export function editable(pid) {
  return ["admin", "owner", "editor"].includes(role(pid));
}

export function manages(pid) {
  return ["admin", "owner"].includes(role(pid));
}

export async function loadProfile() {
  profile = await api("/auth/me");
  return profile;
}

export function hasSession() { return Boolean(token); }
function authHeader() { return token ? {Authorization: "Bearer " + token} : {}; }

export async function api(path, { method = "GET", body, filters = {} } = {}) {
  const url = new URL(backend + path);
  for (const [key, value] of Object.entries(filters)) {
    if (value !== "" && value != null) url.searchParams.set(key, value);
  }
  const id = crypto.randomUUID();
  const headers = { "X-Request-ID": id, ...authHeader() };
  if (body instanceof Blob) headers["Content-Type"] = "application/octet-stream";
  else if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(url, {
      method, headers, redirect:"error", cache:"no-store", body: body instanceof Blob ? body : JSON.stringify(body),
      signal: AbortSignal.timeout(path === "/agent/chat" ? 600000 : path === "/documents/literature/import" ? 120000 : 30000),
    });
  } catch {
    throw new UserError(`无法获得 ${path} 的响应，请检查后端地址、网络和跨域设置。X-Request-ID: ${id}`);
  }
  if (response.status === 401 && token && path !== "/auth/login") clearSession();
  const requestId = response.headers.get("X-Request-ID") || id;
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const hints = {
      404: "未找到对应记录，请刷新后再试。",
      409: "记录重复或已审批，请刷新后核对。",
      422: "提交内容未通过校验，请检查必填项和字段格式。",
      503: "服务暂时不可用，请检查后端配置。",
    };
    let detail = hints[response.status] || "请求失败，请稍后重试。";
    if ([401, 403, 404, 409, 413, 422, 429, 503].includes(response.status) && typeof data?.detail === "string") {
      detail = data.detail;
    } else if (Array.isArray(data?.detail)) {
      detail += " " + data.detail.map(issue => issue.loc?.slice(1).join(".")).join("、");
    }
    throw new UserError(`${method} ${path} · ${response.status} · ${detail} X-Request-ID: ${requestId}`);
  }
  return data;
}

// POST 不能用 EventSource。按行解析，跨网络包保留未完成的 UTF-8 字符、行和事件。
export async function streamApi(path, body, onEvent) {
  let requestId = crypto.randomUUID();
  let reader;
  try {
    const response = await fetch(backend + path, {
      method: "POST", redirect:"error", body: JSON.stringify(body), signal: AbortSignal.timeout(600000),
      headers: { ...authHeader(), "Content-Type": "application/json", Accept: "text/event-stream", "X-Request-ID": requestId },
    });
    if (response.status === 401) clearSession();
    requestId = response.headers.get("X-Request-ID") || requestId;
    if (!response.ok || !response.headers.get("Content-Type")?.startsWith("text/event-stream")) {
      const message = {
        403: "当前项目需要编辑权限才能使用 Agent",
        404: "后端未提供流式对话，请检查后端地址或重启后端。",
        422: "请检查消息内容后重试。",
        503: "模型服务暂时不可用，请稍后重试。",
      }[response.status] || "对话服务暂时不可用，请检查后端连接。";
      throw new UserError(`${message}（${response.status}） X-Request-ID: ${requestId}`);
    }
    reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let buffer = "", event = "message", data = [];
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      // 分包恰好落在 CR 和 LF 中间时，等待下一包再判断换行符。
      const trailingCR = !done && buffer.endsWith("\r");
      const lines = (trailingCR ? buffer.slice(0, -1) : buffer).split(/\r\n|\r|\n/);
      buffer = lines.pop() + (trailingCR ? "\r" : "");
      for (const line of lines) {
        if (line === "") {
          if (data.length) {
            const payload = JSON.parse(data.join("\n"));
            await onEvent(event, payload, requestId);
            // 失败事件也可能带有后端根据已查记录整理的答复，保留其 failed 状态。
            if (event === "error" && path === "/agent/chat/stream" && payload.status === "failed" && payload.answer?.trim()) {
              return payload;
            }
            if (event === "error") throw new UserError(`${payload.detail} X-Request-ID: ${requestId}`);
            if (event === "done") return payload;
          }
          event = "message";
          data = [];
        } else if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (done) throw new Error();
    }
  } catch (error) {
    if (error instanceof UserError) throw error;
    throw new UserError(`对话连接中断，请检查网络后重试。X-Request-ID: ${requestId}`);
  } finally {
    if (reader) await reader.cancel().catch(() => {});
  }
}
