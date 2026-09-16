# 状态驱动回放

录制时间轴继续描述移动、视角和按键的持续时间；`checkpoint` 是插入时间线的状态同步屏障。执行器到达屏障后暂停逻辑时钟，条件满足后再继续，因此设备加载变慢不会导致后续输入瞬间追赶。

内置条件包括平台健康状态、`game_ready`、`unreal_log_contains`，以及通过 Replay Bridge 查询的地图、流送、玩家出生、控制权、存活、武器、Actor、血量、弹药、比赛状态和动作窗口内的严重日志。`map_loaded` 已不再依赖日志文本，而是同时检查当前地图、`HasBegunPlay` 和流送完成状态。

Replay Bridge 当前提供的常用状态如下：

- 玩家：`player.spawned`、`player.possessed`、`player.locally_controlled`、`player.alive`、`player.ready`、`player.position`、`player.health`、`player.max_health`
- 武器：`player.weapon_equipped`、`player.weapon`、`player.weapon_instance_class`、`player.weapon_item_definition`、`player.ammo`、`player.magazine_size`、`player.spare_ammo`
- 世界：`world.map_name`、`world.begun_play`、`world.streaming.complete`、`world.streaming.async_loading`、`world.streaming.pending_levels`、`world.match_state`、`world.match_in_progress`
- Actor：`actors.matched_count`、`actors.matches`
- 诊断：`diagnostics.critical_log_count`、`diagnostics.critical_logs`、`diagnostics.observation_window_active`

其中弹药状态直接读取 ShooterCore 武器物品上的 `Lyra.ShooterGame.Weapon.MagazineAmmo`、`MagazineSize` 和 `SpareAmmo` Gameplay Tag。`player.ammo_available` 用来区分“弹匣确实为 0”和“当前没有武器或无法取得弹药数据”。

Replay Bridge 状态请求：

```json
{"action":"query_state","request_id":"uuid","fields":["player.spawned","player.health"]}
```

游戏端响应：

```json
{"event":"state_snapshot","request_id":"uuid","state":{"player":{"spawned":true,"health":100,"weapon_equipped":true,"ammo":30,"ammo_available":true}}}
```

每个同步点在 `actual_timeline.json` 中记录条件、期望值、最后观察值、轮询次数和实际等待毫秒数。状态超时会进入失败诊断，分类为 `state_timeout`。

## 可直接使用的语义条件

| 条件 | 真实判定依据 |
| --- | --- |
| `wait_until_player_spawned` | Pawn 存在、已被控制、本地可控、未销毁且世界已 BeginPlay |
| `assert_map_loaded` | 地图名归一化后相等，世界已 BeginPlay，流送已完成 |
| `assert_weapon_equipped` | EquipmentManager 中存在 `ULyraRangedWeaponInstance` |
| `wait_until_streaming_complete` | 没有异步加载，需加载/显示的 StreamingLevel 都已就绪，Actor 已初始化 |
| `assert_actor_exists` | 以 `actor_tag`、`class_name`、`name` 中的一项或多项在游戏世界中匹配 Actor |
| `assert_no_fatal_log` | 当前动作观测窗口内的 Fatal、Error、Ensure、Assertion、GPU crash、device lost 和 ANR 记录数为 0 |

Actor 查询例子：

```json
{
  "at_ms": 3500,
  "type": "checkpoint",
  "name": "target_spawned",
  "condition": "assert_actor_exists",
  "selector": {"actor_tag": "Test.Target"},
  "timeout_ms": 10000,
  "poll_interval_ms": 200
}
```

Selector 必须至少给出一个稳定标识，优先使用测试专用 Actor Tag；不建议把 PIE 运行时自动生成的对象名作为长期用例契约。

## 只采集测试动作窗口

Replay Bridge 在第一段真正的输入动作前发送 `begin_observation_window`，最后一段动作和断言结束后发送 `end_observation_window`。位于第一个动作之前的场景就绪 checkpoint 不进入 Trace，避免把冷启动、换图和 Shader 预热噪声混入行为性能窗口。

游戏端在同一个 `.utrace` 中写入：

- `Replay.SceneReady`：记录目标场景和 run id；
- `Replay.ActionWindow.Begin` / `Replay.ActionWindow.End`：标记动作窗口边界；
- `Replay.ActionWindow` Timing Region：便于在 Unreal Insights 中直接定位整段行为。

Windows 端在停止 Trace 后直接复制文件；Android 端从应用外部 Saved 目录使用 ADB pull 取回。两者最终都保存为：

```text
<run_dir>/trace/action_window.utrace
```

`result.json` 的 `artifacts.trace` 指向该文件。Trace 启动、停止、严重日志数和拉取后路径都会写入 `actual_timeline.json`。Android 动态 Trace 不在启动参数中全程开启，而是进入目标场景后再开，与 Windows 共用同一套 Replay Bridge 协议，不使用 Airtest 或坐标脚本兜底。

### 动作窗口内的逐帧性能数据

Trace 窗口和轻量性能采集使用同一个 `run_id`。`begin_observation_window` 会清空旧缓冲并开启采集；`end_observation_window` 先 Flush 最后一批数据，再停止采集。场景加载、玩家出生等待和第一个动作之前的预热数据不会进入该窗口。

LyraTestAgent 每批向 `POST /api/perf/batch` 上报：

- 每帧 FPS、Frame、GameThread、RenderThread、RHIThread、GPU 时间；
- DrawCall 和三角形数；
- 物理/虚拟内存、UObject 数量；
- Ping、双向丢包、包速率和包大小；
- Player、Pawn、Bot Pawn 和 Actor 数量。

后端按 `session_id = run_id` 幂等保存原始批次。最终批次带 `is_final=true`，Worker 在生成报告前最多等待 3 秒接收尾批，避免 Windows 上 Trace 文件复制很快而最后几帧还在 HTTP 队列中。API 开启认证时，插件通过 `PerfApiToken` 发送 `X-Lyra-Token`，不为性能入口绕过平台认证。

报告直接基于逐帧序列计算 P50/P95/P99、最差 1% 帧的 1% Low FPS、内存峰值/增量和 50ms/100ms 卡顿数。CSV Profiler 同样保留每一行，不再把整份 CSV 压缩成一个平均样本。动作窗口 `.utrace` 同时进入统一产物清单；当批量数据不可用时，平台才使用该 Trace 的 Insights 导出结果，不使用 Airtest 兜底。

Android 的 ADB 辅助快照只在目标进程真实存在时生成。温度来自 `thermalservice` 当前 HAL 数据，分别保存 CPU、GPU、电池温度和 Thermal Status；CPU 使用率按在线核心数归一化，并记录机型、系统版本、Build Fingerprint、当前刷新率、电量和充电状态。Windows 进程快照绑定最新启动的具体 PID，避免多客户端时随意取到旧进程。

## 并发查询不串线

每个 `query_state`、`begin_observation_window` 和 `end_observation_window` 都带唯一 `request_id`。后端等待时只取走属于该 `request_id` 的事件，其他请求的响应保留在连接队列中。因此 checkpoint 轮询、Trace 控制和回放进度事件同时到达时，不会被错误的等待者消费。
