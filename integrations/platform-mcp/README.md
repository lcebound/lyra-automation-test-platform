# Lyra Platform MCP Adapter

This is a separate process and dependency environment. It never imports the
platform backend or connects to its database; every tool calls the versioned
Integration API over HTTP.

Required environment:

- `PLATFORM_API_URL`, for example `http://127.0.0.1:18080`
- `PLATFORM_SERVICE_TOKEN`, matching the platform `AGENT_SERVICE_TOKEN`
- `PLATFORM_PROJECT_ID`, used when a tool omits `project_id`

Install and run over stdio:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.lock
.venv\Scripts\python -m platform_mcp.server
```

Set `MCP_TRANSPORT=streamable-http` to serve `/mcp`; `MCP_HOST` and `MCP_PORT`
default to `127.0.0.1` and `8010`.
