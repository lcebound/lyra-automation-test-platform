(function attachLyraApi(global) {
  "use strict";
  const TOKEN_KEY = "lyraTestPlatform.apiToken";

  async function requestJson(baseUrl, path, options, retried = false) {
    const requestOptions = { ...(options || {}) };
    if (!requestOptions.method || requestOptions.method.toUpperCase() === "GET") {
      requestOptions.cache = "no-store";
    }
    const headers = new Headers(requestOptions.headers || {});
    const token = sessionStorage.getItem(TOKEN_KEY) || "";
    if (token) headers.set("X-Lyra-Token", token);
    requestOptions.headers = headers;
    let response;
    try {
      response = await fetch(`${baseUrl}${path}`, requestOptions);
    } catch {
      throw new Error(`无法连接后端服务（${baseUrl}），请先运行 start_backend.ps1`);
    }
    if (response.status === 401) {
      sessionStorage.removeItem(TOKEN_KEY);
      if (!retried) {
        const supplied = global.prompt("请输入 Lyra 平台 API Token（仅保存在当前浏览器会话）：", "");
        if (supplied?.trim()) {
          sessionStorage.setItem(TOKEN_KEY, supplied.trim());
          return requestJson(baseUrl, path, options, true);
        }
      }
      throw new Error("API 未授权，需要有效的平台访问令牌。");
    }
    if (!response.ok) {
      let detail = "";
      try {
        const body = await response.json();
        detail = body.detail ? `：${body.detail}` : "";
      } catch {
        detail = "";
      }
      throw new Error(`HTTP ${response.status}${detail}`);
    }
    return response.json();
  }

  global.LyraApiClient = Object.freeze({ requestJson });
})(window);
