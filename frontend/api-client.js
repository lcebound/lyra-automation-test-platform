(function attachLyraApi(global) {
  "use strict";
  const TOKEN_KEY = "lyraTestPlatform.apiToken";

  async function requestResponse(baseUrl, path, options, retried = false) {
    const requestOptions = { ...(options || {}) };
    const promptForToken = requestOptions.promptForToken !== false;
    delete requestOptions.promptForToken;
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
      if (!retried && promptForToken) {
        const supplied = global.prompt("请输入 Lyra 平台 API Token（仅保存在当前浏览器会话）：", "");
        if (supplied?.trim()) {
          sessionStorage.setItem(TOKEN_KEY, supplied.trim());
          return requestResponse(baseUrl, path, options, true);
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
    return response;
  }

  async function requestJson(baseUrl, path, options) {
    return (await requestResponse(baseUrl, path, options)).json();
  }

  async function requestStream(baseUrl, path, options) {
    return requestResponse(baseUrl, path, { ...options, promptForToken: false });
  }

  global.LyraApiClient = Object.freeze({ requestJson, requestStream });
})(window);
