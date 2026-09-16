# 独立游戏测试 Agent 实施状态

日期：2026-09-16

配套设计：[`独立游戏测试Agent-当前平台改造设计.md`](独立游戏测试Agent-当前平台改造设计.md) 与 [`独立游戏测试Agent-架构与实现详细设计.md`](独立游戏测试Agent-架构与实现详细设计.md)。本文件记录实现结果，不改变原设计稿的历史状态。

## 已完成

- 平台 Integration API、专用身份/scopes、MCP Adapter、能力/测试/目标发现、`case:` / `suite:` / `pipeline:` 统一提交、查询、动作对账、取消、证据和比较。
- 用例直提交通用 run、映射、幂等命令和 execution job 同事务；Automation/CI 通过同事务 durable dispatcher 接入，返回 accepted 状态并使用稳定动作身份恢复。
- 标准化执行状态/测试判定/发现/环境快照；artifact ID、受控读取、SHA-256、可用性、保留 hold 和迟到证据事件。
- 业务终态快照、确定性规则、租约 trigger jobs、Outbox/Inbox、Rabbit 双向事件、报告 revision 投影、来源链和 Agent 子运行防循环。
- CI 父运行聚合子用例异常，避免父子重复开案；execution job 重试耗尽可形成基础设施候选。
- 独立 Agent API、MySQL 持久化、Temporal Workflow、启动/信号/报告 outbox、租约接管、确认丢失恢复、DLQ 和有限重试告警指标。
- 多轮 Plan–Act–Observe–Evaluate–Replan、四类只读专家、确定性报告评估、Continue-As-New、兼容 patch 和 history replay 测试。
- 全案预算：轮次、真实复测、工具读取、模型调用、token、并行分析者、墙钟和设备分钟；多维预算在产生外部副作用前原子预留。
- facts/evidence/relations/hypotheses/plans/reasoning/capabilities/audit 不可变账本；推理步骤缓存和未知副作用对账。
- 通用与 Unreal reviewed knowledge packs、tenant/project/engine 隔离的人工审核案例库，以及固定证据包离线评测。
- 前端人工发起、追加输入、取消、重新调查和报告投影；Compose 开发拓扑和生产运行手册。

## 自动验证

- 平台后端：446 tests passed，2 skipped，coverage 67%。
- Agent：14 tests passed；本地 MySQL/Rabbit lanes 无服务时跳过。
- Temporal：真实测试服务器完成 Workflow 执行与 history replay。
- 离线评测：固定安全样例全部通过。
- CI 额外启动 MySQL 8.4 与 RabbitMQ 3.13，执行数据库和死信集成测试。

## 明确排除

- 生产 RabbitMQ/Temporal/MySQL 的多故障域 HA 部署。
- 真实机房断电、跨故障域网络隔离、灾备切换等演练。
- Unity 或第二家真实执行平台；当前公共契约可扩展，但不能把未接入平台宣称为已支持。
- 自动修改游戏代码、自动提交修复或开放高风险故障注入。

这些排除项不影响本地/CI 的业务闭环实现，但在实际生产验收前仍需由目标环境负责人完成容量、权限、凭据、备份恢复和故障演练。
