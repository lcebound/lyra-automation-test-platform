# 测试平台执行架构

## 1. 一句话说明

平台把一次测试拆成五层：**协调器编排流程，MySQL 持久化任务和租约，节点注册表维护设备归属，Worker 只领取本节点任务，执行 Driver 把统一请求翻译成具体测试框架命令。**

它同时支持 Android 真机、Windows Client 和 Windows Dedicated Server，不使用 Airtest，也不会在 ADB、Gauntlet、CQTest、BuildGraph 或 ReplayBridge 失败时切换到另一套坐标脚本掩盖错误。

```mermaid
flowchart LR
    Caller["Web / CI 调用方"] --> API["FastAPI：认证、校验、入队"]
    API --> Queue[("MySQL execution_jobs")]
    Node["Node Registry：节点心跳 / 设备归属 / 健康"] --> Queue
    W1["Coordinator Worker"] --> Queue
    W2["Executor Worker"] --> Queue
    Queue --> Lease["资源租约"]
    W1 --> Runtime["公共执行运行时"]
    W2 --> Runtime
    Runtime --> Registry["ExecutionDriverRegistry"]
    Registry --> G["gauntlet.native"]
    Registry --> TA["unreal.target_automation"]
    Registry --> CQ["unreal.cqtest_profiled"]
    G --> Targets["Android / Windows Client / Windows Server"]
    TA --> Targets
    CQ --> Targets
    Targets --> Result["退出码 + TestReport + Log + CSV + Trace"]
    Result --> Queue
```

## 2. Worker、任务和资源不是一回事

这是这套架构最容易混淆的地方。

- **节点**：一台能够直接访问本机 ADB/Windows 运行时的执行主机，使用稳定且唯一的 `LYRA_NODE_ID` 注册。
- **Worker**：节点内的工作线程。协调器 Worker 只运行 `ci_pipeline` 和 `test_run_batch`；执行器 Worker 运行真实测试，避免协调器等待子任务时耗尽执行槽位。
- **任务**：需要做的工作，例如 `ci_pipeline`、`test_case_run` 或 `automation_run`。
- **资源**：任务执行期间需要独占的逻辑对象，例如某台 Android 设备、Windows Client 执行环境或 CI 协调器名额。
- **租约**：数据库中表示“哪个 Worker 当前占用了哪个资源”的记录，带心跳与过期时间。它不是线程，也不是单独的服务器。

Android 任务入队时根据设备注册表写入 `assigned_node_id`。分布式 Worker 不会领取未发现的 Android 设备，也不能领取属于其他节点的设备。

```text
Node A / Coordinator ──领取──> ci_pipeline ──占用──> coordinator:ci:device-001
Node A / Executor    ──领取──> test_case_run ──占用──> android:device-001
Node B / Executor    ──不能领取──> android:device-001
```

协调器与执行器使用独立处理器集合，但仍共享同一张 MySQL 任务表和统一租约协议。

## 3. 为什么至少需要两个 Worker

CI 协调器负责部署、创建测试用例子任务、等待子任务完成、执行质量门禁和发布结果。它在等待期间仍占用运行它的 Worker。

如果只有一个 Worker：

```text
唯一 Worker
  └─ 执行 ci_pipeline
       └─ 等待 test_case_run
            └─ 没有空闲 Worker 可以执行
```

这会形成自等待。因此 embedded 和 external 模式都至少启动两个 Worker：一个可以运行协调器，另一个可以执行它创建的子任务。Worker 更多时，不同设备上的子任务还能并行。

协调器池和执行器池物理分槽，保证协调器等待时仍有执行器处理子任务。`LYRA_COORDINATOR_WORKERS` 控制协调器数量；协调器资源按设备划分，因此不同设备上的 Pipeline 可以并行，同一设备仍严格串行。

## 4. 任务如何占用 Android 和 Windows 资源

任务入队时保存 `target_platform` 和 `target_id`，队列将它们转换为稳定的资源 ID：

| 目标 | 资源 ID | 并发规则 |
| --- | --- | --- |
| Android 真机 | `android:<serial>` | 同一设备串行，不同设备可并行 |
| Windows Client | `windows:client` | 所有 Client 任务互斥 |
| Windows Server | `windows:server` | Server 同类任务互斥，但与 Client 独立 |
| CI 协调器 | `coordinator:ci:<device_id>` | 同设备串行，不同设备可并行 |
| 批次协调器 | `coordinator:test-run-batch:<device_id>` | 同设备串行，不同设备可并行 |

Worker 领取任务时在同一事务中检查节点亲和、设备健康和全部目标资源，并创建 `execution_resource_claims`。领取查询通过 `NOT EXISTS` 排除已占用资源，不会因队首大量任务等待同一台设备而遮挡后面的空闲设备任务。

当前请求仍提交具体 `device_id`，但节点注册表已经持久化机型、Android 版本、标签、健康状态和所属节点。设备可被设置为 `degraded`、`quarantined` 或 `maintenance` 并停止调度。下一阶段可以在这些字段之上增加“任意满足标签的设备”选择器；最终互斥单位仍是具体的 `android:<serial>`。

## 5. 两种租约分别解决什么问题

平台中存在两个不同层次的租约，它们不能混为一谈。

### 执行资源租约

`execution_resource_leases` 由持久化队列管理，生命周期通常等于一条任务的执行时间。Worker 周期性续租；进程异常退出后，租约过期，任务按 `max_attempts` 重试或失败。

它解决的是：

- 多个 Worker 不能同时操作同一台设备；
- API 与 Worker 分进程部署时仍然互斥；
- Worker 崩溃后资源能够自动释放并恢复任务。

### CI 设备业务租约

`ci_device_leases` 覆盖整条 CI 流水线，从分配设备到部署、执行用例和发布结果。CI 子任务可能一条接一条，但整个期间手动任务不能插入并污染 APK、账号或场景状态。

它解决的是：**多条执行任务之间，CI 仍需连续持有设备业务上下文。**

## 6. CI 协调器为什么叫“协调器”

协调器自己不负责实现 CQTest 或操作游戏。它像项目负责人一样连接多个步骤：

1. 校验构建产物和测试计划；
2. 获取 CI 设备业务租约；
3. 部署 Android APK，Windows 则校验对应构建路径；
4. 为每个用例创建 `test_case_run` 子任务；
5. 等待子任务并汇总状态；
6. 执行质量门禁；
7. 生成 manifest、JUnit 和最终流水线结果；
8. 释放设备业务租约。

它负责的是步骤间的顺序、状态和数据传递，所以叫协调器。Webhook 使用项目约定的固定 `CI_WEBHOOK_SECRET` 做共享密钥校验；执行架构不会为缺失或错误密钥增加绕过路径。

## 7. 执行 Driver 插件化

### 7.1 Driver 解决的问题

设备调度只回答“任务在哪个资源上运行”，Driver 回答“这个测试框架具体怎样运行”。

过去 `AutomationService` 同时包含 Gauntlet、UE.TargetAutomation 和带性能采集的 CQTest 命令分支，新增框架需要继续修改大方法。现在套件显式保存 `driver_id`，服务通过注册表选择 Driver：

| `driver_id` | 职责 | 支持目标 |
| --- | --- | --- |
| `gauntlet.native` | Lyra BootTest、原生 Gauntlet 性能节点 | Android、Windows Client、Windows Server |
| `unreal.target_automation` | `UE.TargetAutomation` 与 RunTest 过滤器 | Android、Windows Client、Windows Server |
| `unreal.cqtest_profiled` | CQTest、CSV Profiler、多人 Server 参数 | Android、Windows Client、Windows Server |

这里的执行 Driver 是平台内部的测试框架适配器，不是 Android 系统驱动，也不是 Unreal Automation Driver 插件本身。

### 7.2 Driver 接口边界

每个 Driver 负责三件事：

- `validate`：确认目标平台受支持；
- `build_command`：把统一的 suite、target 和请求转换为命令、报告目录与 Trace 路径；
- `evaluate_result`：根据进程退出码和该框架要求的 TestReport 给出统一通过判定。

公共执行运行时仍负责：

- 启动和终止子进程；
- 超时；
- 协作式取消；
- Worker 心跳；
- 日志尾部保存；
- CSV 与 Trace 产物收集；
- 最终状态持久化。

这样不会让每个插件重复实现容易出错的进程和租约逻辑。

### 7.3 为什么采用显式注册

注册表只接受应用启动时显式创建的内部 Driver，不扫描目录、不动态执行第三方 Python 包：

```python
registry.register(NativeGauntletDriver(config, performance))
registry.register(TargetAutomationDriver(config, performance))
registry.register(ProfiledCqTestDriver(config, performance))
```

优点是扩展点清楚，同时避免任意插件加载带来的供应链和运行时不确定性。重复 `driver_id` 会直接拒绝，未知 `driver_id` 也会明确失败。

### 7.4 新增 Driver 的步骤

1. 继承 `ExecutionDriver`；如果仍基于 RunUAT/Gauntlet，可继承 `UnrealGauntletDriver` 复用公共参数。
2. 声明唯一 `id` 与 `supported_target_kinds`。
3. 实现命令参数和结果判定。
4. 在默认注册表中显式注册。
5. 为套件配置对应 `driver_id`。
6. 分别测试 Android 和 Windows 命令、失败退出码、缺失报告、超时与旧记录恢复。

主要代码位置：

- `backend/app/services/execution_drivers/base.py`：Driver 接口与 Gauntlet 公共实现；
- `backend/app/services/execution_drivers/registry.py`：显式注册表；
- `backend/app/services/execution_drivers/native_gauntlet.py`：原生 Gauntlet；
- `backend/app/services/execution_drivers/target_automation.py`：TargetAutomation；
- `backend/app/services/execution_drivers/profiled_cqtest.py`：带性能参数的 CQTest；
- `backend/app/services/automation.py`：套件选择、公共运行时和持久化。

## 8. 从请求到结果的完整时序

```mermaid
sequenceDiagram
    participant C as Web/CI
    participant A as FastAPI
    participant Q as Persistent Queue
    participant W as Worker
    participant D as Execution Driver
    participant T as Android/Windows

    C->>A: 提交 suite、平台、设备、RunTest
    A->>A: 参数与权限校验
    A->>D: validate + build_command
    A->>Q: 持久化任务和具体资源 ID
    W->>Q: claim
    Q-->>W: 任务 + 资源租约
    W->>D: 按 driver_id 获取 Driver
    W->>T: 执行生成的 RunUAT 命令
    W->>Q: 周期性心跳续租
    T-->>W: 退出码、TestReport、日志、CSV、Trace
    W->>D: evaluate_result
    D-->>W: 统一通过/失败判定
    W->>Q: 保存结果并释放资源租约
```

命令在入队前生成并随运行记录持久化，Worker 执行时按运行记录中的 `driver_id` 选择相同的结果规则。旧记录没有 `driver_id` 时，会根据历史 `suite_id` 映射到对应 Driver，避免升级后无法恢复。

## 9. 状态、重试和严格结果判定

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running: Worker claim + resource lease
    queued --> canceled: 入队后、领取前取消
    running --> passed: Driver 严格判定通过
    running --> failed: 退出码/报告/断言失败
    running --> canceled: 协作式取消
    running --> queued: 租约过期且仍可重试
    passed --> [*]
    failed --> [*]
    canceled --> [*]
```

- `unreal.target_automation` 和 `unreal.cqtest_profiled`：退出码必须为 0，并且 `TestReport/index.json` 至少成功 1 项，`failed`、`inProcess`、`notRun` 都必须为 0。
- `gauntlet.native`：退出码必须为 0；原生 Gauntlet 节点不强制 Automation TestReport。
- 非零退出码和超时一定失败，磁盘上的旧报告不能把当次进程失败改成通过。
- 取消会终止进程树，状态为 `canceled`，不会被普通失败覆盖。

## 10. 运行方式

开发环境默认由 FastAPI 启动两个 embedded Worker：

```powershell
$env:LYRA_WORKER_MODE="embedded"
$env:LYRA_EMBEDDED_WORKERS="2"
.\start_backend.ps1
```

API 与执行进程也可以分离：

```powershell
$env:LYRA_WORKER_MODE="external"
$env:LYRA_WORKER_TOKEN="<控制面与Worker共享的独立随机值>"
$env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN="<仅供Unreal Bridge握手的独立随机值>"
$env:LYRA_REPLAY_BRIDGE_CONTROL_URL="https://lyra-control.internal"
.\start_backend.ps1
.\start_worker.ps1 -WorkerCount 2
```

ReplayBridge WebSocket 由控制面网关持有，外置 Worker 通过受 `LYRA_WORKER_TOKEN` 保护的内部 RPC 操作这份连接状态；Worker 启动的 Unreal 进程则使用权限更小的 `LYRA_REPLAY_BRIDGE_CLIENT_TOKEN` 建立 WebSocket。`LYRA_REPLAY_BRIDGE_CONTROL_URL` 必须同时能被 Worker 和 Unreal 进程访问，跨主机部署不能填写 `127.0.0.1`。控制面多副本部署时，应将 WebSocket 与内部 RPC 固定路由到同一个 Bridge 网关实例。

外置 Worker 数量限制为 2–64。默认保留 1 个协调器 Worker，其余为执行器；可通过 `LYRA_COORDINATOR_WORKERS` 调整。增加 Worker 只增加执行槽位，真正能否并行仍由节点亲和、设备健康和资源租约决定。

Windows Client、Dedicated Server 和 Editor 都是节点本地资源。调度器在入队时优先采用 Android 设备所属节点，其次采用请求显式给出的 Windows 节点 ID或 `LYRA_DEFAULT_WINDOWS_NODE_ID`；仅有一个可用 Windows 节点时自动选择。锁键采用 `windows:<node-id>:<role>`，因此同节点同角色互斥、跨节点同角色可并行。多节点下无法确定归属的 Windows Job 不允许被节点 Worker 领取。

Artifact 默认仍写入仓库 `data/`；设置 `LYRA_ARTIFACT_ROOT` 后，CI、录制、混沌、性能故障和压测产物统一写入该共享根目录。控制面提供受根目录约束的 manifest、下载和保留期清理接口。清理默认只预览候选，只有显式传入 `dry_run=false` 才删除支持的一级运行目录；数据库文件不属于清理命名空间。

可通过以下接口观察运行状态：

- `GET /api/execution/jobs`：任务状态、尝试次数、Worker 与错误；
- `GET /api/execution/summary`：队列数量、最老排队时长、待设备分配任务和过期租约；
- `GET /api/execution/nodes`：执行节点、心跳、地域、标签和容量；
- `PATCH /api/execution/nodes/{node_id}`：将节点切换为 `draining`、`ready` 或 `offline`；
- `GET /api/devices`：全局设备清单、所属节点和健康状态；
- `PATCH /api/execution/devices/{device_id}`：隔离、维护或恢复设备；
- `GET /api/execution/resources`：当前执行资源租约；
- `POST /api/execution/jobs/{job_id}/cancel`：取消任务。
- `POST /api/execution/jobs/{job_id}/assign`：显式指派仍在排队的 Windows 任务；Android 不允许绕过设备归属；
- `GET /api/artifacts/manifest`、`GET /api/artifacts/download`：统一查看和下载共享产物；
- `POST /api/artifacts/retention/cleanup`：预览或执行限定命名空间的保留期清理。
- `GET /api/ready`：数据库、共享产物和执行节点就绪门禁；
- `GET /metrics`：低基数 Prometheus 平台指标。

## 11. 本次实现验证

- Driver 专项、Android/Windows 命令和严格结果判定测试：27 项通过，1 项真实 Android 环境测试跳过。
- 后端全量回归：352 项通过，2 项跳过。跳过项分别是当前环境没有可执行目标的 Android 实机流，以及未显式配置 `MYSQL_TEST_DATABASE_URL` 的隔离 MySQL 破坏性测试。
- LyraTestAgent 回归：56 项通过。
- `pyflakes` 静态检查通过。
- Unreal `LyraEditor Win64 Development` 编译通过；`LyraClient Android Development` 的 arm64 原生编译和 APK 打包通过。
- 前端为原生静态 JavaScript，没有 npm 构建任务；`api-client.js` 和 `app.js` 均通过 `node --check`。

未连接真实 Android 设备时，不把 demo 结果记作真机通过。

## 12. 面试时可以怎样概括

> 我把执行系统分成编排、调度、节点控制、运行时和框架适配五层。节点通过心跳上报本机设备，Android 任务按设备归属绑定节点；协调器和执行器使用独立 Worker 池，协调器租约按设备划分。任务领取时原子获取全部资源并递增 fencing token，旧 Worker 丢失租约后不能提交结果。框架侧采用显式 Driver 注册，因此新增框架不会修改节点调度和资源互斥逻辑。
