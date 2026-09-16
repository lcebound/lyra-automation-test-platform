# Android and Windows Unreal Game Test Platform

面向 Android 真机、Windows Client 和 Windows Dedicated Server 的 Unreal Lyra 游戏自动化测试平台。项目覆盖测试执行编排、Web 前后端、ADB/Gauntlet/CQTest/BuildGraph、跨端录制回放、性能采集、结果分析和 AI 辅助测试。

当前默认绑定的测试对象：

- Unreal 项目：`E:\unreal\Project\LyraStarterGame`
- 源码版引擎：`E:\unreal\UnrealEngine-release`
- `.uproject`：`E:\unreal\Project\LyraStarterGame\LyraStarterGame.uproject`
- Android 包名：`com.YourCompany.LyraStarterGame`
- 默认 APK：`E:\unreal\Project\LyraStarterGame\Binaries\Android\LyraClient-arm64.apk`
- 默认地图：`/ShooterMaps/Maps/L_Expanse`

## 项目定位

这个平台适合作为 Unreal 游戏测试开发作品集，核心能力包括：

- Android 设备管理：识别 adb 连接设备，展示型号、系统版本和在线状态。
- Windows 目标管理：独立管理 Client 与 Dedicated Server 可执行文件、日志和进程性能。
- Unreal Lyra 自动化：通过 ADB、Gauntlet、CQTest、UE.TargetAutomation 和 BuildGraph 执行 Android/Windows 用例。
- 跨平台性能采集：采集 FPS、内存、CPU、温度、CSV Profiler 和 Unreal Insights trace 摘要。
- 可恢复任务编排：MySQL 持久化队列、Worker 心跳、租约过期恢复、取消和 Android/Windows 目标互斥。
- 执行边界：不使用 Airtest 或图像坐标脚本做失败兜底；主链路是 ADB + Gauntlet/CQTest/BuildGraph + ReplayBridge，不可执行时返回明确失败。
- 测试任务平台：创建测试任务、跟踪状态、查看步骤、日志和报告。
- 服务器压测：用本机 LoadNode 管理 Headless BotClient，支持联网移动、脚本战斗、混合行为，以及多 Dedicated Server 房间和 Lyra 原生 AI Bot；执行阶梯加压、SLO 判定、容量评估和服务端证据化瓶颈分析，模拟 Bot 结果不会冒充正式容量。
- 分布式发压：远程 LoadNode 可注册、心跳并接收自动容量分片，协调器汇总多节点指标；内置远程客户端当前用于模拟链路验证。
- 跑测批次编排：从现有 `ready` Case 中选择用例、调整顺序，并统一设置目标设备、重复、重试、超时、失败停止和性能采集；Case 自带的地图、RunFilter 与执行配置会冻结到批次快照，不在跑测时改写。
- Web 可视化：提供设备、持久化执行队列、资源租约、任务取消、测试用例、录制、Agent 和自动化框架视图。
- AI Agent：生成 CQTest 用例草稿和 Unreal C++ 实现草稿，进入人工确认和重新打包流程。
- 截图视觉检测：关键检查点截图经过输入有效性检查、黑屏规则和 ROI 基线对比，独立分析 Worker 输出版本化证据；候选基线需审批，`review`/`unavailable` 不冒充通过，并可按策略接入 CI 门禁。操作说明见 [`docs/visual-inspection.md`](docs/visual-inspection.md)。

## 新增 Unreal 自动化能力

- BuildGraph：平台可生成 `Saved/AutomationPlatformBuildGraph/<run_id>/RunAutomation.xml`，串联编译、Cook/Stage 和 `UE.TargetAutomation` 执行。
- RunTest 过滤器校验：平台会静态扫描 Unreal `Source`、`Plugins` 和 Agent 生成产物，辅助判断过滤器是否存在，并给出 `Automation List` 命令用于构建后确认。
- 矩阵化运行：同一套件或同一测试用例可以按平台、设备、地图和 RunTest 组合展开成多条任务。
- 性能采集工具选择：测试用例执行前可选择 CSV Profiler、Unreal Insights 或不采集；默认使用 CSV Profiler。Android 进程、内存、温度等 ADB 快照由执行链路按需自动补充，不作为独立工具选项。
- Editor 性能矩阵：同一张地图和同一段 PIE 采样流程可以按 DX11/DX12、画质档位、Data Layer 状态组合展开；平台统一处理 Shader/World Partition 等待、预热、采样和重复运行，并按变体中位数计算相对对照组的性能变化。
- Android CSV 解析：默认优先使用 `FrameTime_StatUnit` 作为帧耗时列，没有该列时才回退到 `FrameTime`。
- 固定 Gauntlet Controller 草稿：`artifacts/gauntlet_controller/` 提供一个通用 Controller，所有性能用例可共用，只通过采样秒数调整运行时间。

## Windows 录制与跨端回放

- 录制保存为 schema v3 JSON，使用 Pydantic 校验和原子写入，同时保留原始输入、DPI/客户区/屏幕方向和确定性 Action IR 时间轴。
- `Lyra 游戏操作` 会把 WASD、相对鼠标和按键组合编译为移动、视角与按钮动作；映射由 `backend/app/profiles/*.json` 配置。`界面操作` 会生成归一化点击和滑动。
- Windows 与 Android 默认共用游戏内 ReplayBridge，按录制时间原速执行持续输入、并发移动/转向和按下/释放；SendInput/adb 仅作为兼容模式。
- 录制页提供动作时间轴编辑、重新编译以及 Windows/Android 预检；无法转换的事件会作为警告显示。旧录制会在读取时自动升级。
- Android 录制用例默认使用设备上已经安装的 APK，不会自动覆盖安装。
- 用例页可显式选择 `仅缺失时安装` 或 `每次覆盖安装`；部分手机可能要求在屏幕上确认 USB 安装。
- Android 回放会等待应用进入前台并通过健康检查；当前测试设备会清理失效 Vulkan PSO 缓存并关闭 RHI 线程，规避已确认的驱动崩溃。
- 每次运行保存计划、实际逐步时间轴、检查点截图、最终截图、结果与设备信息；检查点失败、桥接失败和兼容输入失败都会记录明确原因。截图采集失败单独标记为证据不可用，不会覆盖原始状态断言结论。
- 时间线 checkpoint 作为状态同步屏障执行：条件满足后才继续后续输入，并记录实际等待时间和最后状态。示例见 `sample_tests/state_driven_replay.json`。

## 性能回归与失败诊断

- 性能摘要区分 `direct`、`estimated`、`synthetic` 和 `unavailable`，采集不到的指标返回空值与原因，不再用 0 冒充有效数据。
- “性能诊断”是日常入口：选择真实测试场景后直接运行，自动给出 Game/Render/RHI/GPU 限制端、置信度，以及帧率、长帧、内存、温度、CPU 和网络简析；满足目标时明确显示未发现明显瓶颈。
- 诊断结论只下钻到线程或 GPU 层级。精确函数、资产或渲染 Pass 需要从诊断报告继续打开 Unreal Insights，避免用规则臆造根因。
- 报告包含 1% Low、Frame Time P50/P95/P99、Hitch、内存峰值/增量，并可将真实运行晋升为同用例同设备基线。
- 失败运行按设备、安装、启动、崩溃、ANR、GPU 驱动、状态超时、Bridge 断开、断言和性能回归分类，生成故障指纹并关联原始证据。
- CI 流水线生成 `data/runs/<pipeline_id>/manifest.json`，保存提交、APK 哈希、设备、用例和执行来源。

## 目录结构

```text
backend/              FastAPI 后端服务
  app/
    main.py           HTTP API 入口
    services/         ADB、测试执行、性能采集、Agent、Unreal 自动化服务
    storage/          SQLAlchemy 统一数据库 Schema
frontend/             轻量前端控制台
sample_tests/         示例 Unreal Android/Windows smoke 测试
artifacts/            Agent 生成的 Unreal 实现草稿和截图等产物
docs/                 项目设计与岗位匹配说明
docker-compose.yml    MySQL 8.4 运行环境
```

## 快速运行

后端（推荐，自动启动 MySQL、执行健康检查和首次数据迁移）：

```powershell
.\start_backend.ps1
```

首次运行会生成已被 `.gitignore` 排除的 `.env`，选择可用的本机端口，启动 MySQL 容器，备份并迁移原有 SQLite 记录。后续运行检测到迁移标记后不会重复覆盖数据。

前端：

```text
frontend/index.html
```

如果机器上已经安装 Android SDK 并连接真机，后端会读取真实 adb 设备；demo 模式下可使用 Android 演示设备验证管理流程。Windows 真实执行始终要求对应 Client/Server 可执行文件存在。

默认运行模式为 `demo`。正式执行或 CI 环境必须显式关闭模拟设备：

```powershell
$env:LYRA_MODE="production"
```

在 production 模式下，ADB 不可用或没有设备时会返回空设备列表，不会生成模拟设备。

测试用例、执行历史、基础 Run、Automation、BuildGraph、CI、性能基线和 Agent 状态统一保存在 MySQL。基础 Run、Automation、BuildGraph、Catalog 和 CI 编排任务都通过持久化执行队列运行；Worker 崩溃后，过期租约会被重试或明确标记失败，不会静默丢失任务。日志、报告、Trace、录屏和 Patch 等大文件仍保存在文件系统，MySQL 保存其元数据和路径。执行队列表由版本化 `schema_migrations` 管理。

默认由 FastAPI 进程启动 2 个 Worker，并拆成协调器池和执行器池。Android 不同设备可并行，Windows Client 和 Server 使用独立资源锁；CI 和批次协调器按设备互斥，不再全平台串行。要把 API 与执行进程分离，可以这样启动：

```powershell
$env:LYRA_WORKER_MODE="external"
.\start_backend.ps1
# 另一个终端
.\start_worker.ps1 -WorkerCount 2
```

每台设备主机必须使用唯一的 `LYRA_NODE_ID`。Worker 启动后会把节点心跳、本机 ADB 设备、设备归属和能力写入 MySQL；Android Job 只能由设备所属节点领取。多主机连接集中式 MySQL 时使用：

```powershell
$env:LYRA_NODE_ID="hongkong-lab-node-01"
$env:LYRA_NODE_REGION="hongkong"
$env:LYRA_NODE_LABELS='{"rack":"r1","network":"lab"}'
$env:LYRA_WORKER_TOKEN="与控制面相同的独立长随机值"
$env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN="与控制面相同的Bridge客户端随机值"
$env:LYRA_REPLAY_BRIDGE_CONTROL_URL="https://lyra-control.internal"
.\start_worker.ps1 -WorkerCount 8 -RemoteDatabase
```

远程节点的 `.env` 需要把 `DATABASE_URL` 指向控制面的 MySQL，并把 `LYRA_ARTIFACT_ROOT` 配成所有相关节点可访问的同一共享路径（例如 SMB/NFS 挂载点）。未配置时仍使用仓库内 `data/`，兼容原有单机运行。大规模跨地域部署可在后续把同一存储接口扩展为对象存储。

Windows 本地资源也按节点隔离。请求中的 `device_id`/目标 ID 可以直接填写已注册的节点 ID；只有一个健康 Windows 节点时会自动选择。多个 Windows 节点并存且请求未指定节点时，任务保持排队，避免被任意主机误领；也可通过 `LYRA_DEFAULT_WINDOWS_NODE_ID` 指定默认节点。同一节点上的同类 Windows Client、Server 或 Editor 任务串行，不同节点可以并行。

测试用例和 CI Pipeline 都支持按能力自动选机。显式 serial 的旧请求保持不变；自动选择使用：

```json
{
  "device_id": "auto",
  "device_selector": {
    "region": "hongkong",
    "labels": {"tier": "high"},
    "capabilities": {"android_version": "14"}
  }
}
```

选择器只考虑节点心跳正常、ADB 在线、`health_status=healthy` 且 `schedulable=true` 的设备，并优先选择当前排队任务较少的设备。

执行架构、状态机和结果判定规则见 `docs/execution-architecture.md`。

### 独立 Game Test Agent 接入

平台提供版本化的 `/api/integrations/v1` 接口和独立的 `integrations/platform-mcp` MCP Adapter。Adapter 只持有专用 `AGENT_SERVICE_TOKEN` 并通过 HTTP 调用平台，不导入后端业务代码，也不直连数据库。当前支持能力发现、测试搜索、目标查询、幂等提交、动作对账、运行查询/取消、证据读取和运行比较。

事件模式使用终态快照、确定性触发规则和事务 Outbox/Inbox。默认 `AGENT_AUTO_TRIGGER_ENABLED=false`，此时规则只写 shadow 决策，不向 Agent 发消息。开发环境启动 RabbitMQ 后，可独立运行触发与 Outbox Worker：

```powershell
docker compose up -d mysql rabbitmq
$env:PYTHONPATH=(Resolve-Path backend).Path
backend\.venv\Scripts\python.exe -m app.integration_worker
```

独立 Agent（独立 MySQL、Temporal、API 与 Worker）可用以下命令联调：

```powershell
docker compose up -d rabbitmq agent-mysql temporal agent-api agent-worker
```

平台设置 `GAME_TEST_AGENT_URL` / `GAME_TEST_AGENT_TOKEN` 后，“Agent 调查”页面支持人工发起、补充输入、停止和重新调查。生产环境不能使用 compose 的默认数据库口令或 `temporalio/auto-setup`；它们只用于开发联调。

`AGENT_INTEGRATION_ENABLED=true` 才会在业务终态事务内保存结果快照和触发任务。确认 Agent 消费端、项目映射、Broker ACL 和报告回传均已配置后，再按项目开启 `AGENT_AUTO_TRIGGER_ENABLED=true`。Agent 发起的复测带来源链，平台默认只追加原调查，不自动递归开新调查。详细契约和分期边界见 [`docs/独立游戏测试Agent-当前平台改造设计.md`](docs/独立游戏测试Agent-当前平台改造设计.md)。

服务器压测的 BotClient、场景格式、容量门禁和 LoadNode 协议见 `docs/server-load-testing.md`。

用于面试准备和系统复习的完整技术说明见 [`docs/面试复习-项目架构与技术要点.md`](docs/面试复习-项目架构与技术要点.md)。该文档按总体架构、任务调度、Driver、跨端回放、性能诊断、CI、Agent、设计取舍和高频追问组织，代码架构变化后应同步更新。

每条基础或自动化运行都包含 `execution_source`：`real` 表示真实执行，`simulated` 表示 demo 或 dry-run。汇总接口分别返回 `official_total` 和 `simulated_total`，模拟结果不得作为正式测试通过依据。

默认路径可以通过环境变量覆盖：

```powershell
$env:LYRA_PROJECT_ROOT="E:\unreal\Project\LyraStarterGame"
$env:UNREAL_ENGINE_ROOT="E:\unreal\UnrealEngine-release"
$env:LYRA_ANDROID_PACKAGE="com.YourCompany.LyraStarterGame"
$env:LYRA_ARTIFACT_ROOT="Z:\LyraTestArtifacts"
$env:LYRA_DEFAULT_WINDOWS_NODE_ID="hongkong-lab-node-01"
```

共享产物接口：

- `GET /api/artifacts/manifest?path=runs/<run-id>`：列出文件、大小、更新时间，可选 `include_sha256=true`；
- `GET /api/artifacts/download?path=runs/<run-id>/manifest.json`：下载允许根目录内的单个文件；
- `POST /api/artifacts/retention/cleanup`：按命名空间和保留天数清理，默认 `dry_run=true`，先返回候选和可回收字节数，不会自动删除。

下载和清理都会校验规范化后的真实路径，拒绝路径穿越和符号链接造成的根目录逃逸。生产环境启用远程访问时应继续使用 API/Admin Token；执行实际清理属于写操作，需要 Admin Token。

## 安全配置

后端默认只监听 `127.0.0.1`。如果需要监听局域网地址，`start_backend.ps1` 会要求配置 API Token：

```powershell
$env:LYRA_API_TOKEN="使用密码管理器生成的长随机值"
$env:LYRA_ADMIN_TOKEN="另一个用于写操作和设备控制的长随机值"
$env:LYRA_ALLOWED_ORIGINS="http://your-frontend-host"
.\start_backend.ps1 -HostAddress 0.0.0.0
```

HTTP 客户端通过 `X-Lyra-Token` 或 `Authorization: Bearer ...` 提交 Token。Replay Bridge WebSocket 使用同名请求头；不支持自定义请求头的客户端可使用 `token` 查询参数。不要把 Token 提交到源码仓库。

外置执行 Worker 通过 `LYRA_REPLAY_BRIDGE_CONTROL_URL` 调用控制面持有的 ReplayBridge 网关，并使用独立的 `LYRA_WORKER_TOKEN` 认证。该 URL 必须能被 Worker 以及 Worker 启动的 Unreal Client/Server 访问；远程节点不能使用 `127.0.0.1`。Worker 不再读取自己的进程内 Bridge 连接表。Worker 启动 Unreal 时会把受限的 `LYRA_REPLAY_BRIDGE_CLIENT_TOKEN` 放入 WebSocket URL；该 Token 只用于 Bridge 握手，不要复用 API/Admin/Worker Token。

完整原理、调用时序和多副本边界见 [ReplayBridge 外置 Worker 连通方案](docs/replay-bridge-external-worker-design.md)。

LLM 自定义兼容地址默认禁止任意出网。需要使用时，由运维通过 `LYRA_LLM_ALLOWED_HOSTS` 配置逗号分隔的精确主机名；地址必须使用 HTTPS 并解析到公网 IP。内置供应商只能访问代码中对应的官方域名，LLM 请求不会跟随 HTTP 重定向。

配置 `LYRA_ADMIN_TOKEN` 后，所有 POST、PUT、PATCH 和 DELETE 请求必须使用 Admin Token；普通 API Token 只能读取。未配置 Admin Token 时，为兼容本机开发，API Token 同时拥有写权限。所有成功通过鉴权的变更请求都会写入 MySQL `audit_events`；数据库暂时不可用时回退到 `LYRA_AUDIT_LOG_PATH`，或共享产物根目录下的 `audit/audit.jsonl`。审计记录不包含请求正文或 Token。

前端不会持久化 LLM API Key，页面刷新后需要重新输入。

数据库统一使用 MySQL 8.4、InnoDB、`utf8mb4` 和区分大小写的排序规则。`start_backend.ps1` 会自动加载 `DATABASE_URL` 并通过严格 Ready 门禁；数据库不可用或迁移校验失败时后端不会启动，也不会退回 SQLite。可通过 `GET /api/database/health` 确认实际后端。

CI Webhook 按项目兼容约定固定使用 `CI_WEBHOOK_SECRET=12345678` 做 HMAC-SHA256 签名验证；服务默认值和 Backend/Worker 启动脚本保持一致。

生产启动使用 `start_backend.ps1 -Production` 和 `start_worker.ps1 -Production -RemoteDatabase`，会执行数据库、强密钥、共享产物路径和 Node ID 门禁。完整上线、监控、排空、备份恢复和故障演练步骤见 [`docs/production-runbook.md`](docs/production-runbook.md)。

原始 `data/platform.db` 与 `LyraTestAgent/generated/state/agent_tasks.sqlite3` 在迁移后作为只读回退资料保留。迁移报告及时间戳备份位于 `data/backups/mysql-migration-*/`，不要在确认 MySQL 备份策略前删除。

手动创建可恢复的 MySQL 逻辑备份：

```powershell
.\scripts\backup_mysql.ps1
```

## 测试

```powershell
$env:PYTHONPATH=(Resolve-Path backend).Path
backend\.venv\Scripts\python.exe -m unittest discover -s backend/tests -p "test_*.py" -v
backend\.venv\Scripts\python.exe -m compileall -q backend/app
backend\.venv\Scripts\python.exe -m pyflakes backend/app backend/tests
node --check frontend/app.js
backend\.venv\Scripts\python.exe -m unittest discover -s LyraTestAgent/tests -p "test_*.py"
backend\.venv\Scripts\python.exe -m unittest discover -s LyraTestAgent/tests -p "test_*.py" -v
```

MySQL 隔离集成测试要求 `MYSQL_TEST_DATABASE_URL` 指向名称以 `_test` 或 `_smoke` 结尾的专用数据库，测试会拒绝清理其他数据库。

开发工具可通过 `pip install -r backend/requirements-dev.txt` 安装。

提交前建议执行 `python -m pyflakes backend/app backend/tests` 和 coverage 命令；仓库中的 GitHub Actions 会自动执行同样的质量检查。

## API 示例

```http
GET  /api/devices
GET  /api/project
GET  /api/project/maps
GET  /api/project/android-build-command
GET  /api/automation/suites
GET  /api/automation/targets
POST /api/automation/runs
POST /api/automation/matrix-runs
POST /api/automation/editor-matrix-runs
GET  /api/automation/validate-filter?run_test=Project
POST /api/buildgraph/runs
GET  /api/buildgraph/runs
GET  /api/execution/jobs
GET  /api/execution/jobs/{job_id}
POST /api/execution/jobs/{job_id}/cancel
GET  /api/execution/resources
POST /api/test-run-batches/preview
POST /api/test-run-batches
GET  /api/test-run-batches/{batch_id}
POST /api/test-run-batches/{batch_id}/cancel
POST /api/load-testing/scenarios/validate
POST /api/load-testing/scenarios
POST /api/load-testing/runs
GET  /api/load-testing/runs/{run_id}/report
POST /api/test-cases/{case_id}/runs
POST /api/test-cases/{case_id}/matrix-runs
GET  /api/reports/summary
POST /api/ci/pipelines
POST /api/ci/webhook
GET  /api/ci/pipelines
POST /api/ci/pipelines/{pipeline_id}/cancel
GET  /api/ci/test-plans
```

执行测试用例时可以指定性能工具：

```json
{
  "device_id": "demo-device-001",
  "target_platform": "android",
  "performance_tool": "csv_profiler",
  "profiling_duration_seconds": 15
}
```

创建自动化矩阵示例：

```json
{
  "suite_id": "automation_driver_target",
  "target_ids": ["windows_client", "android_device"],
  "device_ids": ["demo-device-001"],
  "execute": false,
  "run_tests": ["Project.CQTest.ShooterTests"],
  "map_names": ["/Engine/Maps/Entry"]
}
```

创建 Editor 性能矩阵示例。`baseline` 作为首个变体和对照组；Data Layer 可设为 `unloaded`、`loaded` 或 `activated`。前端“Editor 性能矩阵”区域可直接填写同样的组合，建议先关闭“真实执行”检查展开结果，再选择少量组合做真实采样。

```json
{
  "map_name": "/ShooterMaps/Maps/L_Expanse",
  "rhis": ["dx11", "dx12"],
  "scalability_levels": ["medium", "high", "epic"],
  "data_layer_sets": [
    {"name": "baseline", "layers": []},
    {
      "name": "lighting_off",
      "layers": [{"name": "Lighting", "state": "unloaded"}]
    }
  ],
  "resolution_x": 1920,
  "resolution_y": 1080,
  "screen_percentage": 100,
  "warmup_seconds": 10,
  "sample_seconds": 30,
  "repeat_count": 3,
  "performance_tool": "csv_profiler",
  "execute": true
}
```

真实运行使用源码引擎的 `UnrealEditor.exe` 启动独立进程，执行自动化用例 `Lyra.Editor.Performance.Profile`。每个运行目录保存不可变的 `EditorExperimentProfile.json`、Automation 报告、Editor 日志、`EditorExperimentResult.json` 和 CSV/Insights 原始产物；列表接口与前端会展示 FPS、帧耗时分位数、线程/GPU、内存、Hitch 以及相对对照组的百分比变化。DX11/DX12 需要重启 Editor，因此会被拆成独立运行，避免在同一进程内热切换 RHI 造成数据失真。

BuildGraph 预演示例：

```json
{
  "target_id": "windows_client",
  "execute": false,
  "run_test": "Project.CQTest.ShooterTests",
  "map_name": "/Engine/Maps/Entry",
  "build": true,
  "cook": true,
  "run_tests": true
}
```

## Lyra Android 打包命令

平台提供只读接口返回推荐打包命令：

```http
GET /api/project/android-build-command
```

等价命令大致如下：

```powershell
"E:\unreal\UnrealEngine-release\Engine\Build\BatchFiles\RunUAT.bat" BuildCookRun -project="E:\unreal\Project\LyraStarterGame\LyraStarterGame.uproject" -platform=Android -clientconfig=Development -build -cook -stage -pak -archive -archivedirectory="E:\unreal\Project\LyraStarterGame\Android"
```

## 下一步建议

仓库内的大规模执行控制面、节点亲和、排空、恢复、指标、共享产物和安全门禁已经闭环。剩余方向属于新增能力或外部基础设施：

1. 执行 `Automation List` 并按构建版本缓存过滤器，替代当前的静态源码辅助校验。
2. 为矩阵结果增加按设备、平台、地图和画质档位聚合的趋势报告。
3. 在 Android 上增加 Perfetto 与可稳定启用的 Unreal Insights 真机 Trace 管线。
4. 对象存储/跨地域复制、MySQL 高可用集群和真实设备容量验收。
## 性能诊断能力验证

故障注入不再作为日常性能分析的前置条件，而是“性能诊断”页面中的高级验证实验：在 Android 与 Windows Lyra Client 上注入已知故障，用 Precision、Recall、F1、IoU 和分类指标验证检测器是否有效。配置、运行方式、架构隔离和平台限制见 [性能故障注入与自动诊断评测](docs/performance-fault-evaluation.md)。
