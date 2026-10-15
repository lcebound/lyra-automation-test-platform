/* Readiness of the general game testing Agent, queried through the platform. */
let agentConnectionRequestPending = false;
let backendConnectionRequestPending = false;

function renderAgentConnection(status) {
  const states = {
    checking: ["检查中", "正在检查测试 Agent 的服务状态"],
    connected: ["已连接", "测试 Agent 服务已就绪"],
    disconnected: ["未连接", "无法连接测试 Agent 服务"],
    not_ready: ["服务未就绪", "Agent 服务已响应，但尚未就绪"],
    unauthorized: ["连接未授权", "Agent 服务拒绝了连接状态检查"],
    invalid_response: ["状态异常", "Agent 服务返回了无法识别的就绪状态"],
    unknown: ["无法查询", "无法从平台获取 Agent 状态，请检查平台连接"],
  };
  const selected = Object.hasOwn(states, status) ? status : "unknown";
  const [label, description] = states[selected];
  const indicator = document.querySelector("#agentConnectionState");
  if (!indicator) return;
  indicator.dataset.status = selected;
  indicator.title = description;
  document.querySelector("#agentConnectionLabel").textContent = label;
}

function renderBackendConnection(status) {
  const states = {
    checking: ["检查中", "正在检查平台后端连接"],
    connected: ["已连接", "平台后端服务正常"],
    disconnected: ["未连接", "无法连接平台后端服务"],
    invalid_response: ["状态异常", "平台后端返回了无法识别的状态"],
  };
  const selected = Object.hasOwn(states, status) ? status : "invalid_response";
  const indicator = document.querySelector("#backendConnectionState");
  if (!indicator) return;
  indicator.dataset.status = selected;
  indicator.title = states[selected][1];
  document.querySelector("#backendConnectionLabel").textContent = states[selected][0];
}

async function refreshBackendConnection() {
  if (backendConnectionRequestPending) return;
  backendConnectionRequestPending = true;
  try {
    const result = await getJson("/api/health", { signal: AbortSignal.timeout(3000) });
    renderBackendConnection(result.status === "ok" ? "connected" : "invalid_response");
  } catch (_) {
    renderBackendConnection("disconnected");
  } finally {
    backendConnectionRequestPending = false;
  }
}

async function refreshServiceConnections() {
  await Promise.all([refreshBackendConnection(), refreshAgentConnection()]);
}

async function refreshAgentConnection() {
  if (agentConnectionRequestPending) return;
  agentConnectionRequestPending = true;
  try {
    const result = await getJson("/api/agent-connection");
    renderAgentConnection(result.status);
  } catch (_) {
    renderAgentConnection("unknown");
  } finally {
    agentConnectionRequestPending = false;
  }
}

function initializeAgentConnection() {
  window.setInterval(() => {
    if (!document.hidden) void refreshServiceConnections();
  }, 15000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) void refreshServiceConnections();
  });
}
