# 服务器压测模块

## 术语

- **BotClient**：一个虚拟玩家。`unreal_headless` 会启动一个真实 Win64 Client 进程；`simulated` 只验证平台流程。
- **LoadNode**：管理一组 BotClient 的发压节点。首版由平台 Worker 提供本机节点，远程节点协议已经预留。
- **Headless BotClient**：真正通过网络加入房间的玩家客户端，负责移动或脚本化移动/开火。
- **Lyra 原生 AI Bot**：由 Dedicated Server 通过 `?NumBots=N` 创建、运行行为树/EQS 的服务器侧 AI，负责真正的目标选择和自动战斗；它不是一个网络客户端。
- **房间**：一个独立 Dedicated Server 进程和端口。多房间用于绕开单局人数上限，不会改变单房间规则。
- **压测协调器**：现有持久化执行队列中的 `load_test_run` 处理器，负责阶段、取消、指标和报告。

模拟结果的 `execution_source` 为 `simulated`，报告 `official=false`，不会产生正式安全容量。只有真实 Headless Bot 执行且收到 ReplayBridge 行为步骤证据，才会给出正式容量数字。

## 使用方式

启动平台后打开“服务器压测”，选择行为模式、房间拓扑并填写压力阶段。阶段中的人数始终表示 Headless BotClient 数，不包含 Lyra 原生 AI。阶段格式为：

```text
warmup,4,30
load_8,8,60
load_16,16,60
cooldown,0,15
```

建议先使用模拟模式验证场景、队列、取消、指标和报告，再切换到 Win64 Headless Bot。真实模式默认使用平台配置中的 `WindowsClient/LyraClient.exe`，也可以在 API 场景的 `runtime.executable` 中覆盖。

行为模式分为：

- `movement`：联网后按固定种子生成不同方向和时长的循环移动，用于连接、同步和位置复制压力；
- `scripted_combat`：在移动基础上加入可复现的小幅视角扰动和分段开火，用于产生战斗相关网络行为，但不会做视觉识别或自主选敌；
- `autonomous_combat`：在真实联网客户端内运行轻量状态机，读取客户端已复制的 Pawn 与队伍信息，选择最近的可见敌人，追击或侧移、平滑瞄准并通过 Enhanced Input 开火，弹匣为空时自动换弹；死亡或 Pawn 尚未生成时等待真正的可战斗 Pawn 和武器就绪；
- `mixed`：按配置权重同时生成联网移动玩家和联网自主战斗玩家；权重采用确定性的平滑分配，小规模人数也不会集中落在同一种行为上；
- Lyra 原生 AI 由每房间 AI 数单独开启，其行为来自 Lyra 的 AI Controller、Behavior Tree 和 EQS，承担自主搜敌/攻击。

不勾选“由平台启动本机 Dedicated Server 房间”时，平台连接已有的单个服务器地址。勾选后，平台从起始端口连续启动 `room_count` 个本机服务器，并为每个服务器传入：

```text
<map>?NumBots=<native-bots>?MaxPlayers=<room-limit> -port=<unique-port>
```

有效 Headless 名额为 `房间数 × 每房间 Headless 联网玩家上限`。Unreal 的 `AGameSession::AtCapacity` 使用 `GetNumPlayers()`，Lyra 原生 AI 由 `AIController` 创建，因此不占 `MaxPlayers` 的联网玩家名额；它们会额外增加服务端战斗 Actor 和计算负载。每房间最大测试 Actor 数按 `Headless 上限 + 原生 AI 数` 展示。场景峰值超过 Headless 名额会在保存前被拒绝。多房间采用均匀分流，例如 10 个 Headless Bot、3 个房间会分为 4/3/3；测试结束、取消或失败都会回收所有客户端和服务器进程。

平台为每个受管服务器分配独立 ReplayBridge ID，并通过 `-FixedSeed` 使用可配置随机种子（后续房间依次加一），便于复现实验。桥接可用时，服务器连接后还要通过 `prepare_test` 返回实际 `bot_count`，只有它与配置的原生 AI 数一致才算真正就绪；这可以发现地图未挂载 BotCreationComponent、构建版本不匹配等问题。等待期间支持任务取消。桥接未配置时降级为启动宽限期后检查进程存活，报告会明确标记此时未验证实际 AI 数。

真实客户端启动参数包括：

```text
<server-address> -nullrhi -nosound -unattended -NoSplash -LoadBotMode=true -LoadBotId=<id>
```

Headless Bot 会连接现有 ReplayBridge。移动和固定脚本战斗会把场景动作编译成客户端本地循环回放序列；自主战斗则发送 `start_load_bot`，由客户端状态机持续执行。固定序列收到 `replay_started`、自主战斗收到 `load_bot_started` 后才计入实际玩家数。自主战斗还会回传移动、Enhanced Input 已接受开火、弹匣减少确认开火以及复活完成等语义事件。客户端还会在射击后的短时间窗内观察当前目标的复制血量与死亡状态，分别形成 `load_bot_target_damage_observed` 和 `load_bot_target_elimination_observed`；由于多人可能同时攻击同一目标，这两个指标只表示时序相关性，不作为“本 Bot 命中/击杀”的服务端权威归因。仅有进程存活或网络连接不会形成正式容量结论。

行为吞吐量只统计实际发出的移动、开火、换弹或固定回放步骤。弹药减少、目标掉血、目标死亡和复活属于验证证据，单独累计但不会再次计入动作吞吐量，避免一次开火被重复计算。

## 数据与产物

- MySQL：场景版本、运行、阶段、LoadNode、分片和聚合指标窗口。
- `data/load_runs/<run_id>/scenario.snapshot.json`：不可变场景快照。
- `data/load_runs/<run_id>/capacity-report.json`：容量点、推荐容量和瓶颈证据。
- `data/load_runs/<run_id>/bots/*.log`：外部单房间模式的 Headless Bot 日志。
- `data/load_runs/<run_id>/rooms/room-XXX/server.log`：平台管理房间的 Dedicated Server 日志。
- `data/load_runs/<run_id>/rooms/room-XXX/clients/bots/*.log`：对应房间的 Headless Bot 日志。

每个指标窗口保存合并后的 Bot 就绪延迟桶，不为每个行为步骤创建数据库记录。报告中的 `p95_startup_latency_ms` 是 Bot 从启动到行为就绪的 P95，不是业务 RPC 延迟；`observed_action_rate_per_second` 是 ReplayBridge 已确认行为步骤速率，也不等同于服务端 TPS。

行为证据不仅要求阶段内出现过 `replay_step`，还要求 `action_rate_per_active_user_second` 达到 SLO（默认 `0.05`，即平均每个活跃玩家约 20 秒至少一个确认步骤）。这样进程和连接仍存活、但动作回放已经停止的 Bot 不会被当成有效容量。

平台仍可采集本机运行观测用于排障，但本项目不量化客户端性能消耗，也不会把 LoadNode CPU/内存作为容量瓶颈结论。玩家数未达到目标时只报告投递不足；瓶颈归因依赖服务端指标证据。

运行状态 `completed` 只表示实验流程正常结束；是否满足容量 SLO 由报告的 `passed`、各阶段 `evaluation` 和容量点共同判断。达到瓶颈或发现容量上限属于有效实验结果，不会被误标为平台执行故障。

报告把结论拆成安全容量证据和极限点证据。只要至少一个真实阶段满足 SLO 且存在 ReplayBridge 行为证据，安全容量仍可成为正式结果；后续极限阶段失败不会把前面的安全容量整体降级。报告同时输出 `confidence=high|medium|none` 和 `evidence_gaps`：具备服务端资源指标且极限点证据完整时为高可信，缺少服务端资源指标时通常为中等可信。报告的 `topology` 还会给出总 Headless 名额、原生 AI 总数和折算后的单房间安全容量。

服务端指标采集器可按窗口补充 `cpu_percent`、`game_thread_ms`、`tick_ms`、`db_pool_utilization_percent` 和 `packet_loss_percent`。缺少这些证据时，报告会明确返回“无法归因”，不会猜测根因。

## LoadNode 认证

远程节点接口位于 `/api/load-nodes`，支持注册、心跳、自动分片、领取分片、严格顺序/幂等指标上报和完成分片。该能力保留作协议验证，当前页面聚焦本机 LoadNode，不继续实现远程真实客户端。生产环境配置独立 Token：

```powershell
$env:LYRA_LOAD_NODE_TOKEN="使用密码管理器生成的随机值"
```

节点通过 `X-Lyra-Token` 或 `Authorization: Bearer` 提交该 Token。该 Token 不具备平台管理员权限。

在另一台机器复制项目并准备后端 Python 虚拟环境后，可启动内置节点客户端：

```powershell
$env:LYRA_LOAD_NODE_TOKEN="与平台相同的随机值"
.\start_load_node.ps1 -PlatformUrl http://平台地址:18080 -NodeId load-node-01 -MaxBots 32
```

内置远程客户端当前只声明 `simulated` 能力，用于验证多节点编排、分片和指标聚合；正式 `unreal_headless` 聚焦平台本机 LoadNode，因为真实 Bot 必须连接节点侧 ReplayBridge 才能形成行为证据。远程正式客户端不属于当前继续完善范围。

## 服务端指标接入

平台可从运维侧固定地址按采样窗口拉取服务端指标：

```powershell
$env:LYRA_LOAD_SERVER_METRICS_URL="http://metrics-adapter.internal/load-snapshot"
$env:LYRA_LOAD_SERVER_METRICS_TOKEN="只读指标 Token"
$env:LYRA_LOAD_SERVER_METRICS_TIMEOUT_SECONDS="2"
```

平台会追加 `run_id` 和 `phase` 查询参数；多房间运行还会逐房间追加 `room_id` 和 `server_address`。接口返回扁平对象或 `{ "metrics": {...} }`，支持字段：`cpu_percent`、`game_thread_ms`、`tick_ms`、`db_pool_utilization_percent`、`packet_loss_percent`、`memory_mb`、`connections`。采集器采用固定运维 URL、字段白名单、短超时和 64 KiB 响应上限；单个房间采集失败会记录为该房间证据缺口，不会中断压测。聚合报告保留逐房间摘要，并在 CPU、Game Thread 或 Tick 瓶颈证据中直接标出最差房间。

## 暂不包含

- 24/72 小时长稳策略；
- 故障注入和混沌实验；
- 自动扩缩容；
- 未配置监控数据时的根因猜测。
