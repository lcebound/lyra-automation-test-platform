/* Device observations refresh independently of task forms and their selections. */
const deviceHealthLabels = {
  healthy: "检查正常", recovering: "恢复确认中", suspect: "疑似响应异常",
  unresponsive: "持续无响应", disconnected: "连接断开", unauthorized: "调试未授权",
  booting: "启动中", unknown: "状态未知", stale: "监控数据过期", not_monitored: "未启用巡检",
};

function deviceHealthHtml(device) {
  const health = device.monitor || { status: "not_monitored" };
  const status = deviceHealthLabels[health.status] ? health.status : "unknown";
  return `<div data-device-health="${escapeHtml(status)}">
    <span>${escapeHtml(deviceHealthLabels[status])} · ${device.schedulable === false ? "暂停调度" : "允许调度"}</span><br />
    <span>节点：${escapeHtml(device.owner_node_id || "未登记")}</span><br />
    <span>${escapeHtml(health.reason || "")}</span><br />
    <span>最近检查：${escapeHtml(health.checked_at ? new Date(health.checked_at).toLocaleString() : "尚无结果")}</span>
  </div>`;
}

let refreshingDeviceHealth = false;
let lastDeviceHealthDevices = [];
let deviceStreamController = null;
let deviceStreamConnected = false;
let deviceStreamLastEvent = 0;
let deviceStreamRetryAt = 0;
async function refreshDeviceHealth() {
  if (refreshingDeviceHealth || document.hidden) return;
  refreshingDeviceHealth = true;
  try {
    const devices = await getJson("/api/devices", { signal: AbortSignal.timeout(5000), promptForToken: false });
    if (deviceStreamConnected) return;
    lastDeviceHealthDevices = devices;
    renderDevices(lastDeviceHealthDevices, false);
  } catch (_error) {
    if (deviceStreamConnected) return;
    // A failed platform query must not leave the previous green cards visible.
    renderDevices(lastDeviceHealthDevices.map(device => ({ ...device, schedulable: false,
      monitor: { ...device.monitor, status: "unknown", fresh: false, reason: "无法获取平台设备状态" },
    })), false);
  } finally {
    refreshingDeviceHealth = false;
  }
}

function markDeviceHealthUnknown() {
  renderDevices(lastDeviceHealthDevices.map(device => ({ ...device, schedulable: false,
    monitor: { ...device.monitor, status: "unknown", fresh: false, reason: "设备状态推送已断开，正在重新连接" },
  })), false);
}

async function connectDeviceHealthStream() {
  if (deviceStreamController || document.hidden || Date.now() < deviceStreamRetryAt) return;
  const controller = new AbortController();
  deviceStreamController = controller;
  deviceStreamLastEvent = Date.now();
  let reader;
  try {
    const response = await window.LyraApiClient.requestStream(API_ORIGIN, "/api/devices/events", { signal: controller.signal });
    if (!response.body || !response.headers.get("content-type")?.includes("text/event-stream")) throw new Error("Device stream unavailable");
    reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    deviceStreamLastEvent = Date.now();
    while (!controller.signal.aborted) {
      const { done, value } = await reader.read();
      if (done) throw new Error("Device stream ended");
      pending += decoder.decode(value, { stream: true }).replaceAll("\r", "");
      if (pending.length > 4 * 1024 * 1024) throw new Error("Device stream frame too large");
      let separator;
      while ((separator = pending.indexOf("\n\n")) >= 0) {
        const frame = pending.slice(0, separator);
        pending = pending.slice(separator + 2);
        deviceStreamLastEvent = Date.now();
        if (frame.startsWith(":")) continue;
        const data = frame.split("\n").filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
        if (!data) continue;
        const devices = JSON.parse(data);
        if (!Array.isArray(devices)) throw new Error("Invalid device snapshot");
        lastDeviceHealthDevices = devices;
        deviceStreamConnected = true;
        renderDevices(devices, false);
      }
    }
  } catch (_error) {
    if (!document.hidden) markDeviceHealthUnknown();
  } finally {
    controller.abort();
    if (reader) {
      try { await reader.cancel(); } catch (_error) { /* connection already closed */ }
      reader.releaseLock();
    }
    deviceStreamConnected = false;
    deviceStreamController = null;
    deviceStreamRetryAt = Date.now() + 5000;
  }
}

window.setInterval(() => {
  if (document.hidden) {
    deviceStreamController?.abort();
    return;
  }
  if (deviceStreamController && deviceStreamLastEvent && Date.now() - deviceStreamLastEvent > 10000) {
    deviceStreamController.abort();
    markDeviceHealthUnknown();
  }
  if (!deviceStreamConnected) refreshDeviceHealth();
  connectDeviceHealthStream();
}, 2000);
