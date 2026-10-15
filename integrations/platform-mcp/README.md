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

## Starting with the platform

`./start_backend.ps1` now starts this MCP companion automatically, including when
it reuses an already healthy backend. The default endpoint is
`http://127.0.0.1:8010/mcp`. On first use it creates this package's separate `.venv`
and installs `requirements.lock`. `AGENT_SERVICE_TOKEN` is passed to the companion
as `PLATFORM_SERVICE_TOKEN` through its environment; the token is never printed
or included in process arguments. Configure the platform service identity as
usual before launching tests.

The MCP service runs in the background and remains available for backend
restarts. Subsequent starts validate its MCP identity and reuse it. Logs and PID
metadata are under `data/platform-mcp/`. An occupied non-MCP port or a managed
MCP service bound to another backend/project causes an explicit startup error;
the launcher never terminates an existing service.

Use `-McpPort 8011` for a separate companion or `-SkipMcp` for an additional
backend instance that should not launch one. `-McpPython <path>` (or
`LYRA_MCP_PYTHON`) selects an existing Python environment instead of creating the
package environment. The companion always binds loopback.

To start only MCP for an existing backend:

```powershell
./scripts/start_platform_mcp.ps1 -BackendUrl http://127.0.0.1:18080
```
