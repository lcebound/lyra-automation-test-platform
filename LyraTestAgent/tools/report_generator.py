from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def generate_report(payload: dict[str, object], output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    report_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = output_dir / f"lyra_test_agent_report_{report_id}.md"
    path.write_text(render_report(payload), encoding="utf-8")
    return path


def render_report(payload: dict[str, object]) -> str:
    return "\n".join(
        [
            "# LyraTestAgent 报告",
            "",
            "## 摘要",
            *_summary_lines(payload),
            "",
            "## 任务",
            str(payload.get("task", "")),
            "",
            "## 测试规格",
            "```json",
            json.dumps(payload.get("testspec", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 检索依据",
            "```json",
            json.dumps(payload.get("grounding", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 实现规格与需求追踪",
            "```json",
            json.dumps(payload.get("implementation_plan", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 执行结果",
            "```json",
            json.dumps(payload.get("execution", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 日志诊断",
            "```json",
            json.dumps(payload.get("diagnosis", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 自动修复",
            "```json",
            json.dumps(payload.get("repair", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 人工审查",
            "```json",
            json.dumps(payload.get("human_review", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 安全检查",
            "```json",
            json.dumps(payload.get("safety", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 质量评估",
            "```json",
            json.dumps(payload.get("quality", {}), ensure_ascii=False, indent=2),
            "```",
            "",
            "## 产物",
            "```json",
            json.dumps(payload.get("artifacts", {}), ensure_ascii=False, indent=2),
            "```",
            "",
        ]
    )


def _summary_lines(payload: dict[str, object]) -> list[str]:
    execution = payload.get("execution")
    if not isinstance(execution, dict):
        return ["- 执行：暂无信息"]

    build = execution.get("build")
    test = execution.get("test")
    lines: list[str] = []
    task_status = payload.get("status")
    if task_status:
        lines.append(f"- 任务状态：{_task_status_text(str(task_status))}")
    verification = execution.get("verification")
    if isinstance(verification, dict):
        lines.append(f"- 验证等级：{verification.get('level', '未知')}")
        unverified = verification.get("unverified_platforms")
        if isinstance(unverified, list) and unverified:
            lines.append(f"- 未验证平台：{'、'.join(str(item) for item in unverified)}")
    if isinstance(build, dict):
        lines.append(f"- 编译：{_status_text(build)}")
    target_build = execution.get("target_module_build")
    if isinstance(target_build, dict):
        lines.append(f"- 目标模块编译：{_status_text(target_build)}")
    build_scope = execution.get("build_scope")
    if isinstance(build_scope, dict) and build_scope.get("scope"):
        lines.append(f"- 构建范围与结果：{build_scope.get('scope')}")
    if isinstance(test, dict):
        lines.append(f"- 测试：{_status_text(test)}")
        runner = test.get("required_runner")
        if isinstance(runner, dict):
            lines.append(f"- 执行器：{runner.get('runner', '未知')} / {_status_text(runner)}")
            summary = runner.get("run_summary")
            if isinstance(summary, dict):
                roles = summary.get("roles_started")
                if isinstance(roles, list) and roles:
                    lines.append(f"- 已启动角色数：{len(roles)}")
                elif summary.get("launch_failed"):
                    lines.append("- 执行器启动：构建产物发现后启动失败")
                elif summary.get("test_ready"):
                    lines.append("- 执行器启动：测试已就绪，但角色没有启动")
                artifact_dir = summary.get("artifact_dir")
                if artifact_dir:
                    lines.append(f"- 运行产物：{artifact_dir}")
                errors = summary.get("errors")
                if isinstance(errors, list) and errors:
                    lines.append(f"- 首个错误：{errors[0]}")
    quality = payload.get("quality")
    if isinstance(quality, dict) and quality.get("requirement_coverage") is not None:
        lines.append(f"- 需求—代码覆盖率：{quality.get('requirement_coverage')}")
    return lines or ["- 执行：未运行"]


def _task_status_text(status: str) -> str:
    return {
        "COMPLETED": "已完成真实运行验证",
        "COMPLETED_UNVERIFIED": "已生成，尚未完成真实运行验证",
        "FAILED": "验证失败",
        "completed": "已完成真实运行验证",
        "completed_unverified": "已生成，尚未完成真实运行验证",
        "failed": "验证失败",
    }.get(status, status)


def _status_text(value: dict[str, object]) -> str:
    status = value.get("status")
    if status:
        return {
            "passed": "通过",
            "failed": "失败",
            "planned": "已计划",
            "requires_runner": "需要专用执行器",
            "completed": "已完成",
            "running": "运行中",
        }.get(str(status), str(status))
    if value.get("executed") is False:
        return "已计划"
    if value.get("passed") is True:
        return "通过"
    if value.get("passed") is False:
        return "失败"
    return "未知"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload", required=True)
    parser.add_argument("--output-dir", default="LyraTestAgent/generated/reports")
    args = parser.parse_args()
    payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    print(generate_report(payload, Path(args.output_dir)))


if __name__ == "__main__":
    main()
