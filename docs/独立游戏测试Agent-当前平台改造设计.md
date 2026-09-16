# 独立游戏测试 Agent：当前测试平台改造设计

版本：v1.0 设计稿｜日期：2026-09-16｜状态：设计基线；实现进度见[实施状态](独立游戏测试Agent-实施状态.md)

配套文档：[独立游戏测试 Agent：架构与实现详细设计](独立游戏测试Agent-架构与实现详细设计.md)。跨系统契约以配套文档第 5—8 节为准，本篇定义当前平台的具体落点。

## 1. 目标与已确认边界

把当前 Android / Windows Unreal 测试平台接入一个独立、通用的游戏测试 Agent。平台继续负责底层执行、设备调度、资源互斥、原始结果判定和证据生产；Agent 负责理解目标、能力发现、规划、工具调用、诊断、补充调查、复测和报告。

用户已确认首版不自动修改游戏代码或提交修复。报告可以提供修复建议，但必须区分“建议”“已验证的诊断”和“问题已修复”。首版交付详细 Markdown 设计；基础设施没有指定厂商或既有队列约束。

两种入口：

1. **Agent 主动调用平台**：用户提交目标，Agent 通过平台 MCP 适配器发现能力、创建测试、等待完成、获取证据、安排调查。
2. **平台主动触发 Agent**：平台正常执行后，通过确定性规则判断异常是否值得调查，可靠发布结构化事件；Agent 消费后创建调查，必要时再通过 MCP 调用平台，最终回传报告。

当前平台可以保留 Unreal / Lyra 定位；通用性由独立 Agent 的领域契约和适配层实现，不要求先把整个平台改成支持所有游戏引擎。

## 2. 实际代码基线

本设计基于工作区代码静态检查，未启动后端、连接数据库或运行真实游戏。本节中的“已有”表示代码存在，不代表已通过此次运行验证。仓库当前大量文件处于未跟踪状态，不以 Git 提交号描述平台基线。

| 能力 | 代码依据 | 接入判断 |
| --- | --- | --- |
| FastAPI 控制面与认证 | `backend/app/main.py`、`backend/app/security.py` | 复用，新增集成专用接口及服务身份 |
| MySQL 持久化执行任务、租约、fencing token | `backend/app/services/execution_queue.py` | 保留；Agent 不直写其任务表 |
| 节点和设备归属 | `backend/app/services/execution_nodes.py` | 转换为可查询的目标能力和实时可用性 |
| 测试用例目录、执行结果、性能摘要 | `backend/app/services/catalog.py` | 首个端到端接入对象 |
| Automation / BuildGraph | `backend/app/api/automation.py`、`backend/app/services/automation.py` | 通过显式映射接入，避免猜测框架参数 |
| 平台内部 Driver 注册表 | `backend/app/services/execution_drivers/registry.py` | 保持其内部职责；与外部 MCP 能力注册分开 |
| CI 编排和 manifest | `backend/app/services/ci.py`、`backend/app/services/run_manifest.py` | 复用运行关系、结果与产物索引 |
| 基础运行、通用任务保存 | `backend/app/services/runner.py`、`backend/app/services/runtime_store.py` | 增加可共享事务的集成写入点 |
| 性能数据和规则诊断 | `performance.py`、`performance_ingest.py`、`performance_baseline.py`、`performance_diagnosis.py` | 提供初步结论及其依据，不充当最终根因证明 |
| 文件 manifest / 下载 / 清理 | `backend/app/services/artifact_storage.py`、`backend/app/main.py` | 增加 artifact ID、访问范围、保留关联 |
| 既有 Lyra 生成 Agent | `backend/app/services/agent/`、`LyraTestAgent/` | 保留原功能，首版不迁移其规划和生成逻辑 |
| 前端报告和任务入口 | `frontend/app.js`、`frontend/api-client.js`、`frontend/index.html` | 新增调查状态、报告和人工操作入口 |

特别注意：

- `PersistentExecutionQueue.complete()` 写入任务级完成状态，不能仅凭其 `passed` 推断所有业务断言通过；异常触发应读取具体业务运行与性能结果。
- `catalog.py` 中用例结果与性能采样在事务内写入；这是用例终态快照的优先落点。
- `RuntimeStore.save()` 当前自己开启数据库连接。不能在它返回后另写 outbox 并声称是同一事务，需要增加接收连接的保存方法或应用层事务封装。
- 旧 Agent README 提及 SQLite，但当前 `AgentTaskStore` 接受平台 `Database`，包含历史 SQLite 兼容路径。实际部署应以配置和代码为准。
- `docs/execution-architecture.md` 部分选机、Driver 和 Windows 资源描述可能落后于 README / 代码。此次设计不把旧文档中的未来计划当成当前缺口。

## 3. 改造后的部署与职责

```mermaid
flowchart LR
    User[用户] --> Agent[独立 Game Test Agent]
    Agent --> MCP[平台 MCP Adapter 独立进程]
    MCP --> API[平台 Integration API]
    API --> Services[现有业务服务]
    Services --> Jobs[(现有 MySQL 执行队列)]
    Jobs --> Workers[现有 Worker / Driver]
    Workers --> Game[设备与游戏]
    Services --> Snapshot[(结果快照与触发任务)]
    Snapshot --> Policy[异常规则评估器]
    Policy --> Outbox[(平台 Outbox)]
    Outbox --> MQ[RabbitMQ]
    MQ --> Agent
    Agent --> MQ
    MQ --> Inbox[平台报告消费者]
    Inbox --> Reports[(调查与报告投影)]
    Reports --> UI[现有 Web 页面]
```

平台 MCP Adapter 单独部署，调用 Integration API，不导入平台业务实现、不直连业务数据库。这样 MCP SDK 的依赖不会污染当前 FastAPI 环境，也能为其他平台复用接入方法。

独立 Agent 内部采用配套文档定义的 Temporal 持久化工作流、Agents SDK 推理步骤和证据驱动调查循环。Temporal 属于 Agent 的部署依赖；当前平台继续使用已有 MySQL 执行队列，无须把设备任务迁移到 Temporal。平台也不需要知道 Agent 内部使用了几个专职分析角色。

当前 `backend/requirements.txt` 固定 Pydantic 2.10.2，而用户提供的 Agents SDK 源码要求 Pydantic >=2.12.2，并有其他不同的依赖下限。独立 Agent、MCP Adapter、旧平台应分别锁定依赖；此次接入不要求原平台安装 `openai-agents`。

### 3.1 责任分工

| 工作 | 所有者 |
| --- | --- |
| 业务测试通过/失败及原始质量门禁 | 平台 |
| 是否发出自动调查请求 | 平台规则评估器 |
| 是否有足够证据、下一步调查什么 | Agent |
| 准入、预算、权限、重复动作拦截 | Agent 确定性控制层 + 平台二次校验 |
| 设备调度、安装、执行、采样、进程终止 | 平台 Worker / 引擎工具提供方 |
| 运行与证据之间的关联及原始真实性 | 证据生产方 |
| 报告生成 | Agent；平台保存可展示的只读投影 |
| 人工重新调查、取消、扩充预算 | 有权限的用户，通过明确的任务操作 |

## 4. 接入能力及 API 映射

### 4.1 首版 MCP 工具

以下均是**拟新增 MCP 工具名**，不是现有工具。命名遵循 `gt_*` 公共契约；多个平台实例通过 Agent 注册表中的 `provider_id` 区分。

| MCP 工具 | 新 Integration API | 现有复用点与必要改造 |
| --- | --- | --- |
| `gt_capabilities_list` | `GET /api/integrations/v1/capabilities` | 汇总套件、Driver、节点能力；增加版本、权限和支持状态 |
| `gt_tests_search` | `GET /api/integrations/v1/tests` | 映射 `/api/test-cases`、`/api/automation/suites`；统一查询、分页与引用 |
| `gt_targets_list` | `GET /api/integrations/v1/targets` | 复用节点与 Automation target 信息，返回健康与可调度性 |
| `gt_runs_submit` | `POST /api/integrations/v1/runs` | 包装用例、Automation 或 CI 创建；新增强幂等及通用运行映射 |
| `gt_runs_get` | `GET /api/integrations/v1/runs/{id}` | 映射各运行详情；同时返回执行状态与测试判定 |
| `gt_runs_find_by_action` | `GET /api/integrations/v1/runs/by-action/{action_id}` | 新增按动作身份对账；必须按调用主体和项目过滤 |
| `gt_runs_cancel` | `POST /api/integrations/v1/runs/{id}/cancel` | 复用 execution job / CI 取消，显式处理父子运行 |
| `gt_evidence_list` | `GET /api/integrations/v1/runs/{id}/evidence` | 从 manifest 和性能摘要建立稳定 artifact ID 索引 |
| `gt_evidence_read` | `GET /api/integrations/v1/artifacts/{id}/content` | 包装现有安全下载；增加大小、范围、项目权限、哈希元数据 |
| `gt_runs_compare` | `POST /api/integrations/v1/comparisons` | 复用基线统计；新增环境匹配与“不可比较”判定 |

`gt_runs_submit` 在首版使用已存在的测试引用和已登记采样配置。补证通常通过创建带 `capture_profile` 的新运行实现。不要发布“任意采集内存快照”“任意解析引擎 trace”等实际尚无实现的能力。新增采集器完成契约验证后才出现在能力目录中。

### 4.2 统一入口为什么必要

当前存在基础 run、test case run、automation run、BuildGraph run、CI pipeline 等多种记录。Adapter 不应根据某个 ID 的格式猜测查询哪个接口。

新增 `integration_runs` 映射：`external_run_id → native_kind + native_id + execution_job_ids`。公共接口只接收 `external_run_id`；保留 `native_kind/native_id` 用于平台排障。`provider_id + project_id + external_run_id` 构成完整跨系统引用。

请求中的测试引用明确为 `case:<id>`、`suite:<id>` 或 `pipeline:<id>`，映射器校验是否存在、版本是否匹配、目标是否受支持。未知类型返回 `CAPABILITY_UNAVAILABLE`，不退化为任意命令执行。

### 4.3 写入幂等性必须落在业务事务内

幂等唯一键：`(service_principal, project_id, idempotency_key)`；同时保存规范化请求哈希。同键同参返回原结果；同键异参返回 HTTP 409 / `IDEMPOTENCY_CONFLICT`。

一次提交须在同一数据库事务中创建或保存：幂等记录、业务 run、`integration_runs` 映射、执行队列 job。若现有 `create_run` / `enqueue` 各自提交，需新增接受事务连接的内部方法，原 HTTP 调用继续复用该方法。不能仅在 Adapter 内存里缓存请求，也不能先提交业务 run 再写去重记录。

若个别旧业务暂无法原子入队，先限定首版支持范围，或在平台使用持久化 command 表并由幂等 dispatcher 建立运行；此路径必须暴露 `accepted` 状态及按 `action_id` 对账，不能标成“已执行”。

## 5. 结果标准化和证据改造

### 5.1 结果的三个维度

公共 `RunResult` 分离：

- `execution_status`：`queued/running/succeeded/failed/canceled/unknown`，表示执行过程。
- `test_verdict`：`passed/failed/inconclusive/not_evaluated`，表示测试断言。
- `findings[]`：崩溃、性能回归、疑似泄露、基础设施异常等独立发现。

进程成功退出但断言失败、功能测试通过但性能越界、采样不完整，都可以正确表达。Agent 报告不能把原始失败记录改为通过。`execution_source=real/simulated` 沿用并传到事件、证据、复测和报告。

### 5.2 必须补全的上下文

为外部接口建立运行上下文快照：`project_id`、构建标识与可用时的哈希、代码 revision、引擎及版本、目标 OS、设备型号、驱动/画质/分辨率、测试版本、场景与随机种子、开始结束时间、采样窗口、数据质量和原始引用。缺失值用 `null` 和 `missing_fields`，不以默认值冒充实测。

历史运行允许懒加载转换；有明确 `normalization_version`。新事件只使用已持久化快照，不能因后续修改用例配置而改变历史解释。

### 5.3 证据索引

新增索引字段：`artifact_id`、运行引用、类型、MIME、字节数、SHA-256、采集时间、状态、生产工具版本、是否脱敏、保留期限、原始来源和访问方式。

跨服务传 artifact ID 与受控访问引用，不传要求 Agent 挂载的 `E:\...` 绝对路径。文件仍可保存在现有共享目录；未来切换对象存储不改变契约。

文本支持受限区间和分页；图片返回必要尺寸与格式；视频先提供关键帧索引；大型 trace 由已有离线分析器产生摘要，摘要必须关联原文件哈希、查询参数和解析器版本。没有解析器时返回“能力缺失”，不能让模型声称已经读取二进制 trace。

`availability` 至少有 `pending/ready/missing/expired/failed`。元数据 ready 之前允许发布异常通知，但要指明 `evidence_pending`；稍后发布 `game_test.evidence.updated`。Agent 可在截止时间内等待并对账。

调查打开时为关键证据建立有上限的 retention hold；关闭后按策略释放。下载 404 区分尚未产生与已过期。SHA-256 证明内容一致性，身份认证与生产来源记录负责来源可信性。

## 6. 平台何时触发 Agent

### 6.1 确定性触发规则

先规则、再 Agent 调查。规则评估不调用模型，避免每个采样点触发 LLM，也便于审计和重放。

| 异常 | 首版默认触发建议 | 需要包含的证据 | 降噪处理 |
| --- | --- | --- | --- |
| 用例失败 | 业务终态失败且没有已知可忽略签名 | 断言、步骤、日志、测试与构建引用 | 平台自动重试尚未结束时延迟；保留每次 attempt |
| 崩溃 | 明确崩溃信号即建立异常候选 | 退出信息、崩溃栈/转储引用、发生窗口 | 相同运行相同崩溃只触发一次 |
| 性能回归 | 样本合格、匹配基线、越过项目阈值 | 指标值/单位、窗口、基线与设备配置 | 不匹配基线仅报绝对 SLO 越界，不写“回归” |
| 疑似内存泄露 | 重复循环后持续增长或未回落，满足项目规则 | 内存类型、采样序列、循环标记、GC/卸载信息 | 事件命名 `memory_leak_suspected`，不能从 RSS 单次增长确认泄露 |
| 基础设施异常 | 重试耗尽，或同节点多个运行同类故障 | Worker/设备健康、超时、工具错误 | 按节点与窗口聚合，避免每个用例独立开案 |

默认排除 simulated、人工取消、已知维护、单次设备短暂离线、样本不足的性能比较；排除只影响自动开案，仍保存观察事实。手工请求可以调查 simulated 数据，但报告明确不能作为正式验证。

触发规则保存 `rule_id/version`、启停、匹配范围、严重级别、阈值/单位、最少样本、连续窗口、冷却时间、聚合键、预算配置、动作权限。阈值由项目测试标准提供；文档示例数值不作为通用游戏标准。

### 6.2 去重、关联和防止自触发循环

三种键分别使用：

- `event_id`：同一消息重投时不变，用于传输去重。
- `finding_id`：同一异常观察的稳定标识，用于规则反复扫描去重。
- `incident_key`：平台、项目、构建/分支、测试、环境、规范化异常签名、聚合窗口形成的键，用于合并相关观察；保存可解释组成，不只留哈希。

Agent 发起复测时带 `origin=agent`、`investigation_id`、`root_event_id`、`causation_id`、`investigation_depth`。该复测发现默认追加到原调查，**不自动创建新的调查**。不同高严重度事件也须经独立策略才能另开案，并保留父链。平台自己的重试、Agent 请求的复测、MQ 重投分别计数。

### 6.3 触发流水线与事务边界

建议把“可靠记录异常候选”和“是否发送给 Agent”拆开：

1. 业务结果提交事务中，同时保存 `integration_result_snapshots` 和 `agent_trigger_jobs`。
2. 规则 Worker 领取 trigger job，根据固定规则版本生成 findings 与判断。
3. 同一事务内写 findings、触发决定、必要的 outbox 事件并完成 trigger job。
4. Outbox 发布器只负责可靠发送，不执行 LLM 或等待测试。

这样业务终态事务不必访问 MQ 或跑耗时规则。规则 Worker 宕机可按租约恢复。对完全未生成业务 run 的 Worker 故障，由执行队列终态写单独的基础设施候选；恢复器对持久化终态做周期性核对，补齐遗漏候选。

不要在模型读取 `/performance/diagnoses` 这类 GET 时产生开案副作用。诊断查询与自动触发走相同算法，但触发是显式后台写入任务。

## 7. 消息可靠性与报告回传

### 7.1 推荐部署

开发联调：单机 RabbitMQ + 持久化卷；生产：三个故障域中的 RabbitMQ 节点，使用 quorum queues，发布确认和消费手动确认。单机配置用于联调，不宣称具备高可用。确认与 quorum 行为依据 [RabbitMQ 确认机制](https://www.rabbitmq.com/docs/confirms) 和 [quorum queues](https://www.rabbitmq.com/docs/quorum-queues)。

Exchange、routing key、消息字段见配套文档第 6 节。平台使用独立 broker 用户，限制为该平台的发布和报告队列读取权限；TLS 和凭据轮换由部署配置管理。

### 7.2 Outbox 发布流程

发布器领取 `pending` 且到期的记录，加短租约；发送持久化消息，开启 publisher confirms 和 `mandatory`。收到确认且没有 unroutable return 后，更新 `published_at`。网络中断或确认未知时重试原 `event_id`，下游去重。确认丢失会导致重复，不能宣称端到端 exactly-once。重传重复的可能性见 [RabbitMQ 可靠性指南](https://www.rabbitmq.com/docs/reliability)。

指数退避与抖动由本地 outbox 调度，不依赖延迟消息插件。长期失败进入可检索的 failed 状态并报警；修复后可以保留同一事件 ID 重放。异常 outbox 积压不阻塞正常测试，但业务结果和候选同事务写入失败时，应将该写入错误暴露并进入持久化恢复流程，不能静默遗漏。

### 7.3 报告消费者

消费 `game_test.investigation.updated/completed` 后，在一个平台事务里：

1. 校验消息大小、Schema 主版本、来源身份、platform/project 归属。
2. 按 `(source,event_id)` 插入 inbox，重复消息直接读已有处理状态。
3. 按 `investigation_id + revision` 更新投影；旧 revision 不覆盖新报告。
4. 保存报告摘要、不可变报告引用、哈希、根事件、关联运行和状态。
5. 提交事务后 ACK。

大报告先由 Agent 写入其报告存储，消息传引用。平台异步拉取并校验哈希，失败时展示“报告附件同步中”；已接收摘要不被丢弃。Agent Outbox 保证重发；平台支持按已知调查 ID 主动对账恢复漏掉的投影。

消息格式错误进入持久化隔离记录/死信流程；数据库暂时故障则暂停消费并退避重连，不立即无限 `requeue`。死信重新发布也要先持久化或拿到确认，再 ACK 原消息。

## 8. 拟新增表和索引

表均属于平台 MySQL，通过现有 `schema.py` / `migrations.py` 管理；下一迁移号实施时分配。以下是逻辑设计，实施时生成 MySQL DDL 并验证索引长度、事务与并发行为。

| 表 | 核心字段 | 关键约束 / 索引 |
| --- | --- | --- |
| `integration_runs` | external/native 引用、项目、action、来源链、上下文快照 | PK external ID；项目内 action 唯一；native 引用唯一 |
| `integration_commands` | principal、project、幂等键、请求哈希、响应、状态 | 三元唯一键；状态/更新时间索引 |
| `integration_result_snapshots` | run、revision、标准结果 JSON、快照时间 | `(run_id,revision)` 唯一 |
| `integration_artifacts` | artifact、run、元数据、内部路径、过期时间 | artifact 唯一；run/type、expires_at 索引 |
| `integration_artifact_holds` | artifact、investigation、expires_at | 二元唯一；过期索引 |
| `agent_trigger_jobs` | run/revision、状态、租约、attempt、next_attempt_at | `(run_id,result_revision)` 唯一；可领取条件索引 |
| `agent_trigger_rules` | rule/version、范围、策略 JSON、启用状态 | 规则版本不可变；启用版本引用 |
| `agent_findings` | finding、incident_key、规则版本、事实、触发决定 | finding 唯一；incident_key/时间索引 |
| `agent_event_outbox` | event、type、payload、状态、租约、重试、错误 | event 唯一；状态/next_attempt_at |
| `agent_event_inbox` | source/event、摘要哈希、处理状态、received_at | `(source,event_id)` 唯一 |
| `agent_investigation_links` | investigation、root_event、run、revision、报告摘要/引用 | investigation 唯一；run/更新时间 |

事件 payload 不包含秘钥或大文件。外部传来的 project ID 不能直接覆盖平台已有归属。去重记录的保留时间必须覆盖 MQ 保留、最大重试及人工重放窗口；过期历史重放默认只重建投影，不自动重复执行测试。

## 9. 文件级开发清单

以下新增目录与文件名均为建议，不代表已经创建实现。

| 改动位置 | 任务 | 验收重点 |
| --- | --- | --- |
| 新增 `backend/app/api/integrations.py` | 通用能力、运行、证据接口 | 错误码、分页、鉴权、项目边界 |
| 新增 `backend/app/services/integrations/schemas.py` | 公共契约映射 | 与 Agent 契约样例一致 |
| 新增 `.../run_facade.py`、`capabilities.py` | 运行映射与能力目录 | 无猜测路由；未实现能力不发布 |
| 新增 `.../evidence.py` | artifact ID、访问、保留 | 无路径逃逸；过期明确；内容哈希 |
| 新增 `.../trigger_policy.py`、`events.py` | 异常规则与事件构造 | 规则可重放；Agent 子运行不自循环 |
| 新增 `.../store.py`、`outbox.py`、`report_consumer.py` | 事务、消息投递、报告投影 | 重复、乱序、崩溃恢复 |
| 新增 `backend/app/integration_worker.py` | trigger/outbox/report 后台角色 | 独立于设备执行槽；健康检查和排空 |
| `catalog.py` 终态事务 | 写快照和 trigger job | 结果与候选原子提交 |
| `runtime_store.py` 与 `automation.py`、`runner.py` | 增加共享事务保存、快照钩子 | 不改变旧调用行为；禁止双写漏洞 |
| `ci.py` | 父子运行关联、CI 异常聚合 | 一次失败不从父子层重复开案 |
| `execution_queue.py` | 事务化提交支持；终态基础设施候选 | 现有租约和 fencing 行为不回归 |
| `schema.py`、`migrations.py` | 新表、唯一约束、迁移验证 | 重入安全，旧数据不必一次性重写 |
| `main.py`、`security.py` | 注册 API、集成主体和 scopes | 普通读 token 无法通过 MCP 间接执行 |
| 新增独立 `integrations/platform-mcp/` 项目 | MCP Server，HTTP 客户端和参数映射 | 单独 pyproject / lock / 进程，不安装在 backend venv |
| `frontend/api-client.js`、`app.js`、`index.html`、`styles.css` | 调查状态及报告展示 | 原报告与 Agent 分析分栏；取消/重试有权限 |
| `docker-compose.yml` / 新部署模板 | 开发 MQ、Integration Worker、Adapter | 启停独立；不把 Windows 执行器强制容器化 |
| `.env.example` 与生产 runbook | 配置、轮换、告警、恢复 | 无明文实际凭据；功能开关可回滚 |

### 9.1 权限改造

现有 API/Admin Token 主要按读写分级。产品级集成应新增独立服务主体和 scopes，例如 `tests:read`、`runs:read`、`runs:submit`、`runs:cancel:own`、`evidence:read`。限制项目、目标池、允许采样配置和并发配额。

Adapter 保存平台凭据，模型只看到工具契约。平台验证调用身份与 `action_id`，不信任模型填写的 `approved=true`。故障注入、环境重置、基线提升、制品删除等不在首版自动授权列表中。

同一测试实例若也能被引擎 MCP 控制，所有写操作必须经同一资源所有者协调。首版引擎直连仅允许离线证据分析或独立隔离实例；不得绕过平台租约同时修改正在运行的游戏。

### 9.2 前端行为

运行详情新增“Agent 调查”：未触发及原因、待投递、已受理、调查中、等待复测、需要输入、已完成、证据不足、系统失败、取消中/已取消。显示根异常、已执行调查步骤、增量证据和最新报告 revision。

提供“请求调查”“追加背景”“取消调查”“查看复测运行”“查看引用证据”。人工请求通过独立 Agent API 的平台后端代理创建，不复用旧 `/api/agent/tasks` 的生成语义。模型不可用时原测试报告仍正常可用。

## 10. 部署、监控和回滚

建议配置：`AGENT_INTEGRATION_ENABLED`、`AGENT_AUTO_TRIGGER_ENABLED`、`AGENT_PLATFORM_ID`、`AGENT_API_URL`、`AGENT_SERVICE_TOKEN_REF`、`AGENT_BROKER_URL`、`AGENT_OUTBOX_BATCH_SIZE`、`AGENT_TRIGGER_POLICY_VERSION`。名称为新设计；秘密通过运行环境注入，不提交到仓库。

观测指标：触发候选数、规则抑制率、outbox 最大年龄/失败数、inbox 重复率、死信数量、调查完成延迟、报告同步失败、幂等冲突、未经授权调用、补测设备分钟数。日志贯穿 `event_id → investigation_id → action_id → external_run_id → job_id → artifact_id`。

上线顺序：先加表和只读接口，再上线 Adapter；规则先 shadow 记录不发消息；再开启手动调查与受控复测；最后按项目/异常类型放量自动事件。shadow 下的历史事件不默认补发。

回滚时关闭新调查触发和新写工具准入，保留结果/候选、outbox、报告消费者和对账服务以处理在途事件。对已运行复测按既有取消或正常完成策略处理，不能仅停止 Agent 进程后假设游戏已停止。数据库迁移先采取增量兼容，回滚不删除新表中的审计和调查记录。

## 11. 分期交付与验收

| 阶段 | 可交付结果 | 完成标准 |
| --- | --- | --- |
| P0 契约与结果 | 契约样例、run 映射、只读能力/证据接口 | 同一失败可从标准结果定位到原始证据 |
| P1 主动模式 | 独立 MCP Adapter、幂等提交/查询/取消、Agent 手动目标 | Agent 能发现真实套件、执行、读取报告；重试无重复运行 |
| P2 事件模式 | 快照、规则、Outbox/Inbox、MQ、报告投影 | 正常失败自动开案，Agent 故障不阻断平台测试 |
| P3 调查闭环 | 带来源链的补证复测、预算与资源限制 | 证据不足可补测；新增证据进入原案；停止条件生效 |
| P4 生产门禁 | HA、隔离权限、迁移、重放、故障演练 | 满足下表及配套文档的跨平台契约验收 |

关键验收用例：

1. **两种入口**：手动目标和平台失败事件，最终都能返回带原始证据引用的报告。
2. **结果原子性**：在业务结果提交与候选写入之间故障注入，恢复后不存在“已提交终态但永久无候选”。
3. **发布不确定性**：Broker 已收消息但确认丢失，重投后只有一个调查。
4. **写工具不确定性**：平台已创建测试但响应丢失，按同一 action/key 对账，只有一个实际运行。
5. **ACK 时机**：消费者在 DB 提交前后分别崩溃，恢复后既不丢案也不重复副作用。
6. **乱序和迟到证据**：旧报告不覆盖新版本，完成事件早于证据 ready 不产生虚构分析。
7. **禁止循环**：Agent 复测连续失败，仍只追加原调查且受预算限制。
8. **模拟隔离**：simulated 运行不通过生产触发规则、不被报告当成真实验证。
9. **取消恢复**：Agent 取消与平台完成竞态被保留，已启动子运行最终可对账。
10. **平台边界**：Agent/MQ 断网时普通测试仍能执行，触发候选恢复后可处理。
11. **权限边界**：只读身份、跨项目引用、伪造来源链、任意文件路径均被拒绝。
12. **既有功能回归**：执行队列节点亲和、租约/fencing、CI 父子流程、旧 Agent 接口及原报告保持有效。

测试分层采用契约测试、事务并发测试和小规模端到端故障演练；LLM 调试使用固定样例证据，不需要每次回归调用真实模型或启动完整游戏。

## 12. 实施前待补充的环境数据

本设计已确定技术方向，不以这些数据作为文档交付前置条件。实施时收集：首个接入项目/目标池、可用测试套件、异常与性能阈值、日事件量/峰值、复测资源预算、证据保存期、现有身份系统，以及 Unity MCP 或执行环境的实际候选。

生产上线需冻结契约版本、SDK 与 MQ 依赖锁、部署拓扑和服务级目标。Unity 能力需单独接入验证；当前平台的 Unreal 代码存在不代表 Unity 已可执行。
