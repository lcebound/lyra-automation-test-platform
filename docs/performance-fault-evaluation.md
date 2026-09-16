# 性能故障注入与自动诊断评测

这个模块定位为自动化性能“演练场”：在可控条件下制造真实、可恢复的性能问题，验证采集链路、告警规则和诊断结果是否真的有效。它直接复用现有 Worker 队列、Android/Windows 设备租约、Replay Bridge、性能采集与 Artifact，不依赖 Airtest，也不替代日常性能回归。

## 运行架构

```text
Web 页面 / API
  -> performance_fault_run 进入现有 execution_jobs 队列
  -> Worker 租用 Android serial 或 Windows client
  -> 录制场景启动 Windows 专服，等待 Playing 阶段并恢复出生位置、队伍、Bot 数和弹药
  -> Replay Bridge 开启观察窗口
  -> 在线基线稳定门禁 + 环境一致性校验
  -> UE 子系统执行有上限的真实故障
  -> /api/perf/batch 接收帧遥测与资源遥测
  -> 检测器只读遥测，输出异常区间和证据
  -> 独立评测器才读取 Ground Truth，计算检测成绩
```

检测器不会收到故障计划、注入强度、真实起止时间或 Ground Truth 路径。故障真实时间由 Replay Bridge 的开始/停止回执写入 `ground_truth.jsonl`；只有评测阶段会将它与检测结果匹配。因此注入器和检测器虽然在同一项目内，但数据边界是明确的。

## 实验有效性门禁

一次运行不再默认等于一次有效实验。报告中的 `experiment_validity` 有三种状态：

- `valid`：环境、能力、基线和遥测质量均可用于正式统计；
- `inconclusive`：平台不支持该注入或指标不足，结果只能用于排查；
- `invalid_environment`：应用退到后台、遥测存在无法解释的长缺口、稳定基线超时，或 Control 环境不匹配；此时不会执行故障注入。

执行顺序是先等待计划的 warmup，再在最多 `baseline_timeout_seconds` 内在线寻找稳定窗口。Frame Time 变异系数和内存斜率不满足约束时继续等待，超时则终止实验。这个门禁只看已经采集到的遥测，不看后续故障计划。

引用 Control Run 时会核对平台、设备、场景、画质、构建版本、帧预算、地图、游戏阶段、分辨率和 FPS 限制，并在 `report.json` 保存环境清单及 SHA-256 fingerprint，避免把不可比的两次运行硬凑成基准与实验。

录制用例场景在 Windows 和 Android 上都走同一套网络环境：平台启动 Windows Dedicated Server，客户端连接服务端；服务端等待 `ShooterGame.GamePhase.Playing` 后清理默认 Bot，按录制元数据恢复出生坐标、视角和队伍，并补满当前武器弹匣。这样不会在 Warmup → Playing 换 Pawn 后丢失准备状态。Android 不使用 Airtest，也不会退回成本地离线地图。

## 可运行故障与模式

| 类型 | 实际行为 | 支持模式 | 安全上限 |
|---|---|---|---:|
| Game Thread CPU | 游戏线程执行真实计算负载 | sustained / burst / ramp | 20 ms/帧 |
| Render Thread CPU | 渲染线程执行真实计算负载 | sustained / burst / ramp | 10 ms/帧 |
| GPU | 调整 `r.ScreenPercentage` 增加 GPU 工作量 | sustained / ramp | 200% |
| 内存驻留 | 分配并逐页触碰真实内存 | step / growth / ramp / recover / sustained | 128 MB |
| 同步加载 | 同步加载显式且尚未驻留的资产 | sustained | 单次 |
| 内存 churn | 注入器代码保留，但当前跨平台 allocator rate 遥测不足 | sustained / burst | 32 MB |

所有故障都有持续时间、强度上限和 Stop/异常清理恢复逻辑。内存 churn 在 UI 中禁用，运行时能力也会明确返回不可用，不会生成一份看起来成功但实际无法验证的成绩。GPU 效果取决于渲染路径；若移动平台忽略该 CVar，应以能力/实测遥测结果为准。

相同 seed、平台和配置会得到相同的故障顺序、强度默认值、模式和计划时间。`plan.json` 同时保存 canonical 内容和 digest，方便复现。

## 采集与检测

帧通道按帧采集 Frame、Game、Render、RHI 和 GPU 时间。资源通道按批次独立采样进程 PSS/RSS、UE tracked memory、系统内存、allocator rates、温度、电量和前后台状态，不再把同一个低频内存值复制到每一帧后假装成高频数据。

内存取值优先级：

```text
process_pss_mb -> process_rss_mb -> ue_tracked_memory_mb -> physical_used_mb(旧协议)
```

同步加载检测使用跨 Editor 与 Cooked Build 的通用 `FCoreDelegates::OnSyncLoadPackage` 事件计数、Frame/Game Thread hitch、文件 IO 和 UObject 变化作为证据。采集器不再读取故障注入子系统的私有计数，所以普通游戏流程产生的同步包加载也能被同一条规则发现；旧的 `synchronous_load_count` 即使出现也不会直接触发检测。

检测流程分为两步：

1. Median/MAD、绝对变化和相对变化找出帧退化、单点 Hitch、内存趋势和 allocator rate 异常；
2. 根据 Game/Render/RHI/GPU 的有效增量做归因。没有足够证据或多个通道接近时，输出 `unknown_frame_degradation`，不强行猜成某一种线程故障。

当线程或 GPU 指标持续显著退化、但总 Frame Time 被更慢的既有瓶颈遮住时，检测器仍会输出 `component_regression`，并在证据中标记 `frame_impact=false`、严重度为 `regression_only`。它表示组件性能确实变差，但不会虚报成玩家已经看到的额外掉帧。

持续异常按真实时间戳合并，不假设固定 FPS；异常的时间间隔大于配置上限时会断开。结果字段包括：

- `start_ns` / `end_ns`：异常窗口；
- `type` / `category` / `detection_kind`：主类型与形态；
- `severity`：仅回归、帧预算违规、严重 Hitch 或资源增长；
- `score`：规则证据分数，范围 0~1；
- `confidence_calibrated=false`：明确说明该分数尚未做概率校准；
- `secondary_signals` / `evidence`：伴生异常与可复查的阈值、基线和观测值。

`expected_frame_budget_ms` 用于区分“相对基线变差”和“已经违反项目帧预算”，避免低端 Android 与高性能 Windows 共用一个含义模糊的严重度。

对于动态录制用例，检测器用 `replay_started.received_at` 作为动作窗口锚点，把当前运行与 Control Run 的相同动作时刻对齐：帧/线程/GPU 使用邻近时间窗的 Control 分布，资源通道使用当前值与同一动作时刻 Control 值的差分。内存驻留还要求差分增长在运行结束时仍保留，短暂加载峰值不会被当成泄漏。对齐信息写入 `detector_manifest.json.replay_alignment`，检测器仍然看不到 Ground Truth。

## 评测

评测器独立读取 Ground Truth 与检测区间，输出 Precision、Recall、F1、mean IoU、类型准确率、macro F1、起终点误差、覆盖率、逐类 TP/FP/FN/F1，以及 Control Run 的 FP/hour。

- CPU / Render / GPU / 内存：一对一区间匹配，默认 IoU ≥ 0.3；
- 同步加载：点事件匹配，允许检测时刻落在真实事件前后 500 ms；
- 内存驻留：若 Ground Truth 有可观测影响区间，优先按该区间评测。

只有 `valid` 运行的指标适合进入横向报表。无故障运行分两种角色：第一次不引用基准的是 `calibration_control`，用于建立同场景基准；第二次引用第一次的是 `false_positive_validation`，才用于客观统计动态用例误报。故障运行是 `fault_detection_evaluation`。`development / validation / test` 必须按完整 Run 划分，只在 development 调阈值，在 validation 选配置，冻结 `threshold_config_hash` 后再运行 test。这样可以降低“同一批注入数据既调规则又给自己打分”的乐观偏差。

## 页面使用

“性能故障评测”表单可设置 Android/Windows 目标、设备、seed、场景、画质、帧预算、基线超时、数据集、构建提交和可选 Control Run。故障类型变化时，页面只显示该类型支持的 pattern。历史列表会显示实验有效性；只有有效运行展示 Precision/Recall/F1，详情中会列出严重度、规则分数、未校准标志和检测证据。

推荐流程：

1. 选择录制用例，在目标设备上创建一次不绑定基准的 Control，作为校准；
2. 选择该 Control，再创建一次无故障 Control，确认动态回放的误报；
3. 继续引用同一校准 Control，创建 Fault Run；
4. 等待环境校验、注入、恢复和检测，先看有效性和回放状态，再看异常区间与评测分数。

## API 配置示例

```json
{
  "target_platform": "windows_client",
  "device_id": "local-windows-client",
  "priority": 50,
  "plan": {
    "seed": 42,
    "control": false,
    "warmup_seconds": 8,
    "cooldown_seconds": 5,
    "gap_seconds": 2,
    "scenario_id": "recorded-latest",
    "recording_id": "<recording-id>",
    "quality_profile": "high",
    "expected_frame_budget_ms": 16.667,
    "baseline_timeout_seconds": 25,
    "dataset_split": "development",
    "build_commit": "abc123",
    "reference_control_run_id": null,
    "faults": [
      {
        "type": "game_thread_cpu",
        "duration_seconds": 5,
        "intensity": 8,
        "pattern": "ramp"
      }
    ]
  }
}
```

Android 使用同一协议，只需将平台设为 `android`，设备设为 ADB serial。运行命令：

```powershell
$body = Get-Content .\examples\performance_fault_run.json -Raw
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:18080/api/performance-faults/runs -ContentType application/json -Body $body
Invoke-RestMethod http://127.0.0.1:18080/api/performance-faults/runs
```

## Artifact

`data/performance_fault_runs/<run-id>/` 包含：

- `plan.json`：确定性计划、模式与 digest；
- `ground_truth.jsonl`：评测器私有的真实开始/结束事件；
- `telemetry.jsonl`：帧通道检测输入；
- `resource_telemetry.jsonl`：独立资源通道输入；
- `detector_manifest.json`：检测器版本、冻结配置、环境有效性和基线证据；
- `detections.json`：异常区间、类型、严重度、分数和证据；
- `evaluation.json`：匹配明细、指标和有效性；
- `report.json`：页面展示汇总、环境 fingerprint 和限制原因。

结果示意：

```json
{
  "experiment_validity": "valid",
  "detections": [{
    "type": "game_thread_cpu",
    "severity": "budget_violation",
    "score": 0.91,
    "confidence_calibrated": false,
    "secondary_signals": ["frame_time_ms"]
  }],
  "evaluation": {"precision": 1.0, "recall": 1.0, "f1": 1.0, "mean_iou": 0.82}
}
```

## 已知限制

- UE 当前在 Windows/Android 提供 RSS 近似值；低开销的 Android 进程内 PSS 仍为空值，不会伪造为 0；
- allocator allocation/free rate 未跨平台接入，因此 churn 不进入正式验收能力；
- GPU 注入在部分移动渲染路径上可能不生效，需要以实际 GPU telemetry 验证；
- score 是可排序的规则证据分，不是“91% 概率”；要变成概率置信度，需要积累冻结测试集后做校准；
- 当前归因粒度是 Game/Render/RHI/GPU/加载/内存，精确函数或资产根因仍应跳转 Unreal Insights Trace 分析。

## 测试与构建

```powershell
Set-Location .\backend
.\.venv\Scripts\python.exe -m pytest tests\test_performance_faults.py -q
.\.venv\Scripts\python.exe -m pytest -q
```

```powershell
# Windows
E:\unreal\UnrealEngine-release\Engine\Build\BatchFiles\Build.bat LyraEditor Win64 Development E:\unreal\Project\LyraStarterGame\LyraStarterGame.uproject -WaitMutex -NoHotReload
# Android
E:\unreal\UnrealEngine-release\Engine\Build\BatchFiles\Build.bat LyraClient Android Development E:\unreal\Project\LyraStarterGame\LyraStarterGame.uproject -WaitMutex
```
