# 截图视觉检测首版操作说明

本实现对应《截图智能检测与测试流程专业化方案》的首版闭环：输入校验、场景限定黑屏规则、ROI 基线对比、持久化分析队列、版本化报告、人工复核、基线审批及可选 CI 门禁。PatchCore、OCR 和自由战斗全屏检测仍保持未启用，需先完成独立数据实验。

## 产物与状态

每个运行尝试生成：

- `visual_runs/<run_id>/<attempt_id>/visual/manifest.json`
- `visual_runs/<run_id>/<attempt_id>/visual/report.json`
- `<checkpoint_id>/source.png`、可选 `baseline.png`、`difference.png` 和 `checkpoint-report.json`

视觉结论为 `pass`、`fail`、`review`、`unavailable` 或 `not_applicable`。`score` 是检测器归一化异常分数，不是缺陷概率。模拟执行会保留在报告中，但调用方不应将其计入正式质量指标。

## 使用流程

1. 将完成写入的截图放入 `LYRA_ARTIFACT_ROOT`，使用其相对 artifact ID 调用 `POST /api/visual/inspections`。元数据至少要声明平台；正式截图还应填写地图、镜头、画质、RHI、分辨率、语言、UI 缩放、场景版本，并令 `capture_source=game`、`foreground_verified=true`、`scene_ready_verified=true`、`stability_verified=true`。这些信号应来自 ReplayBridge/测试接口和有限超时的稳定性检查，不能由固定 sleep 推断。
2. 固定场景需要先调用 `POST /api/visual/baselines` 创建候选基线，或从已确认的检测原图调用 `POST /api/visual/inspections/{id}/baseline-candidates` 创建，再调用 `POST /api/visual/baselines/{id}/approve` 审批。候选基线绝不会自动参与匹配，同一条件组的新基线获批后旧版本自动退役；可通过列表接口查询并显式退役。
3. 通过 `GET /api/visual/inspections?run_id=...` 或 `GET /api/visual/runs/{run_id}/summary` 查询结果；可疑结果通过 `POST /api/visual/inspections/{id}/review` 复核，原结论保留在复核记录中。
4. CI 质量策略设置 `require_visual_analysis=true` 后，会等待该流水线运行的视觉任务进入终态。缺少视觉证据、必需检查点不可用、分析超时或超过 `max_visual_failures` 都不会被当作通过；`block_on_visual_review=true` 可要求复核闭环。

Replay 时间线的状态 checkpoint 默认在状态判定后保存 `replay_runs/<run_id>/checkpoints/*.png`，也可对个别 checkpoint 设置 `capture_screenshot=false`。截图失败会在实际时间线记录 `screenshot_status=unavailable` 和原因，不改变该状态 checkpoint 本身的通过/失败结论。

时间线编辑器可在 checkpoint 参数中声明自动分析，例如：

```json
{
  "name": "hud_ready",
  "condition": "scene_ready",
  "capture_screenshot": true,
  "visual_inspection": {
    "enabled": true,
    "required": true,
    "detector": "rules_and_baseline",
    "camera": "hud-fixed",
    "quality": "high",
    "rhi": "vulkan",
    "language": "zh-CN",
    "scene_version": "hud-v1",
    "stability_mode": "roi",
    "roi": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 0.25},
    "stability_timeout_ms": 3000,
    "stable_pairs_required": 2
  }
}
```

启用后，Catalog 在回放证据落盘后自动提交独立视觉任务，并在完整用例报告的“视觉质量”区域展示各状态、分数、原因和产物。`full_frame` 和 `roi` 模式会在超时内连续采样，达到要求的连续稳定帧后才提交；采样序列会一并保留。动态战斗场景可使用稳定 HUD ROI，或明确选择 `semantic` 模式并依赖已经通过的状态 checkpoint。旧数据里的 `stability_verified` 字段只为兼容保留，新分析不再信任人工填写的该字段。

分析任务类型为 `visual_inspection`，逻辑资源为 `analysis:cpu`，不会申请 Android 或 Windows 设备租约。当前规则/基线实现依赖 Pillow；GPU 模型应部署为独立分析能力后再增加 `analysis:gpu` 路由。

## 当前检测规则

- 黑屏：在场景就绪后提交截图，可限定 ROI；默认要求极暗像素占比达到 98.5%。调用方必须排除加载、淡入淡出等状态。
- 基线：按用例、检查点、平台、地图、镜头、画质、RHI、分辨率、方向、语言、UI 缩放和场景版本匹配。构建哈希和驱动只用于溯源，不阻止跨构建回归比较。
- 动态遮罩：创建基线时保存归一化矩形；差异区域最终映射回原图归一化坐标。

阈值是版本化请求参数，默认值仅用于首版链路验证。投入门禁前应使用项目验证集按场景与设备域校准。

## 模型实验样本准备

历史 Replay 截图可以先整理为小批量标注集：

```powershell
py scripts/curate_visual_dataset.py `
  --workspace . `
  --output data/visual_dataset/labeling_batch `
  --max-per-case 5
```

脚本只复制 `final.png` 和 checkpoint 截图，不收集连续稳定性采样帧；同时做精确去重和感知差异抽样。每个录制用例默认最多保留 5 张，避免相邻画面过多。人工标注时先填写 `capture_validity`，桌面、其他应用和加载过渡画面不能进入 PatchCore 正常训练集。

完成 `labels.csv` 后生成训练实验清单：

```powershell
py scripts/prepare_visual_training_dataset.py `
  --dataset data/visual_dataset/labeling_batch `
  --require-complete
```

生成器按构建、设备和运行批次整体分组，同一运行不会跨训练、验证、测试集。包含异常图的整组不会进入训练，PatchCore 训练部分只允许使用 `normal`。标注未完成、字段非法或图片缺失时，`training_manifest.json` 会列出问题并阻止物化训练目录。使用 Excel 标注表时，完成后需将“标注表”工作表导出为 UTF-8 CSV，并覆盖批次中的 `labels.csv`。

## PatchCore、OCR 与门禁验收实验

视觉模型环境全部保存在项目的 `tools/visual_ml` 下：

- `.venv`：Anomalib 2.6 与 CUDA 13.0 PyTorch；
- `.venv_ocr`：PaddleOCR 3.7 与 PaddlePaddle CPU；
- `models`：ResNet18 预训练权重和 PP-OCRv6 medium 检测/识别权重；
- `dataset_v1`、`defect_dataset_v1`：无泄漏训练集和已复核缺陷种子集；
- `runs`：模型、逐图结果、阈值和验收报告。

项目路径含中文，而 Anomalib 2.6 的目录检查只接受 ASCII。运行脚本会用 `V:` 临时映射当前项目，实际文件仍位于 E 盘项目目录。重新训练、OCR 盘点和复验：

```powershell
./scripts/visual_ml/run_patchcore.ps1
./scripts/visual_ml/run_ocr.ps1
./scripts/visual_ml/run_acceptance.ps1
```

首轮实验使用 15 张正常训练图、6 张验证正常图、3 张验证异常图、4 张测试正常图和 2 张测试异常图。固定随机种子后的 PatchCore 测试异常召回率为 100%，但误报率仍为 25%；OCR 对 32 张有效游戏图的 CPU P95 耗时约 6.65 秒，且没有期望文本真值。按 `tools/visual_ml/acceptance_policy.json`，二者都不得作为正式阻断项，当前只允许已验证的规则和已审批 ROI 基线阻断。

真实设备校准按 `device_id + build_id` 单独计算，单域至少需要 20 张正常验证图和 10 张异常验证图。现有 Android 域只有 1 张验证正常图、没有异常图；Windows 域为 5 张正常和 3 张异常，且历史记录都缺失构建号。因此 `device_thresholds.json` 明确标记为 `insufficient_data`，不能把全局阈值冒充真实设备阈值。

正式启用 PatchCore/OCR 门禁前，必须补齐验收策略列出的样本量、设备、构建、精确率、召回率、误报率和耗时要求。OCR 还需要检查点级 `expected_text` / `forbidden_text` 真值；仅仅“识别出一些字”不是通过依据。
