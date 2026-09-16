# Agent 测试用例生成模块重构计划

> 文档状态：设计稿 1.0  
> 适用项目：Android / Windows Unreal Lyra 自动化测试平台  
> 目标范围：需求理解、测试用例设计、自动化可行性判定、Lyra TestSpec/CQTest 生成与真实运行闭环  
> 参考实现：Spec2Case 的 BLOCK/LU/Integration LU 流水线；QuAIA 的专业角色拆分、结构化输出和独立审查思想

## 1. 结论与改造原则

本次改造不把 Spec2Case 或 QuAIA 作为独立平台嵌套进当前系统，而是重建当前平台中的“测试用例生成域”。Spec2Case 提供需求原文分块、逻辑单元拆分和分单元生成的核心方法；QuAIA 提供生成、分类、审查角色分离的参考；当前 LyraTestAgent 继续负责经过审批的自动化候选从 TestSpec 到 C++、构建、发现、运行和修复的下半程。

改造完成后，平台必须形成下面这条可以真实闭环的主链路：

```text
需求文档
  -> 需求事实审查与人工确认
  -> BLOCK 原文锚点
  -> LU / ILU 测试设计单元
  -> 结构化 GameTestCase
  -> 独立质量审查
  -> 自动化可行性与 Runner 路由
  -> 人工批量评审
  -> Lyra TestSpec
  -> ImplementationPlan / C++ Patch
  -> PatchGuard
  -> 隔离构建
  -> Automation 发现
  -> 真实执行
  -> 可运行测试用例入库
```

核心原则如下：

1. Agent 之间不使用无约束自然语言对话，只交换有版本号的结构化对象。
2. 单 Agent 和多 Agent 使用同一套输入、输出和质量门禁；前端开关只改变执行策略。
3. PRD 和人工确认是产品事实来源；Lyra 源码、既有测试和能力目录是自动化实现证据，两类证据不得混用。
4. BLOCK、LU、ILU 必须可以确定性校验，不能只依赖模型自我判断。
5. “生成了用例”不是成功；只有经过真实构建、发现和执行的自动化用例才能标记为 `runtime_verified`。
6. 无法自动化的用例仍可以作为有效的手工测试设计入库，但必须明确写出阻塞原因，不能伪装为可执行用例。
7. 优先推翻无追溯、无结构门禁、只适配单条自由文本的旧生成代码；保留已经验证有效的 Lyra 证据规划和执行门禁。

## 2. 当前系统问题

### 2.1 当前链路从单条自然语言直接进入 TestSpec

现有 LyraTestAgent 擅长处理类似“生成一个武器开火造成伤害的 CQTest”的单条请求，并围绕该请求完成相似测试检索、源码符号检索、TestSpec、ImplementationPlan、C++ 和运行验证。

它不负责下面这些测试设计问题：

- 一份较长 PRD 中包含多少独立测试目标；
- 哪些规则应该放在同一个测试上下文；
- 哪些场景属于跨模块或跨状态链路；
- 是否遗漏边界、异常、网络一致性或状态清理；
- 多条测试用例之间是否重复；
- 哪些用例适合 CQTest、ReplayBridge、Gauntlet 或人工执行。

因此当前系统缺少的是 TestSpec 上游的“测试设计层”，而不是再增加一个直接写 C++ 的 Agent。

### 2.2 当前用例目录偏向执行配置，不是完整测试设计库

现有 `test_cases` 主要保存 framework、suite、automation path、run filter、map、platform 和 performance budget，适合保存已经可以运行的用例。它缺少完整步骤、预期结果、需求追溯、版本和审查信息。

本次改造不能简单把生成结果塞入现有 `test_cases`。应新增测试设计实体，自动化落地成功后再晋升到执行目录。

### 2.3 Spec2Case 可借鉴，但不能直接接入

Spec2Case 的优势是：

- 先审查需求闭环，再请求人工确认；
- 使用连续 BLOCK 保存需求原文边界；
- 将独立功能组织为 normal LU；
- 将跨 LU 链路组织为 integration LU；
- 按 LU 控制上下文，降低长 PRD 直接生成造成的遗漏和污染；
- 对 BLOCK 覆盖、引用关系和 LU 结构执行确定性校验。

其当前实现不适合直接使用：

- Flask、SQLite、后台 daemon thread 与当前平台任务体系重复；
- AutoGen 角色对象没有必要成为新的运行时依赖；
- 最终输出为 Markdown 九列表格，解析和字段表达能力不足；
- 最终质量审查在主路径中被关闭；
- 输出时移除了部分内部追溯字段；
- 没有 Lyra 环境、网络拓扑、自动化能力和 Runner 信息。

### 2.4 QuAIA 可借鉴，但不引入完整微服务框架

QuAIA 将 Requirements Review、Test Case Generation、Classification、Review、Execution 和 Incident Creation 拆成独立角色，并使用结构化模型传递结果。这种职责隔离值得借鉴。

当前阶段不引入它的完整 A2A、Agent Discovery、独立服务部署、Qdrant、Zephyr/Xray 和健康检查体系，原因是：

- 当前平台已经有持久化任务、checkpoint、资源锁、Worker 和恢复机制；
- Spec2Case 与 QuAIA 的 Requirements Review、Generation 职责大量重叠；
- Lyra 执行不是通用 UI/API Agent 能替代的；
- 同时维护两个 Orchestrator 会造成任务状态、取消、重试和权限边界重复；
- QuAIA 使用 AGPL-3.0，直接复制代码还需要额外的许可证评估。

本项目只借鉴其架构思想，并在现有代码风格下独立实现。

## 3. 目标架构

```mermaid
flowchart TD
    Input["需求文本 / 文件 / 截图"] --> Normalize["文档规范化"]
    Normalize --> Review["需求事实审查"]
    Review --> HumanConfirm{"需要人工确认?"}
    HumanConfirm -->|是| ConfirmUI["人工确认"]
    ConfirmUI --> FinalReq["Final Requirement"]
    HumanConfirm -->|否| FinalReq

    FinalReq --> Blocks["BLOCK Builder + Validator"]
    Blocks --> Units["LU / ILU Builder + Validator"]
    Units --> Strategy{"Multi-Agent Enabled?"}

    Strategy -->|否| Single["单生成器按 Unit 生成"]
    Strategy -->|是| Specialists["专业生成器 / 并行 Unit 生成"]
    Single --> Merge["Case Merger"]
    Specialists --> Merge

    Merge --> StaticGate["确定性质量门禁"]
    StaticGate --> Critic["Independent Reviewer"]
    Critic --> Apply["受控应用审查动作"]
    Apply --> StaticGate2["二次确定性门禁"]
    StaticGate2 --> Router["Lyra Automation Router"]
    Router --> BatchReview["人工批量评审"]

    BatchReview --> Manual["Manual Case Library"]
    BatchReview --> Replay["ReplayBridge 规格"]
    BatchReview --> Gauntlet["Gauntlet / Performance 规格"]
    BatchReview --> CQ["Lyra TestSpec"]

    CQ --> Plan["ImplementationPlan"]
    Plan --> Patch["C++ Patch"]
    Patch --> Guard["PatchGuard + Trace Gate"]
    Guard --> Build["隔离 Build"]
    Build --> Discover["Automation Discovery"]
    Discover --> Run["真实运行"]
    Run --> Catalog["Executable Test Catalog"]
```

### 3.1 模块边界

新模块建议放在：

```text
backend/app/services/test_design/
  schemas.py
  orchestrator.py
  requirement_service.py
  block_service.py
  unit_service.py
  generation_service.py
  review_service.py
  quality_gate.py
  automation_router.py
  testspec_adapter.py
  artifact_service.py
  llm_gateway.py
```

职责边界：

- `test_design`：从需求到已审批 GameTestCase，以及自动化路由。
- `LyraTestAgent`：从一个已审批自动化候选到 TestSpec、实现计划、C++ 和验证。
- `catalog`：保存和运行已经可以执行的用例。
- `execution_queue`：承担生成任务、批量子任务和真实执行任务的持久化调度。

不允许 `test_design` 直接写 Lyra C++，也不允许 LyraTestAgent 重新解释整份 PRD。

## 4. 核心领域模型

所有模型都使用 Pydantic，包含 `schema_version`。LLM 必须通过结构化输出生成对象，禁止先输出 Markdown 表格再反向解析。

### 4.1 RequirementDocument

```json
{
  "schema_version": 1,
  "document_id": "REQ-DOC-001",
  "title": "武器换弹与弹药规则",
  "source_type": "text|markdown|docx|image_bundle",
  "original_content": "...",
  "normalized_content": "...",
  "content_digest": "sha256:...",
  "attachments": [],
  "created_by": "user",
  "created_at": "..."
}
```

`original_content` 永远只读。清洗、人工确认和后续修订必须生成新版本，不能覆盖原始输入。

### 4.2 RequirementFact 与人工确认

为了防止 Final Requirement 在重写过程中增加事实，建议将需求事实显式化：

```json
{
  "fact_id": "RF-001",
  "text": "弹匣为空时允许触发换弹",
  "source_document_id": "REQ-DOC-001",
  "source_span": {"start_line": 10, "end_line": 10},
  "source_type": "original|human_confirmation",
  "status": "confirmed",
  "tags": ["weapon", "reload"]
}
```

需求审查输出 `ConfirmationQuestion[]`，人工答案转换为新的 `RequirementFact`。模型不得把参考示例自动当成确认结论。

### 4.3 BLOCK

BLOCK 是需求原文的连续、完整、不可重叠分段，是所有测试用例追溯的基础。

```json
{
  "block_id": "B-001",
  "document_version_id": "REQ-V3",
  "type": "SECTION|TABLE|FLOW|RULE|APPENDIX",
  "title": "换弹触发条件",
  "start_line": 8,
  "end_line": 16,
  "text": "从最终需求版本按行截取得到的原文",
  "text_digest": "sha256:...",
  "fact_ids": ["RF-001", "RF-002"]
}
```

BLOCK Builder 只输出行范围和类型，不允许模型复制或改写正文。代码根据行范围回填 `text` 和 digest。

确定性约束：

1. 从第 1 行连续覆盖到最后一行；
2. BLOCK 之间无遗漏、无交叉、无重叠；
3. `start_line <= end_line`；
4. 每一行恰好属于一个 BLOCK；
5. `text` 必须由代码从 Final Requirement 截取；
6. BLOCK ID 根据排序重新编号，不能信任模型编号；
7. Final Requirement digest 变化后，旧 BLOCK 全部失效并重新构建。

### 4.4 LU

LU（Logical Unit）是一个相对独立、自包含、可以单独设计测试的需求逻辑单元。

```json
{
  "unit_id": "LU-001",
  "unit_type": "LU",
  "title": "换弹触发与弹药转移",
  "summary": "覆盖弹匣为空、备用弹药存在时的换弹行为",
  "primary_block_ids": ["B-002"],
  "support_block_ids": ["B-003"],
  "risk_tags": ["state_transition", "inventory_consistency"],
  "test_focus": ["正常路径", "边界", "状态转换"],
  "excluded_focus": []
}
```

LU 规则：

- primary BLOCK 包含可以直接驱动用例的产品事实；
- support BLOCK 只补充枚举、字段、约束、提示或上下文；
- 一个 primary BLOCK 只能归属一个 LU；
- support BLOCK 可以被多个 LU 引用；
- 只有背景、版本信息的 BLOCK 标记为 `support_only`，不进入生成上下文；
- 不允许为了增加并发或数量而过度拆分；
- 如果两个 BLOCK 拆开后无法形成完整 Arrange/Act/Assert，应合并到一个 LU。

### 4.5 ILU

统一使用 ILU（Integration Logical Unit）表示 Spec2Case 中的 `integration_lu/INT`。ILU 不重复生成单点规则，而是覆盖至少两个 LU 之间的状态、数据、对象或权限传递。

```json
{
  "unit_id": "ILU-001",
  "unit_type": "ILU",
  "title": "拾取武器、装备、开火和弹药扣减闭环",
  "covered_lu_ids": ["LU-001", "LU-002", "LU-003"],
  "evidence_block_ids": ["B-002", "B-005", "B-007"],
  "support_block_ids": ["B-008"],
  "flow_goal": "拾取武器后装备，开火后验证正确武器的弹药下降",
  "flow_outline": [
    "玩家拾取目标武器",
    "武器进入背包并成为当前装备",
    "玩家执行开火",
    "当前武器弹药下降且其他物品状态不受影响"
  ],
  "handoffs": [
    {
      "from_lu_id": "LU-001",
      "to_lu_id": "LU-002",
      "artifact": "inventory_item_instance",
      "expected_invariant": "拾取的实例与装备实例一致"
    }
  ],
  "excluded_atomic_focus": ["不单独重复验证拾取按钮可见性"]
}
```

ILU 必须满足：

1. 至少覆盖两个有效 LU；
2. `flow_outline` 至少两个阶段；
3. 至少存在一条可解释的 handoff；
4. handoff 明确前序产生的对象/状态如何被后序消费或观察；
5. evidence BLOCK 不能只由 support-only BLOCK 构成；
6. 不得把边界值逐项验证伪装成跨模块链路；
7. 如果没有真实跨 LU 关系，允许 ILU 数量为 0；
8. ILU 用例必须包含中间状态和最终闭环断言。

### 4.6 GameTestCase

```json
{
  "schema_version": 1,
  "case_id": "GTC-001",
  "source_unit_id": "ILU-001",
  "title": "拾取并装备步枪后开火扣减当前武器弹药",
  "objective": "验证拾取、装备、开火之间的对象和状态传递",
  "requirement_refs": [
    {"block_id": "B-002", "fact_ids": ["RF-003"]},
    {"block_id": "B-007", "fact_ids": ["RF-011"]}
  ],
  "preconditions": [
    {"id": "PRE-1", "text": "玩家已生成并可控制", "evidence_refs": ["B-001"]}
  ],
  "steps": [
    {
      "step_id": "STEP-1",
      "action": "拾取目标步枪",
      "expected": ["背包中出现对应物品实例"],
      "evidence_refs": ["B-002"]
    }
  ],
  "oracles": [
    {
      "oracle_id": "ORACLE-1",
      "subject": "player.ammo",
      "operator": "decreases_by",
      "expected": 1,
      "checkpoint_after": "STEP-3",
      "evidence_refs": ["B-007"]
    }
  ],
  "priority": "P0|P1|P2|P3",
  "case_type": "functional|boundary|negative|integration|network|performance|stability",
  "target_platforms": ["windows_client", "android"],
  "environment": {
    "map_name": "",
    "experience": "",
    "game_feature_plugins": [],
    "net_mode": "standalone|client_server|dedicated_server",
    "client_count": 1,
    "authority_expectation": "client|server|both"
  },
  "test_data": [],
  "cleanup": [],
  "automation": {
    "eligibility": "eligible|partial|manual|blocked",
    "recommended_runner": "cqtest|replay_bridge|gauntlet|performance|manual",
    "confidence": 0.0,
    "required_capabilities": [],
    "missing_capabilities": [],
    "reason": ""
  },
  "review_status": "draft|ai_reviewed|human_approved|rejected",
  "version": 1
}
```

`expected` 和 `oracles` 必须区分：前者是测试设计中的预期结果，后者是机器执行时可以读取和比较的具体观察方式。没有 oracle 不代表用例无效，但代表它不能直接晋升为自动化可运行用例。

## 5. 需求事实与实现证据分层

这是整个架构最重要的逻辑边界。

### 5.1 产品事实平面

只包括：

- 原始需求；
- 人工明确确认的答案；
- 由代码截取的 BLOCK 原文；
- 用户在用例评审页确认的修改。

产品事实决定应该测试什么、预期是什么。模型不能根据 Lyra 当前实现推断产品应该如何工作。

### 5.2 自动化证据平面

包括：

- Lyra 符号索引；
- CQTest 方法索引与 TestIR；
- API allowlist；
- ReplayBridge 动作和状态目录；
- Gauntlet suite、地图、Experience 和执行配置；
- 编译、发现、运行与 mutation 结果。

自动化证据只决定如何观察和执行，以及是否具备实现条件。

### 5.3 禁止的反向污染

例如需求只说“开火后弹药减少”，源码当前实现每次减少 1。除非需求或人工确认明确了数量，否则测试设计不能把“减少 1”写成产品预期。自动化层可以观察“新值小于旧值”，但不能用源码默认值改写需求事实。

## 6. 单 Agent 与多 Agent 可选策略

### 6.1 前端开关

前端生成表单增加：

```text
生成策略：
  ( ) 标准模式
  ( ) 多 Agent 协同模式
```

默认使用标准模式。高级设置中可以配置：

- 各阶段模型；
- 最大并发数；
- 每个 Unit 最大重试次数；
- 总 token 预算；
- 是否启用独立 Reviewer；
- 是否启用第二生成候选；
- 是否允许 Reviewer 提出 add/delete 动作。

API 中保存为 `GenerationPolicy`：

```json
{
  "strategy": "single|multi_agent",
  "max_concurrency": 3,
  "max_attempts_per_stage": 2,
  "enable_independent_review": true,
  "enable_specialist_generators": true,
  "token_budget": 200000,
  "fail_fast": false
}
```

### 6.2 标准模式

标准模式并不等于一次大 Prompt。它仍然是多阶段流水线，但同一类任务使用一个通用生成器：

```text
Requirement Reviewer
  -> BLOCK Builder
  -> Unit Builder
  -> 通用 Case Generator（逐 Unit）
  -> Reviewer
```

优点是成本低、结果容易复现、故障点少，适合默认启用。

### 6.3 多 Agent 协同模式

多 Agent 模式采用角色分工，而不是群聊：

- `RequirementReviewer`：只输出歧义和确认问题；
- `BlockBuilder`：只输出连续行范围；
- `UnitArchitect`：只输出 BLOCK 角色、LU、ILU；
- `FunctionalCaseWriter`：负责 normal LU 的功能、边界和异常用例；
- `IntegrationCaseWriter`：负责 ILU 的状态传递、数据一致性和闭环；
- `NetworkRiskWriter`：仅在 Unit 包含 replication、authority、多人关键词或证据时运行；
- `PerformanceRiskWriter`：仅在需求明确性能或长稳要求时运行；
- `CaseReviewer`：独立读取需求证据和生成结果，输出问题与修改动作；
- `AutomationClassifier`：输出建议，最终 Runner 由规则和能力证据决定。

Agent 是否被调用由 Unit 特征和规则决定，不是所有任务固定启动所有 Agent。

### 6.4 多 Agent 协同规则

1. 各 Writer 不直接读取其他 Writer 的自然语言输出，只读取同一 UnitContext。
2. 所有结果都转换为 `GameTestCase[]` 后才能合并。
3. 合并由代码执行 ID 重排、追溯校验和规范化。
4. Reviewer 不直接修改数据库，仅输出 ReviewAction。
5. ReviewAction 由代码检查允许字段和证据引用后应用。
6. Agent 冲突不采用投票；以产品事实、确定性规则和人工决定为准。
7. 同一 Unit 的第二候选只在首个候选质量低于阈值时生成，避免固定双倍成本。
8. 多 Agent 失败时不能静默降级；任务结果必须记录具体失败的角色。是否回退标准模式由 GenerationPolicy 明确控制。

### 6.5 两种模式必须同构

无论前端是否开启多 Agent，以下对象完全一致：

- BLOCK schema；
- LU/ILU schema；
- GameTestCase schema；
- ReviewAction schema；
- AutomationDecision schema；
- 数据库表；
- 人工评审 UI；
- TestSpec adapter；
- 质量门禁和最终验收标准。

这样多 Agent 才是可以 A/B 测试的生成策略，而不是两套无法比较的产品。

## 7. BLOCK、LU、ILU 详细流水线

### 7.1 Final Requirement 构建

输入：原始文档、RequirementFact、人工确认答案。  
输出：不可变 `RequirementVersion`。

门禁：

- 每个新增句子必须关联原始 span 或人工确认 fact；
- 对无法建立来源的句子标记为 `unbound_fact` 并阻塞；
- 生成前后执行事实覆盖比较；
- 原始需求中的否定约束和数值约束必须保留。

### 7.2 BLOCK 构建

模型只看带行号的 Final Requirement，输出范围。代码随后：

1. 排序范围；
2. 检查完整覆盖；
3. 对无效范围最多重试一次，并把全部校验错误返回模型；
4. 再失败则任务进入 `BLOCKED_BLOCK_PLAN`；
5. 根据范围截取原文并计算 digest；
6. 持久化 BLOCK 和验证报告。

### 7.3 LU/ILU 构建

UnitArchitect 输入带 BLOCK 标记的 Final Requirement，输出：

- `block_roles` 总账；
- `lus`；
- `ilus`；
- warnings。

代码执行：

- BLOCK 角色是否覆盖全部 BLOCK；
- primary 是否唯一归属；
- support 是否至少被使用一次；
- LU 是否有 primary；
- ILU 是否覆盖两个以上 LU；
- ILU handoff 是否连接有效 LU；
- evidence/support 是否引用有效 BLOCK；
- 是否存在 LU/ILU ID 冲突；
- 是否有孤立的可测试 BLOCK。

严重问题统一返回 UnitArchitect 重试；禁止代码猜测丢失引用。

### 7.4 UnitContext 组装

代码根据引用回填上下文，Writer 不接收整份 PRD：

```json
{
  "unit": {},
  "primary_blocks": [],
  "support_blocks": [],
  "related_facts": [],
  "global_constraints": [],
  "lyra_domain_hints": [],
  "generation_policy": {}
}
```

`lyra_domain_hints` 只能包含术语解释和测试设计维度，例如“该需求涉及 Authority/Replication，需要考虑客户端和服务端观察”，不能包含未经需求确认的业务预期。

### 7.5 按 Unit 生成

每个 Unit 独立生成并保存：

- input context；
- prompt version；
- raw structured response；
- normalized GameTestCase；
- validation report；
- token/cost；
- attempt history。

normal LU 重点覆盖：

- 主路径；
- 等价类和边界；
- 非法输入和异常；
- 状态转换；
- 清理与可重复执行；
- 需求明确的跨平台差异。

ILU 重点覆盖：

- 前序输出是否被后序正确消费；
- 对象身份是否错位；
- 客户端/服务端状态是否一致；
- 中断、失败和恢复后的状态；
- 链路结束后的清理；
- 中间 checkpoint 和最终闭环 oracle。

## 8. 质量门禁与独立审查

### 8.1 第一层：Schema Gate

检查类型、必填字段、枚举、ID、引用和基本格式。失败不能进入 Reviewer。

### 8.2 第二层：Traceability Gate

每个用例必须满足：

- 至少一个 requirement ref；
- 每个预期结果至少一个 BLOCK/fact 来源；
- 数值、枚举、精确文案必须能在来源中找到；
- 禁止引用当前 Unit 之外的 primary BLOCK；
- ILU 可以引用 covered LU 的 evidence BLOCK，但必须围绕 handoff 生成。

### 8.3 第三层：Test Design Gate

确定性检查：

- 至少一个可执行步骤；
- 至少一个可判断的预期结果；
- 步骤编号和 checkpoint 有效；
- 前置条件不能与步骤结果循环依赖；
- cleanup 不能删除未创建资源；
- network case 必须声明 net mode、client count 和 authority expectation；
- performance case 必须有单位、采集窗口和阈值来源；
- 禁止 `验证功能正常`、`结果正确` 等空洞断言。

### 8.4 第四层：重复与覆盖 Gate

- 先用规范化步骤、oracle 和 requirement refs 做确定性指纹；
- 再使用语义相似度找候选重复；
- 删除或合并必须由 Reviewer 或人工确认；
- 生成 BLOCK × 风险类型 × Case 的覆盖矩阵；
- primary BLOCK 没有用例时为阻塞问题；
- support-only BLOCK 不要求单独用例。

### 8.5 Independent Reviewer

Reviewer 输入 Final Requirement、Unit 摘要、BLOCK 原文、覆盖矩阵和用例。输出只允许：

- `fact_drift`；
- `missing_coverage`；
- `duplicate`；
- `low_value`；
- `unexecutable_step`；
- `weak_oracle`；
- `environment_gap`；
- `automation_misclassification`。

Reviewer 的修改不能绕过二次确定性门禁。对于删除 P0/P1 用例、增加未出现的新事实、改变数值或精确文案，必须转人工审批。

## 9. Lyra 自动化路由

### 9.1 Router 不是纯 LLM 分类器

Router 的输入包括：

- GameTestCase；
- Lyra capability registry；
- CQTest method/source indexes；
- ReplayBridge action/state capabilities；
- ExecutionDriver registry；
- 当前目标平台和构建配置。

输出：

```json
{
  "case_id": "GTC-001",
  "decision": "cqtest|replay_bridge|gauntlet|performance|manual|blocked",
  "confidence": 0.92,
  "required_capabilities": [],
  "matched_evidence": [],
  "missing_capabilities": [],
  "required_environment": {},
  "reason": "",
  "human_confirmation_required": false
}
```

### 9.2 CQTest 条件

优先 CQTest 的条件：

- Arrange/Act/Assert 可以映射为公开且有证据的 API；
- oracle 可读取稳定状态；
- 不依赖无法构造的 `.uasset`、Blueprint 或人工视觉判断；
- 运行环境可以由 MinimalWorld、已知地图或已知 fixture 构造；
- 网络需求存在对应 CQTest fixture 或 packaged client/server runner。

### 9.3 ReplayBridge 条件

- 动作为当前语义动作目录支持的移动、视角、按键、交互或 Ability；
- 可以通过状态查询、checkpoint、日志窗口或已实现 oracle 验证；
- 场景可以可靠恢复地图、出生点、队伍、武器等初始状态。

### 9.4 Gauntlet / Performance 条件

- 需要完整 packaged build；
- 多客户端、Dedicated Server、长稳或启动流程；
- 需要性能采集窗口、服务器压力或跨进程协调；
- CQTest 本身不足以表达运行拓扑。

### 9.5 Manual / Blocked 条件

- `manual`：用例设计有效，但当前缺少可机器观察的 oracle；
- `blocked`：需求本身不完整，或自动化候选声明了必须能力但证据不存在；
- 不允许把 manual 自动改写成一个较弱、但不再验证原目标的自动化用例。

## 10. GameTestCase 到 Lyra TestSpec

新增 `TestSpecAdapter`，执行确定性字段映射：

| GameTestCase | Lyra TestSpec |
| --- | --- |
| title | test_name / target_behavior |
| preconditions | arrange |
| steps.action | act |
| steps.expected + oracles | assert |
| negative constraints | forbidden_behaviors |
| environment | execution_mode / notes / runner requirements |
| requirement refs | source_case_id / requirement_refs |
| required capabilities | source_dependencies |
| priority / risks | risk |

TestSpec 需要新增：

- `source_case_id`；
- `requirement_refs`；
- `environment`；
- `oracle_contracts`；
- `requested_platforms`；
- `recommended_runner`；
- `design_version`。

Adapter 不调用 LLM。映射后仍由 LyraTestAgent 重新检索相似测试和源码证据，生成人类可审查的 ImplementationPlan。

### 10.1 批量用例处理

一份 PRD 可以产生几十条用例，不能一次全部送入 C++ 生成。需要父子任务：

```text
design_job
  -> game_test_case GTC-001
      -> automation_task AT-001
  -> game_test_case GTC-002
      -> manual
  -> game_test_case GTC-003
      -> automation_task AT-002
```

每个 automation task 独立审批、生成、构建和运行，父任务汇总成功率、能力缺口和成本。

## 11. 任务状态机

```text
CREATED
NORMALIZING_REQUIREMENT
REQUIREMENT_REVIEWING
WAITING_REQUIREMENT_CONFIRMATION
FINALIZING_REQUIREMENT
BUILDING_BLOCKS
VALIDATING_BLOCKS
BUILDING_UNITS
VALIDATING_UNITS
GENERATING_CASES
VALIDATING_CASES
REVIEWING_CASES
ROUTING_AUTOMATION
WAITING_CASE_REVIEW
CASE_DESIGN_COMPLETED
AUTOMATION_TASKS_CREATED
COMPLETED
FAILED
CANCELLED
```

状态要求：

- 每次状态转换写 checkpoint 和 artifact；
- 每个 checkpoint 带 idempotency key；
- 后端重启后从最后一个完成节点恢复；
- Unit 级生成使用子任务，单个 Unit 失败不丢失其他成功结果；
- 用户取消父任务时停止创建新子任务，已进入真实 Build/Run 的任务按现有取消规则处理；
- 重试只重跑失败节点，不重跑已确认的 RequirementVersion、BLOCK 和 Unit plan。

## 12. 数据库设计

建议新增：

### 12.1 `requirement_documents`

保存原始输入、规范化内容、digest、附件和来源。

### 12.2 `requirement_versions`

保存每次人工确认后的不可变最终需求版本。

### 12.3 `requirement_facts`

保存事实、来源 span、人工确认来源和状态。

### 12.4 `requirement_blocks`

保存 BLOCK 范围、原文、digest、类型和验证状态。

### 12.5 `test_design_units`

统一保存 LU/ILU，JSON 字段保存 block refs、handoffs、flow outline 和风险标签。

### 12.6 `test_design_cases`

保存 GameTestCase 当前版本、审查状态、自动化决策和 source unit。

### 12.7 `test_design_case_revisions`

保存每次 Agent/人工修改前后的完整快照、diff、修改者和理由。

### 12.8 `test_design_jobs` 与 `test_design_checkpoints`

保存父任务、状态、GenerationPolicy、模型用量、错误和恢复点。可以复用当前 orchestrator task/checkpoint 的 CAS 思路，但不应继续把所有复杂对象塞进一个无索引 payload。

### 12.9 与现有表的关系

- `agent_orchestrator_tasks`：继续保存单个 Lyra 自动化实现任务；
- `agent_case_drafts`：继续保存已生成实现草稿；
- `test_cases`：只保存已配置或已验证可运行的执行用例；
- `test_design_cases`：保存完整的测试设计，包括 manual、partial 和自动化候选。

## 13. API 设计

```http
POST   /api/test-design/jobs
GET    /api/test-design/jobs
GET    /api/test-design/jobs/{job_id}
POST   /api/test-design/jobs/{job_id}/cancel

GET    /api/test-design/jobs/{job_id}/confirmations
POST   /api/test-design/jobs/{job_id}/confirmations

GET    /api/test-design/jobs/{job_id}/blocks
GET    /api/test-design/jobs/{job_id}/units
GET    /api/test-design/jobs/{job_id}/coverage

GET    /api/test-design/jobs/{job_id}/cases
PATCH  /api/test-design/cases/{case_id}
POST   /api/test-design/cases/batch-review
POST   /api/test-design/cases/{case_id}/regenerate
POST   /api/test-design/cases/{case_id}/route
POST   /api/test-design/cases/{case_id}/create-automation-task

GET    /api/test-design/jobs/{job_id}/artifacts
GET    /api/test-design/jobs/{job_id}/usage
```

创建任务示例：

```json
{
  "title": "Lyra 武器换弹需求",
  "content": "...",
  "target_platforms": ["windows_client", "android"],
  "generation_policy": {
    "strategy": "multi_agent",
    "max_concurrency": 3,
    "enable_independent_review": true,
    "token_budget": 200000
  }
}
```

## 14. 前端改造

新增“测试设计”页面，按阶段展示：

1. 需求输入：文本、文件、目标平台、生成策略；
2. AI 协作进度：展示节点和 Unit 子任务，不展示虚构的 Agent 聊天；
3. 人工确认：集中回答需求歧义；
4. BLOCK 浏览：左侧原文，右侧 BLOCK 范围、类型和引用；
5. LU/ILU 视图：普通单元列表和跨单元链路图；
6. 用例批量评审：按 Unit、优先级、平台、Runner、状态筛选；
7. 覆盖矩阵：BLOCK/LU/风险类型对应哪些用例；
8. 自动化候选：查看能力证据、缺口和推荐 Runner；
9. 一键创建 Lyra 自动化任务，但仍需逐条 TestSpec 审批；
10. 结果汇总：manual 数、候选数、构建通过数、运行通过数、能力缺口。

多 Agent 开关旁必须提示：

- 会增加模型调用、成本和耗时；
- 可能提高复杂需求的覆盖面；
- 不改变最终质量门禁；
- 不保证所有用例都能自动化。

## 15. 现有代码保留、改造和推翻范围

### 15.1 保留

- Lyra 符号索引和 freshness 检查；
- CQTest 方法索引、TestIR 和相似测试检索；
- RequirementContract、ImplementationPlan 和 API grounding；
- PatchGuard、Trace Review、编译、发现、运行和严格修复；
- 隔离 Git worktree；
- 当前执行 Driver、ReplayBridge、性能采集；
- 数据库 CAS/checkpoint、Worker、资源租约思想。

### 15.2 重构

- Agent API：增加 design job 与 automation child task 的关系；
- TestSpec：增加设计来源、环境和 oracle contract；
- 前端 Agent 页面：拆成测试设计评审和代码实现评审两层；
- 用例目录：区分 test design 与 executable catalog；
- LLM 配置：从单一配置扩展为按 stage 配置，并记录 prompt/model version。

### 15.3 推翻或停止扩展

- 从一段长需求直接生成一个 TestSpec 的唯一入口；保留为“快速单用例模式”，但不作为 PRD 主流程；
- 用 Markdown 表格作为 Agent 之间的数据协议；
- 只存最终结果、不存中间追溯和版本；
- 依靠 LLM 自报覆盖率或可运行性；
- 用 Agent 名称代替明确的状态节点和输入输出契约；
- 生成失败后整条流水线从头重跑；
- 自动把未真实执行的草稿标记为 ready。

## 16. 实施阶段

### Phase 0：契约和离线样例

目标：先证明 BLOCK/LU/ILU 和 GameTestCase 数据模型正确。

- 完成 Pydantic schema；
- 移植并重写 BLOCK/Unit 确定性 validator；
- 准备 10～20 份 Lyra 需求样例；
- 手工标注 BLOCK、LU、ILU、核心用例和禁止事实；
- 编写离线 parser/validator 测试；
- 不接 UI，不生成 C++。

验收：固定样例可以稳定得到完整 BLOCK 覆盖，LU/ILU 引用无结构错误，错误样例能失败关闭。

### Phase 1：标准模式生成闭环

- 文本需求输入；
- 需求审查和人工确认；
- BLOCK、LU、ILU；
- 单生成器逐 Unit 输出 GameTestCase；
- 确定性质量门禁；
- 批量评审 UI；
- 用例设计入库。

验收：从一份 Lyra PRD 生成可评审用例，所有预期都有追溯，后端重启后可恢复。

### Phase 2：自动化路由和 CQTest 打通

- 建立 AutomationRouter；
- 扩充 Lyra/Replay/Gauntlet capability registry；
- 完成 GameTestCase -> TestSpec adapter；
- 创建 automation child task；
- 接入现有 ImplementationPlan、PatchGuard、Build、Discovery、Run；
- 运行通过后晋升 catalog。

验收：至少打通以下真实样例：

1. MinimalWorld 组件/GameplayTag 用例；
2. Health/Damage 或 Weapon/Ammo CQTest；
3. 一个跨 LU 的拾取/装备/开火或伤害链路；
4. 一个 ReplayBridge 状态驱动用例；
5. 一个不能自动化且正确落为 manual/capability gap 的用例。

### Phase 3：多 Agent 可选模式

- 前端开关和 GenerationPolicy；
- Unit 级有限并发；
- Functional/Integration/Network/Performance 专业 Writer；
- 独立 Reviewer；
- 失败隔离、token budget、成本展示；
- 标准模式和多 Agent 模式 A/B 评测。

验收：多 Agent 模式不能降低事实准确率；在复杂需求数据集上，覆盖率或人工修改率至少有一个指标显著优于标准模式，否则不默认开启。

### Phase 4：多模态、增量和反馈闭环

- 图片/原型图输入；
- 需求版本 diff 与回归影响分析；
- 只重建受影响的 BLOCK/LU/ILU；
- Excel/JSON 导入导出；
- 人工修改、构建失败、运行失败反哺评测集；
- Jira/缺陷系统接入。

## 17. 测试与评测策略

### 17.1 确定性单元测试

- BLOCK 完整覆盖、重叠、漏行、越界；
- BLOCK ID 稳定重排；
- primary 唯一归属；
- support 引用；
- ILU 覆盖数量和 handoff；
- GameTestCase refs、step、oracle；
- ReviewAction 允许字段；
- TestSpec adapter；
- Router 规则；
- 状态恢复和幂等。

### 17.2 Golden Dataset

当前 `golden_requirements.json` 主要评估单条行为意图，不足以评估 PRD 到多用例生成。新增：

```text
evals/test_design/
  requirements/
  expected_blocks/
  expected_units/
  expected_coverage/
  forbidden_facts/
  automation_expectations/
```

每份样例至少标注：

- 必须出现的 LU；
- 必须出现/禁止出现的 ILU；
- 必须覆盖的 BLOCK；
- 禁止推断的事实；
- 至少一条关键用例的 oracle；
- 预期 Runner 或 manual 原因。

### 17.3 指标

- BLOCK line coverage：必须 100%；
- primary BLOCK case coverage：必须 100%；
- expectation trace coverage：必须 100%；
- unsupported fact rate：目标为 0；
- duplicate rate；
- reviewer action rate；
- human edit rate；
- automation eligible precision；
- TestSpec approval rate；
- patch generation pass rate；
- build pass rate；
- discovery pass rate；
- runtime pass rate；
- 单用例 token/cost 和总耗时。

不能只使用“模型认为覆盖完整”或“生成用例数量”作为质量指标。

## 18. 可运行成功标准

### 18.1 测试设计成功

只有同时满足以下条件才标记 `CASE_DESIGN_COMPLETED`：

- BLOCK validator 通过；
- LU/ILU validator 通过；
- GameTestCase schema/trace/design gate 通过；
- 所有 primary BLOCK 有覆盖；
- 独立 Reviewer 已运行或策略明确关闭；
- 人工完成批量评审；
- 用例版本和 artifacts 已持久化。

### 18.2 自动化生成成功

只有同时满足以下条件才标记 `AUTOMATION_GENERATED`：

- GameTestCase 已人工批准；
- Router 判定具备自动化路径；
- TestSpec 已人工批准；
- ImplementationPlan 没有未解决关键 gap；
- PatchGuard 和 trace gate 通过。

### 18.3 可运行用例成功

只有同时满足以下条件才可以晋升现有 `test_cases` catalog：

- 补丁在隔离 worktree 应用成功；
- 目标模块构建通过；
- Automation Test 能被发现；
- 真实执行明确通过；
- 没有 placeholder、空断言或弱化原需求；
- 目标平台覆盖满足审批要求；
- 保存构建、发现、执行日志和需求追溯；
- catalog 中的 run filter 与实际注册路径一致。

如果只生成 C++ 但没有执行，状态必须是 `COMPLETED_UNVERIFIED`，不能显示“可运行测试用例生成成功”。

## 19. 主要风险和应对

| 风险 | 应对 |
| --- | --- |
| 多 Agent 增加成本但不提高质量 | 默认关闭；使用同构契约做 A/B 评测后决定是否默认启用 |
| Reviewer 与 Generator 使用同一模型产生同类偏差 | 支持不同模型；优先使用确定性门禁；高风险修改交给人工 |
| 长 PRD 拆分错误导致系统性遗漏 | BLOCK 100% 覆盖；primary 唯一归属；孤立 BLOCK 阻塞；覆盖矩阵 |
| ILU 退化为单点用例重复 | 强制 handoff、两个以上 LU、中间状态和最终闭环 oracle |
| 源码事实污染产品需求 | 产品事实和实现证据双平面；源码只能影响 automation decision |
| 生成用例无法构造环境 | EnvironmentContract、Router、capability gap；禁止强行生成 C++ |
| 任务过多导致并发和模型限流 | Unit 子任务有限并发、预算、退避和可恢复 checkpoint |
| 需求修改导致旧追溯失效 | RequirementVersion 与 digest；按受影响 BLOCK 重建 |
| AGPL 许可证风险 | 不复制 QuAIA 实现；仅借鉴公开架构思想，必要时法务复核 |

## 20. 推荐的第一批开发任务

1. 定义并评审 RequirementVersion、BLOCK、LU、ILU、GameTestCase、AutomationDecision schema。
2. 将 Spec2Case 的 BLOCK 和 PRD Knowledge validator 思路重写为无框架依赖的纯函数。
3. 为 Lyra 武器、生命值、GameplayTag、背包、网络各准备至少两份需求样例。
4. 建立 `test_design_jobs`、`requirement_blocks`、`test_design_units`、`test_design_cases` 和 revision 表。
5. 实现标准模式的 BLOCK -> LU/ILU -> Case 离线流水线。
6. 实现事实追溯和覆盖矩阵，不先做多 Agent。
7. 实现批量评审 UI 和用例设计持久化。
8. 实现 AutomationRouter 与 TestSpecAdapter。
9. 打通一条真实 CQTest 构建、发现、运行、晋升 catalog 的端到端用例。
10. 在上述链路稳定后加入 Reviewer、多 Agent 开关和 Unit 并发。

## 21. 参考实现与源码定位

本方案基于当前工作区中的实际源码整理，后续开发应优先从以下位置提取思想和接口边界，不直接复制整套运行时：

| 参考内容 | 源码位置 | 采用方式 |
| --- | --- | --- |
| Spec2Case 需求文本流水线 | `spec2case-main/services/generation/langgraph_text_pipeline/graph.py` | 借鉴“清洗 -> 审查 -> 人工确认 -> 最终需求”的阶段划分 |
| Spec2Case 用例图 | `spec2case-main/services/generation/langgraph_pipeline/testcase_graph/graph.py` | 借鉴 BLOCK、知识结构、分 Unit 生成和合并的依赖关系 |
| BLOCK 生成与校验 | `spec2case-main/services/generation/prd_block_service.py` | 重写为平台内无框架依赖的确定性 validator |
| LU/Integration LU 生成与校验 | `spec2case-main/services/generation/prd_knowledge_service.py` | 扩展为本文定义的 LU、ILU 和 handoff 模型 |
| 结构化用例生成 | `spec2case-main/services/generation/structured_testcase_pipeline.py` | 只借鉴分单元上下文控制，输出改为版本化 `GameTestCase` |
| Lyra TestSpec | `LyraTestAgent/tools/testspec.py` | 继续作为自动化生成的强类型输入契约 |
| Lyra 实现计划 | `LyraTestAgent/tools/implementation_plan.py` | 继续承接源码证据、能力缺口和实现步骤 |
| 平台 Agent 编排 | `backend/app/services/agent/orchestrator.py` | 扩展任务类型和阶段，不建立第二套调度器 |

QuAIA 只作为角色分离和结构化协同的架构参考。实现时必须保持代码独立，并在任何代码复用前完成许可证评估。

## 22. 最终决策

目标架构不是“Spec2Case + QuAIA + LyraTestAgent 三套系统串联”，而是一套统一的平台状态机：

- 用 Spec2Case 的 BLOCK/LU 思想构建可追溯测试设计；
- 用强化后的 ILU 表达游戏中真正的跨模块、跨对象和跨网络状态链路；
- 用 QuAIA 式角色分离实现可选的专业生成、分类和独立审查；
- 用现有 LyraTestAgent 的证据规划和 Unreal 真实门禁完成自动化落地；
- 用当前平台的数据库、Worker、资源租约和执行 Driver 负责可靠运行。

第一优先级始终是跑通一条真实的“需求 -> 用例 -> TestSpec -> C++ -> Build -> Discovery -> Run”链路。多 Agent、图片输入、Jira、A2A 和更复杂的知识库都必须建立在这条链路已经可验证的基础上。
