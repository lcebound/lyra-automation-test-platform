# 混沌测试：执行与判定契约

模块支持确定性用例编译、Windows/Android 客户端与专服拓扑、持久化队列、录制回放锚点、网络及 UE 内部故障和运行证据。

## 故障能力

`GET /api/chaos/fault-catalog` 返回参数范围、支持角色与证据要求。

- 延迟、抖动、丢包、断连：UE NetDriver。
- 带宽限制：每条链路的 UDP Fault Gateway，包含实际流量凭据。
- UE 内部故障：CPU/GPU、内存、磁盘 I/O、同步资源加载、GC、Game Thread 卡顿和世界时间缩放等，以运行时能力查询为准。
- 同一 provider lane 不允许冲突的重叠配置；不同 provider 可以组合。
- 断连模拟是数据通道丢包，控制通道保留，不等同于操作系统网络切换。

生成器提供五种业务断言模板：基础可用性、移动连续性、战斗连续性、断连恢复和资源扰动。模板会把 `ready/alive` 与 `possessed`、`weapon_equipped` 或关键日志指标组合，并要求恢复结果连续稳定一段时间。高级 JSON 仍可添加任意 ReplayBridge 状态字段断言。

## 执行流程

1. 一次性获取拓扑资源租约，准备环境并等待 warmup。
2. 执行初始稳态断言。缺少稳态检查或检查失败时，以 `precondition_failed` 结束，不执行实验动作或故障。
3. 按计划执行动作、注入与恢复。网络故障和 UE 内部故障的故障期间及恢复断言都运行在独立观察线程池中，不阻塞后续故障事件。
4. 故障期间每轮约 250ms 采样（实际频率受查询耗时影响），任一观察值违反预期则该窗口失败。恢复后的状态不作为故障中样本。缺失有效证据不能通过。
5. 恢复断言以停止故障回执后的单调时钟为共同起点，同阶段断言不逐条追加超时预算。
6. 所有路径都尝试网络恢复、UE 故障恢复及拓扑停止。单步清理失败不跳过后续步骤，清理后才写终态。

运行中的取消请求依次呈现 `canceling`（取消中）、`recovering`（恢复环境中）和 `canceled`（已取消）；最终状态只会在清理尝试结束后写入。

动作中的专用位移检查和权威状态检查仍沿用原执行器；异步观察针对 `ChaosAssertion`，未将所有动作改为非阻塞任务。超过线程池容量不会延长原始截止时间，迟到或缺失证据不视为通过。

权威位置比较使用“客户端前样本—服务端样本—客户端后样本”的夹逼采样，并将客户端位置插值到服务端采样时刻。默认最大采样跨度为 100ms，最多尝试三次；仍无法满足时间跨度时，恢复位置证据标记为不完整，不允许偶然位置接近被判为通过。

## 三维结果

- `experiment_validity`：`valid` / `inconclusive`。
- `business_outcome`：`passed` / `failed` / `inconclusive`。
- `cleanup_status`：`completed` / `failed` / `unconfirmed` / `manually_confirmed`。

清理 `completed` 表示清理操作成功返回，不表示真实网络、帧率或业务状态均已独立校验恢复。业务恢复由断言判断。

| 终态 | 含义 |
| --- | --- |
| passed | 必要断言和采样齐全、全部通过且清理完成 |
| assertions_failed | 有效观察表明业务断言不满足 |
| precondition_failed | 初始稳态不满足，未进入实验 |
| inconclusive | 缺少必要断言或有效观察 |
| failed | 拓扑、协议、执行等设施错误 |
| canceled | 取消已处理并完成清理尝试 |
| cleanup_failed | 清理失败，保留业务结论并隔离资源 |
| interrupted | Worker 租约过期，环境待核实、资源隔离 |
| cleanup_acknowledged | 人工确认恢复并解除隔离，不修改业务结果为通过 |
| topology_validated / faults_executed | 降级执行范围，不声称完整通过 |

恢复断言支持连续稳定窗口，默认 `0` 保持首次满足即通过的行为：

```json
{
  "assertion_id": "player_recovers",
  "phase": "recovery",
  "observer_role_id": "windows_client",
  "metric": "player.ready",
  "operator": "equals",
  "expected": true,
  "within_seconds": 10,
  "stable_for_seconds": 2
}
```

要求在恢复起点后 10 秒内完成连续 2 秒稳定观察；失败重置稳定计时。每次采样保留期望、实际值、错误和时间；最终阶段判定另存，不将采样数当作断言数。

## 失联与资源隔离

队列检测到 Chaos Worker 租约过期时，不自动重试实验，更新 Run 为 `interrupted`。`interrupted` 和 `cleanup_failed` 关联资源阻止后续使用相同资源的任务领取，包括其他任务类型。其他类型的原有重试规则不变。

当前提供保守隔离和人工恢复确认，不提供宿主机重启后的自动杀进程或远程修复。操作者须确认失联 Worker 已停止、游戏进程已关闭、故障已撤销，填写核实记录，再解除隔离。多个异常运行关联同一资源时须分别解决。

每条运行另有恢复台账，记录资源、当前活动故障以及 `reserved / active / recovering / recovered / failed / unconfirmed / manually_confirmed` 状态。服务启动时会对账未完成台账；无法证明恢复的资源保持隔离，不会乐观标记为成功。

## 回归、基线与版本准入

回归批次接受一组明确的 Case 变体和重复次数，可为每个变体自动生成相同拓扑、录制和稳态断言的无故障基线。每条运行冻结计划摘要、seed、构建/设备引用及运行时组件标识。批次报告区分有效样本、业务失败和设施失败，并汇总恢复耗时；设施失败不计作业务通过。单次运行可导出 JUnit XML，证据缺失写为 error，业务断言失败写为 failure。

## API 与报告

混沌用例可以保存为实验资产。每次修改通过“新版本”追加不可变快照，保留负责人、标签、完整 Case JSON 和计划摘要；复制会建立新的实验标识。由实验库发起的运行记录保存具体 revision，并在报告中展示实验名称和版本。

```text
GET  /api/chaos/fault-catalog
GET  /api/chaos/assertion-templates
POST /api/chaos/preflight
POST /api/chaos/cases/generate
POST /api/chaos/plans/preview
POST /api/chaos/experiments
GET  /api/chaos/experiments?query=&tag=&owner=
GET  /api/chaos/experiments/{experiment_id}?version=
GET  /api/chaos/experiments/{experiment_id}/versions
POST /api/chaos/experiments/{experiment_id}/versions
POST /api/chaos/experiments/{experiment_id}/copy
POST /api/chaos/experiments/{experiment_id}/runs
POST /api/chaos/runs
GET  /api/chaos/runs
GET  /api/chaos/runs?status=&experiment_id=&campaign_id=&variant_name=
POST /api/chaos/runs/compare
GET  /api/chaos/runs/{run_id}
GET  /api/chaos/runs/{run_id}/junit
POST /api/chaos/campaigns
GET  /api/chaos/campaigns/{campaign_id}
GET  /api/chaos/recovery-records?state=
POST /api/chaos/runs/{run_id}/cancel
GET  /api/chaos/runs/{run_id}/observations?offset=0&limit=100
POST /api/chaos/runs/{run_id}/acknowledge-cleanup
```

`POST /preflight` 只读检查构建路径、Android 设备及包安装状态、录制兼容性和当前资源租约。`runnable=false` 表示环境条件不满足；`runnable=true, ready_now=false` 表示配置可以执行，但资源繁忙或部分检查不可用，任务仍可进入队列等待。

实验详情默认返回最新版本，也可以查询或执行指定历史版本。执行时使用保存的 Case 快照重新编译并校验，不读取编辑器当前内容。

采样接口返回 `items` 和 `next_offset`，每页最多 500 条，不接受文件路径。人工确认请求：

```json
{"environment_verified": true, "note": "已停止失联 Worker，核实客户端与专服退出并恢复设备设置"}
```

只有隔离中的运行且队列任务已结束才能确认。前端提供三维结果、失败原因、采样与恢复统计、原始采样分页、清理问题和恢复确认记录。

## 产物

`data/chaos_runs/<run-id>/`：

- `plan.json`：编译计划与摘要。
- `topology_runtime.json`：启动中更新的角色、进程 ID、Bridge ID、设备和端口。
- `network_fault_timeline.jsonl`：网络注入、恢复及清理回执。
- `action_timeline.jsonl`：动作与 UE 故障执行证据。
- `assertion_timeline.jsonl`：每次观察及时间。
- `unified_timeline.json`：按实际纳秒时间合并动作、网络故障和断言采样；页面最多展示最近 500 条，文件保留完整记录。
- `assertion_results.jsonl`：通用观察器的最终阶段结论。
- `cleanup.json`：服务清理操作结果。
- `result.json`：结束时报告快照；后续人工确认与失联对账以数据库/API 为准。
- `runtime-<role-id>.log`：独立进程日志。

## 验证边界

回归覆盖稳态门禁、持续采样、稳定窗口、共同截止时间、迟到响应、异步调度、取消留证、清理失败、租约失联隔离、人工确认、实验版本与采样 API。真实 UE 构建和 Android 设备上的注入精度、业务恢复、强杀 Worker、真机离线仍需端到端验收。
