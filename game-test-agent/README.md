# Game Test Agent

独立的、证据驱动的游戏测试调查服务。平台通过 RabbitMQ 发送
`game_test.anomaly.detected`，服务在一个数据库事务中保存 Inbox、调查、观察和
Workflow 启动意图。生产控制流由 Temporal 执行，报告和状态更新经 Outbox 回传平台。

## 本地启动

```powershell
pip install -r game-test-agent/requirements.lock
$env:AGENT_DATABASE_URL = "sqlite:///game-test-agent.db"
$env:AGENT_ALLOW_LOCAL_WORKFLOW = "true" # 仅本地开发回退
game-test-agent-api
game-test-agent-worker
```

生产必须配置 `AGENT_TEMPORAL_ADDRESS`、`AGENT_RABBITMQ_URL` 和独立 MySQL
`AGENT_DATABASE_URL`。通过 `PLATFORM_MCP_URL` 连接隔离的 Platform MCP Adapter；只有显式开发回退才让 Activity 直连 Integration API。本地工作流只做保守的证据归档报告，不调用模型、不猜测根因。
API 查询通过 `X-Tenant-ID` 和 `X-Project-ID` 强制项目隔离。

## 恢复语义

- 相同 `source/event_id` 和相同内容幂等；内容变化会拒绝。
- 启动/Signal/报告发布均先持久化 Outbox，再由 Worker 重试。
- Temporal Workflow ID 固定为 `investigation/<investigation_id>`。
- 报告不可变、按 revision 查询；完成仅表示调查交付完成。
- 未经真实执行的复现、修复、验证字段始终为 `false`。

## 已实现调查闭环

- Plan–Act–Observe–Evaluate–Replan 最多按全案预算运行；轮次、模型调用/token、工具读取、真实复测、设备分钟、并行分析者和墙钟截止均由代码准入。
- Crash、Performance、Memory、Test Failure 专家仅作为 Investigator 的只读工具；所有真实动作仍经过主控制层预留预算和平台二次校验。
- facts、evidence、relations、hypotheses、plans、reasoning cache、capability snapshots 与 audit events 均持久化；报告发布前执行引用和结论等级校验。
- Workflow 每 8 轮可 Continue-As-New，使用兼容 patch 标记；CI 会启动 Temporal 测试服务器执行并回放真实 history。
- Rabbit intake 使用 quorum queue、手动 ACK、非法消息 DLQ、数据库故障断连退避；三类 Agent outbox 使用可接管租约和有限重试。
- `packs/generic.json`、`packs/unreal.json` 是经过版本和状态校验的数据包；历史案例只有人工审核后才可按 tenant/project/engine ACL 检索。

`evals/run_offline.py` 是不调用模型的最低安全评测门禁。生产 HA 和真实机房故障演练不属于本仓库自动完成范围。
