# 大规模实机测试生产运行手册

## 1. 推荐拓扑

- 一组无状态 FastAPI 控制面实例，通过同一个 MySQL 主写端点读写任务与租约；API 与 Worker 启动迁移由 MySQL advisory lock 串行化，不再依赖人工安排首个实例。
- 每台设备主机运行一个外置 Worker 进程，使用稳定且全局唯一的 `LYRA_NODE_ID`，并连接同一个 MySQL。
- API 和所有 Worker 使用内容一致、路径表示也一致的 `LYRA_ARTIFACT_ROOT`。当前支持本地盘或 SMB/NFS 共享盘；跨地域对象存储属于外部基础设施扩展。
- 反向代理负责 TLS、请求大小限制和访问日志；API Token 与 Admin Token 使用不同的随机密钥，CI Webhook 按项目兼容约定固定为 `12345678`。
- 鉴权成功的写操作集中写入 MySQL `audit_events`；数据库故障时才回退共享目录中的 JSONL 审计日志。

仓库内 `docker-compose.yml` 是单机开发环境，不是 MySQL 高可用方案。生产环境应使用托管 MySQL 或具有自动故障转移、备份和时间点恢复能力的 MySQL 集群，并让 `DATABASE_URL` 指向其主写端点。

## 2. 上线前配置

最低要求：

```powershell
$env:DATABASE_URL="mysql+pymysql://tester:<password>@mysql-primary.internal:3306/game_test_platform?charset=utf8mb4"
$env:LYRA_ARTIFACT_ROOT="\\storage.internal\lyra-test-artifacts"
$env:LYRA_API_TOKEN="<至少32位随机值>"
$env:LYRA_ADMIN_TOKEN="<另一个至少32位随机值>"
$env:LYRA_WORKER_TOKEN="<仅控制面和执行Worker共享的至少32位随机值>"
$env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN="<仅用于Unreal Bridge握手的至少32位随机值>"
$env:LYRA_REPLAY_BRIDGE_CONTROL_URL="https://lyra-control.internal"
$env:CI_WEBHOOK_SECRET="12345678"
$env:LYRA_REQUIRE_EXECUTION_NODE="true"
$env:LYRA_DB_POOL_SIZE="10"
$env:LYRA_DB_MAX_OVERFLOW="20"
$env:LYRA_DB_MIGRATION_LOCK_TIMEOUT_SECONDS="120"
$env:LYRA_DB_STARTUP_ATTEMPTS="6"
$env:LYRA_DB_STARTUP_RETRY_SECONDS="1"
```

控制面使用 `./start_backend.ps1 -Production -HostAddress 0.0.0.0`。设备节点额外配置唯一 Node ID、地域、标签、Worker Token 和可达的 ReplayBridge 控制面 URL 后，使用 `./start_worker.ps1 -Production -RemoteDatabase -WorkerCount 8`。`-Production` 会拒绝 SQLite、弱密钥、缺失共享产物目录、不稳定的 Worker Node ID 或缺失的 Bridge 网关地址。

ReplayBridge WebSocket 终止在控制面，外置 Worker 通过受 `LYRA_WORKER_TOKEN` 保护的内部 RPC 操作同一份连接状态。当前部署应把 `LYRA_REPLAY_BRIDGE_CONTROL_URL` 固定指向承载 ReplayBridge WebSocket 的网关实例；如果控制面扩为多副本，需要在入口层为 WebSocket 与内部 RPC 配置同一 Bridge 网关或一致性路由，不能随机分发到不同进程。

数据库连接上限至少按以下公式预留：

`控制面实例数 × (LYRA_DB_POOL_SIZE + LYRA_DB_MAX_OVERFLOW) + Worker 主机数 × 同一数值 + 运维余量`

不要仅按设备数增加 Worker。单机执行槽位应同时受 CPU、内存、USB/ADB 稳定性和 Unreal 进程开销约束；通常从“连接设备数 + 1 个协调器槽位”开始压测，再逐步提高。

## 3. 探针和监控

- `GET /api/health`：仅表示 HTTP 进程存活，适合作为 liveness。
- `GET /api/ready`：检查数据库、产物盘、执行节点以及节点上报的产物根目录一致性；失败返回 HTTP 503，适合作为负载均衡 readiness。
- `GET /metrics`：Prometheus 文本指标，包含任务状态、最老排队时间、待节点分配、过期租约、节点/设备状态、资源锁和产物盘空间。该接口受 API Token 保护。

所有 HTTP 响应都会返回 `X-Request-ID`；平台接受格式安全的调用方 ID，也支持 W3C `traceparent` 和 `X-Job-ID`。执行 Job 会把创建请求的 request/trace ID 持久化，Worker 日志继续携带 request/job/trace 三类关联字段。默认日志格式是单行 JSON，可通过 `LYRA_LOG_LEVEL` 调整级别；仅本地人工调试时才建议把 `LYRA_LOG_FORMAT` 改为 `text`。

指标新增 HTTP 请求量、状态码和延迟直方图，数据库事务/探针延迟，最近 Job 耗时、重试和五分钟吞吐，设备健康比例，ADB 外部命令退出码/耗时，以及 LLM 调用次数、结果与延迟。标签只使用路由模板、组件、状态等有限集合，不写 request ID、Job ID、设备 ID 或文件路径，避免 Prometheus 高基数失控。

建议初始告警：

- `lyra_execution_queue_oldest_age_seconds > 300` 持续 10 分钟；
- `lyra_execution_waiting_node_assignment > 0` 持续 5 分钟；
- `lyra_execution_expired_leases > 0`；
- `lyra_execution_nodes{status="offline"} > 0`；
- 产物盘剩余空间低于 15%，或预计 7 天增长量大于剩余空间。

## 4. 节点维护和故障处理

滚动维护前先排空节点：

```http
PATCH /api/execution/nodes/<node-id>
Authorization: Bearer <admin-token>
Content-Type: application/json

{"status":"draining"}
```

`draining` 会阻止该节点领取新任务且不会被后续心跳自动恢复。等待节点 `active_jobs=0` 后停止 Worker。维护完成先启动 Worker，再 PATCH 为 `ready`。不要直接复用另一台仍在线主机的 Node ID；控制面会拒绝重复的活动 Node ID。

设备异常时 PATCH `/api/execution/devices/<serial>`，设置 `health_status=quarantined`。修复并完成人工冒烟后，再同时设置 `health_status=healthy`、`schedulable=true`。

自动选择到唯一 Windows 节点的排队任务可在该节点离线后迁往新的唯一节点；显式节点或 `LYRA_DEFAULT_WINDOWS_NODE_ID` 分配属于固定归属，不会静默漂移。任务分配策略、原始目标和原因保存在 Job 中便于审计。

多节点下等待归属的 Windows Job 可以调用 `POST /api/execution/jobs/<job-id>/assign` 并提交 `{"node_id":"<ready-node>"}` 手工指派。接口只接受仍在排队的 Windows Job，并验证节点在线及 Windows 能力；Android Job 不允许用该接口绕过设备所有权。

## 5. 产物保留

Artifact API 只返回逻辑 `artifact_id`、内容 SHA-256/ETag 和授权后的下载地址，不再返回服务器盘符或共享盘绝对路径。`ArtifactStorage` 已拆成门面与后端协议，当前默认实现仍是共享文件系统；接 S3/OSS 时应实现该协议，并把各执行器的落盘步骤改为上传提交，业务 API 不应重新依赖物理路径。生产模式下“打开产物”和“打开 Unreal Insights”只返回下载/预览动作，绝不会在控制面调用 `os.startfile` 或启动 `UnrealInsights.exe`；桌面拉起仅保留给 demo 模式。

先预览，再执行：

```json
POST /api/artifacts/retention/cleanup
{
  "older_than_days": 30,
  "namespaces": ["runs", "recordings", "replay_runs", "failure_evidence", "chaos_runs", "performance_fault_runs", "load_runs"],
  "dry_run": true
}
```

核对候选后才将 `dry_run` 改为 `false`。清理只处理允许命名空间下的一级运行目录，并在删除前再次检查最新文件时间。需要长期保留的运行目录放置 `.retain` 文件即可跳过清理。数据库、审计日志和命名空间外文件不会被该接口删除。

## 6. MySQL 运维门禁

- Schema 中 TEXT/LONGTEXT 默认值统一使用 MySQL 表达式默认值语法；所有 `utf8mb4` 索引按 InnoDB 3072 字节上限做静态回归检查。视觉基线使用固定 64 字节组合身份哈希保证版本唯一，避免长业务字段组成超限索引。
- `start_backend.ps1` 启动前检查核心 Python 模块；虚拟环境缺少已声明依赖时自动按 `backend/requirements.txt` 同步，安装失败会在数据库启动前明确终止。
- 启动时，进程使用数据库级 advisory lock 串行执行版本迁移与 `create_all`；120 秒内拿不到锁会直接退出，避免带着半迁移结构提供服务。
- 首次从历史 SQLite 导入 MySQL 的 `migrate_sqlite_to_mysql.py` 仍应作为单独发布 Job 运行；advisory lock 保护的是应用版本迁移，不替代一次性数据导入的变更窗口。
- 初始化遇到连接中断或 MySQL 主库切换时会指数退避重试，默认 6 次、初始间隔 1 秒、单次最大 10 秒；语法错误、约束冲突等确定性迁移失败不会被吞掉或反复重试。
- 单个 `Database` 实例只初始化一次，避免同一 API/Worker 内各服务构造时重复扫描表结构。普通业务写事务不做透明重试，防止“已提交但响应丢失”导致重复写入。
- 本地 SQLite 默认启用外键、WAL、`synchronous=FULL` 和 30 秒 busy timeout，提升开发/单机运行的完整性；生产预检仍强制使用 MySQL。
- 开启自动备份和 binlog 时间点恢复；至少每季度实际演练一次恢复，而不只是确认“备份任务成功”。
- 迁移前创建备份并先在预发布库执行；应用节点滚动升级期间保留向后兼容的加法迁移。
- 监控连接数、连接等待、慢查询、行锁等待、磁盘和复制延迟。
- MySQL 故障转移后检查 `/api/ready`，再确认过期租约被恢复、没有重复执行和 fencing token 拒绝旧 Worker 提交。

## 7. 发布验收清单

1. 生产预检通过，`/api/ready` 返回 200。
2. Prometheus 成功抓取且告警规则已加载。
3. 两个不同节点能并发执行同角色 Windows 任务，同一设备任务保持互斥。
4. 人工断开一个 Worker，租约过期后任务按最大尝试次数恢复或明确失败。
5. 将节点置为 draining，确认不再领取新任务；恢复 ready 后重新接单。
6. 隔离一台 Android 设备，确认自动选择器不再返回它。
7. 下载一份产物并核对 SHA-256；执行一次保留期 dry-run。
8. 验证 MySQL 备份可恢复到隔离环境。

没有真实设备、生产 MySQL 和共享存储时，只能验证软件门禁，不能宣称完成了机房级容量或灾备验收。
