# ue4-test-automation 借鉴记录

这个记录来自对 `ue4-test-automation-develop` 的源码阅读。它是 UE4 时代的方案，不能直接搬到当前 UE5/Lyra/Gauntlet 项目里，但有几类设计可以吸收。

## 已落地

### 1. 跳过和前置条件语义

测试用例现在可以保存：

- `skip_reason`：固定跳过原因，例如依赖地图、包体或设备条件暂时不满足。
- `assumptions`：用例执行前应满足的前置条件清单。

执行用例时，如果存在 `skip_reason`，或调用方传入 `assumption_failure_reason`，平台会直接生成 `skipped` 执行记录，不启动 Gauntlet，也不会算成失败。

### 2. JUnit XML 报告

新增接口：

```http
GET /api/test-case-runs/junit.xml
GET /api/test-case-runs/junit.xml?case_id=<case_id>
```

报告包含 `passed`、`failed` 和 `skipped`。失败记录写入 `<failure>`，跳过记录写入 `<skipped>`，便于后续接 CI 或统一测试报告平台。

### 3. 性能预算模型

测试用例增加 `performance_budget` 字段，用于承载预算结构。当前只保留空值，不配置具体阈值：

```json
{
  "target_fps": null,
  "frame_time_statunit_ms": null,
  "game_thread_ms": null,
  "render_thread_ms": null,
  "gpu_ms": null,
  "hitch_threshold_ms": null,
  "max_hitches_per_minute": null
}
```

后续可以把 CSV Profiler 的 `FrameTime_StatUnit`、StatUnit 的 GameThread/RenderThread/GPU、卡顿统计等指标接进预算判定。

## 只记录思路，暂不实现

### Agent 用例建模

ue4-test-automation 的 `Assume -> Arrange -> Act -> Assert` 结构适合借给当前 Agent，但这次不实现，只记录为后续方向。

建议让 Agent 草稿拆成这些字段：

- `assume`：执行前置条件，例如设备、包体、地图、账号状态。
- `arrange`：准备步骤，例如打开地图、生成角色、设置武器或关卡状态。
- `act`：真实操作，例如移动、开火、交互、等待事件。
- `assert`：判定点，例如日志、Automation Test 结果、截图、性能指标。
- `cleanup`：可选的收尾动作，例如恢复设置、关闭进程、清理临时资源。

这样做的好处是 Agent 生成的用例更接近可执行测试，不只是自然语言步骤；同时也方便把 `assume` 映射为现在已经落地的跳过/前置条件语义。

## 暂不吸收

- UE4 旧输入系统：当前项目更适合 UE5/Lyra 的 Enhanced Input 和已有录制回放。
- 整个 Daedalic 插件框架：过重，且 UE4 模块/API 版本差异较大。
- UE4 Gauntlet Controller 细节：当前已经有固定共享 Controller 草稿，继续沿用现有方向即可。
