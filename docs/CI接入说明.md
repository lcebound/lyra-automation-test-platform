# CI 接入说明

当前版本提供一个不影响原页面和原执行接口的 CI/CD 后端 MVP。它可以接收构建信息、校验本地构建产物、将指定 APK 部署到 Android 设备、调用已有测试用例、持久化流水线状态并输出 JUnit XML。

Web 控制台侧栏的“持续集成”页面可以查看流水线、阶段时间线、部署状态、质量门禁、设备租约和测试计划。

## 安全默认值

- `execute` 默认为 `false`，请求只进行校验和记录，不会操作真机。
- 相同 `provider + external_id` 的重复请求返回原流水线，不会重复执行。
- 同一设备上的 CI 流水线和其中的测试用例采用串行执行；不同设备可以并发，避免争用的同时保留设备池吞吐量。
- 后端重启时，未完成的 CI 流水线会被标记为失败，不会显示为永久运行中。
- APK 部署必须显式设置 `deploy_artifact=true`，不会改变手动执行和现有页面的安装行为。
- CI 执行期间会创建持久化设备租约；从用例页面启动同一设备的任务会收到明确的占用提示。
- 运行中的流水线可以请求取消；当前正在执行的用例完成后，不再启动后续用例。

## 创建预演流水线

```powershell
$body = @{
  provider = "jenkins"
  external_id = "lyra-main-1024"
  repository = "LyraStarterGame"
  branch = "main"
  commit_sha = "a13f8c2"
  author = "tester"
  test_plan = "android-smoke"
  case_ids = @("lyra.cqtest.fire_weapon", "lyra.cqtest.autorun")
  device_id = "demo-device-001"
  execute = $false
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:18080/api/ci/pipelines" `
  -ContentType "application/json" `
  -Body $body
```

将 `case_ids` 替换为平台中真实存在且状态为 `ready` 的用例 ID。预演确认后，用新的 `external_id` 创建请求并将 `execute` 改为 `true`；重复使用同一个外部编号只会返回原记录，这是为了防止 CI 重试导致真机测试被执行两次。

## 携带 APK 元数据

```json
{
  "provider": "jenkins",
  "external_id": "lyra-main-1025",
  "artifact": {
    "path": "E:\\builds\\LyraClient-arm64.apk",
    "version": "1.4.0",
    "build_number": "1025",
    "sha256": "APK 文件的 SHA-256"
  },
  "test_plan": "android-smoke",
  "device_id": "your-adb-device-id",
  "performance_tool": "csv_profiler",
  "install_policy": "replace",
  "deploy_artifact": true,
  "execute": true
}
```

如果填写了 `artifact.path`，该路径必须能被后端进程访问；填写 `sha256` 后平台还会校验文件完整性。

部署阶段仅支持 Android APK，并要求：

- `deploy_artifact` 为 `true`；
- `execute` 为 `true`；
- `install_policy` 为 `replace` 或 `if_missing`；
- `artifact.path` 指向存在的 `.apk` 文件。

`replace` 会通过 `adb install -r -g` 覆盖安装；`if_missing` 会在目标包已经存在时跳过安装。安装结束后平台会再次确认目标包名存在。对于 Gauntlet/CQTest，用例执行命令也会使用本次 CI 的 APK 路径，避免测试时被项目原来的 staged build 替换。

流水线详情中的部署字段：

```json
{
  "deploy_requested": true,
  "deployment_status": "passed",
  "deployment_summary": "APK replaced successfully",
  "deployed_at": "2026-06-23T10:00:00+00:00"
}
```

## 阶段时间线与质量门禁

每条真实执行的流水线包含：请求校验、分配设备、部署 APK、执行测试、质量门禁、发布结果六个阶段。阶段拥有独立状态、摘要和开始/结束时间。

请求可以直接定义门禁：

```json
{
  "quality_gate": {
    "max_failed_cases": 0,
    "max_skipped_cases": 0,
    "minimum_pass_rate": 100,
    "require_tests": true,
    "minimum_average_fps": 55,
    "maximum_p95_frame_time_ms": 25,
    "maximum_memory_mb": 3500,
    "require_performance_samples": false
  }
}
```

门禁结果会保存失败原因和通过率，并决定流水线最终为 `passed` 还是 `failed`。

## 可复用测试计划

平台启动时会根据现有 Android 冒烟用例创建默认 `android-smoke` 计划。也可以通过接口新增或更新：

```http
PUT /api/ci/test-plans/android-smoke
```

```json
{
  "id": "android-smoke",
  "name": "Android 冒烟测试",
  "description": "每次构建后的快速门禁",
  "case_ids": ["lyra.cqtest.fire_weapon", "lyra.cqtest.autorun"],
  "quality_gate": {
    "max_failed_cases": 0,
    "max_skipped_cases": 0,
    "minimum_pass_rate": 100,
    "require_tests": true
  }
}
```

创建流水线时设置 `test_plan=android-smoke` 且不传 `case_ids`，平台会自动展开计划中的用例和门禁。

## 安全 Webhook

当前面试演示环境固定使用：

```powershell
$env:CI_WEBHOOK_SECRET="12345678"
```

CI 系统对原始 JSON 请求体计算 HMAC-SHA256，并通过以下请求头发送：

```text
X-CI-Signature: sha256=<hex digest>
```

安全入口为 `POST /api/ci/webhook`。签名错误时返回 `401`。`POST /api/ci/pipelines` 保留给本机控制台和开发调试使用，对外部署时应在反向代理层限制其访问来源。

## 查询与报告接口

```http
POST /api/ci/pipelines
GET  /api/ci/pipelines
GET  /api/ci/summary
GET  /api/ci/pipelines/{pipeline_id}
GET  /api/ci/pipelines/{pipeline_id}/junit.xml
POST /api/ci/pipelines/{pipeline_id}/cancel
POST /api/ci/pipelines/{pipeline_id}/retry
GET  /api/ci/test-plans
PUT  /api/ci/test-plans/{plan_id}
DELETE /api/ci/test-plans/{plan_id}
GET  /api/ci/device-leases
```

Jenkins 等待流水线进入 `passed` 或 `failed` 后，可以下载 JUnit XML。`failed` 时让 Jenkins 脚本返回非零退出码，即可使 CI Job 变红。

仓库的 [examples/ci](../examples/ci) 提供通用 PowerShell 调用器、Jenkins、GitLab CI 和 GitHub Actions 示例。通用脚本会计算 APK SHA-256、签名请求、等待流水线结束、下载 JUnit，并根据门禁结果返回进程退出码。

## 当前边界

当前完成的是面向测试环境的 CD：部署 APK 到指定 Android 真机，不涉及应用商店或生产发布。设备锁目前覆盖 CI 流水线之间的串行执行；从页面手动启动的任务仍由原逻辑管理。后续可以将设备租约提升为平台级能力，让手动任务和 CI 任务共享同一套设备调度。
