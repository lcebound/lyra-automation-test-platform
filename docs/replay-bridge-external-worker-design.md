# ReplayBridge 外置 Worker 连通方案原理

## 1. 问题背景

ReplayBridge 的 Unreal 连接通过 WebSocket 建立。原实现把连接保存在 FastAPI 进程内的 `ReplayBridgeHub` 字典中；embedded Worker 与 API 位于同一进程，因此能够直接看到连接。

生产环境使用 external Worker 后，Worker 会启动独立 Python 进程。它导入 `app.main` 时会创建另一份 `ReplayBridgeHub`，这份 Hub 与 API 进程没有共享内存，连接表始终为空。即使 Unreal 已经连接控制面，Worker 仍会判断设备未连接。此外，原先生成的 Bridge 地址固定为 `127.0.0.1`，远程节点启动的 Unreal 会错误连接自己所在的机器。

## 2. 改造后的职责边界

```text
Unreal Client / Server
        │ WebSocket + Bridge Client Token
        ▼
控制面 API 进程
ReplayBridge Gateway（唯一持有连接、事件队列和等待条件）
        ▲
        │ HTTPS 内部 RPC + Worker Token
        │
外置 Execution Worker
RemoteReplayBridgeHub（同步代理，接口与本地 Hub 一致）
```

控制面中的 `replay_bridge_gateway` 是 WebSocket 连接状态的所有者。API 进程和 embedded Worker 直接使用它；external Worker 根据 `LYRA_PROCESS_ROLE=worker` 与 `LYRA_WORKER_MODE=external` 自动切换为 `RemoteReplayBridgeHub`。

业务服务仍依赖原来的 Hub 方法，例如 `wait_connected`、`send`、`query_state` 和故障注入方法，不需要感知调用发生在本进程还是控制面。远程代理把这些同步调用转换为内部 HTTP RPC，控制面在真实 Gateway 上执行后返回结果。

## 3. RPC 设计

内部入口为 `POST /api/internal/replay-bridge/rpc`。请求只能选择代码中显式声明的操作，服务端使用逐项分派，不允许客户端提交任意 Python 方法名或进行反射调用。

长轮询方法的 HTTP 超时由业务超时加上传输余量得到，因此等待 Bridge 事件时不会被默认短超时提前中断。网关返回的断连、超时和非法状态会被代理统一转换为运行时错误，沿用既有任务失败和证据记录路径。

## 4. 地址与鉴权

生产部署使用三类不同权限的凭据：

- `LYRA_API_TOKEN` / `LYRA_ADMIN_TOKEN`：平台用户 API 权限；
- `LYRA_WORKER_TOKEN`：只用于 Worker 调用内部 ReplayBridge RPC；
- `LYRA_REPLAY_BRIDGE_CLIENT_TOKEN`：只用于 Unreal 建立 ReplayBridge WebSocket。

三类 Token 必须使用不同的长随机值。生产预检会检查缺失、弱值和复用。

`LYRA_REPLAY_BRIDGE_CONTROL_URL` 是 Worker 和它启动的 Unreal 进程都能访问的控制面 Origin。HTTP/HTTPS 会分别转换为 WS/WSS，并保留反向代理的路径前缀。远程节点不能使用 `127.0.0.1`。

示例：

```powershell
$env:LYRA_WORKER_MODE="external"
$env:LYRA_WORKER_TOKEN="<至少32位独立随机值>"
$env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN="<至少32位Bridge专用随机值>"
$env:LYRA_REPLAY_BRIDGE_CONTROL_URL="https://lyra-control.internal"
```

## 5. 进程启动顺序

`start_backend.ps1` 设置 `LYRA_PROCESS_ROLE=api`，创建 Gateway 并开放 WebSocket/RPC；`start_worker.ps1` 和 `app.worker` 在导入业务服务前设置 `LYRA_PROCESS_ROLE=worker`，确保服务构造时注入远程代理。

典型时序如下：

1. 控制面启动并创建 ReplayBridge Gateway；
2. 外置 Worker 启动，构造 RemoteReplayBridgeHub；
3. Worker 启动 Unreal，并传入由控制面地址生成的 WSS URL；
4. Unreal 使用 Bridge Client Token 连接控制面；
5. Worker 通过内部 RPC 等待连接、发送指令并等待事件；
6. 控制面在同一份 WebSocket 状态上完成操作并返回结果。

## 6. 多副本部署边界

当前 Gateway 状态仍保存在单个 API 进程内。控制面只有一个 Bridge 网关实例时链路完整；如果 API 扩展为多副本，入口层必须把 ReplayBridge WebSocket 与内部 RPC 固定路由到同一实例，或者把 Bridge Gateway 独立成有稳定地址的服务。

不能将 WebSocket 与 RPC 随机分发到不同 API 进程，否则会重新出现“连接存在于 A、Worker 查询 B”的状态分裂。

## 7. 验证策略

跨进程测试会实际启动一个独立的 Uvicorn 网关进程，再由测试进程中的 RemoteReplayBridgeHub 调用，覆盖连接查询、状态查询、故障方法和错误 Worker Token。另有测试覆盖：

- API/Worker 角色选择；
- HTTP 到 WS、HTTPS 到 WSS 的地址转换；
- Bridge Client Token 的 URL 编码与 WebSocket 鉴权；
- 非法控制面地址拒绝；
- 生产 Backend 与 Worker 配置门禁。

这些测试验证了 Python 控制面和 Worker 的真实进程边界。部署前仍应使用实际 Unreal Client/Server 做一次 WebSocket 握手和回放 smoke test。
