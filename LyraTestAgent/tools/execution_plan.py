from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ExecutionPlan:
    mode: str
    required_runner: str
    can_run_with_editor_cmd: bool
    reason: str
    evidence: list[str]
    steps: list[dict[str, object]]

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "required_runner": self.required_runner,
            "can_run_with_editor_cmd": self.can_run_with_editor_cmd,
            "reason": self.reason,
            "evidence": self.evidence,
            "steps": self.steps,
        }


def infer_execution_plan(
    patch_text: str = "",
    similar_tests: list[dict[str, Any]] | None = None,
) -> ExecutionPlan:
    text = _strip_cpp_comments(_added_text_from_patch(patch_text))
    evidence: list[str] = []
    haystack_parts: list[str] = []

    for test in similar_tests or []:
        haystack_parts.append(str(test.get("name") or ""))
        haystack_parts.append(str(test.get("summary") or ""))
        implementation = test.get("implementation")
        if isinstance(implementation, dict):
            haystack_parts.append(str(implementation.get("file") or ""))
            haystack_parts.append(str(implementation.get("run_filter") or ""))
            haystack_parts.append(str(implementation.get("class") or ""))

    reference_haystack = " ".join(haystack_parts).lower()
    test_context = cqtest_context(patch_text)
    network_namespace = bool(test_context and ".network" in test_context[0].lower())
    client_context = "eautomationtestflags::clientcontext" in text.lower()
    if client_context:
        evidence.append("CQTest uses EAutomationTestFlags::ClientContext")
    network_requested = network_namespace or any(
        keyword in reference_haystack
        for keyword in ("network", "client_server", "dedicated_server", "packaged", "multiclient", "multi_client")
    ) or bool(re.search(r"\b(?:UNetDriver|NM_Client|NM_DedicatedServer|GetNetMode|ServerConnection|RemoteClient)\b", text))
    if network_requested:
        evidence.append("Similar implementation or generated test indicates network/client-server execution")

    if client_context and network_requested:
        steps = _client_server_steps(patch_text, similar_tests or [])
        return ExecutionPlan(
            mode="client_server",
            required_runner="packaged_client_server",
            can_run_with_editor_cmd=False,
            reason=(
                "This CQTest is registered for a client context and depends on a server/client session. "
                "A single UnrealEditor-Cmd process can discover it, but is not a valid full execution environment."
            ),
            evidence=evidence,
            steps=steps,
        )

    if client_context:
        return ExecutionPlan(
            mode="game",
            required_runner="game_cmd",
            can_run_with_editor_cmd=True,
            reason="The test needs a game client context, with no multiplayer requirement in its evidence.",
            evidence=evidence,
            steps=[{
                "name": "run_game_automation",
                "runner": "game_cmd",
                "automation_name": cqtest_automation_name("", patch_text),
            }],
        )

    if "eautomationtestflags::editorcontext" in text.lower():
        evidence.append("CQTest uses EAutomationTestFlags::EditorContext")
        return ExecutionPlan(
            mode="editor",
            required_runner="editor_cmd",
            can_run_with_editor_cmd=True,
            reason="The test is marked as an editor automation test.",
            evidence=evidence,
            steps=[
                {
                    "name": "run_editor_automation",
                    "runner": "editor_cmd",
                    "automation_name": cqtest_automation_name("", patch_text),
                }
            ],
        )

    return ExecutionPlan(
        mode="game",
        required_runner="game_cmd",
        can_run_with_editor_cmd=True,
        reason="No multi-process execution requirement was detected.",
        evidence=evidence,
        steps=[
            {
                "name": "run_game_automation",
                "runner": "game_cmd",
                "automation_name": cqtest_automation_name("", patch_text),
            }
        ],
    )


def cqtest_automation_name(test_name: str, patch_text: str = "") -> str:
    context = cqtest_context(patch_text)
    if not context:
        return test_name
    test_dir, class_name, method_name = context
    return f"{test_dir}.{class_name}.{method_name}"


def _client_server_steps(patch_text: str, similar_tests: list[dict[str, Any]]) -> list[dict[str, object]]:
    reference = _best_platform_reference(similar_tests)
    automation_name = cqtest_automation_name(str(reference.get("automation_path") or ""), patch_text)
    map_name = str(reference.get("map_name") or "")
    tags = {str(item).lower() for item in reference.get("tags", []) or []}
    run_filter = str(reference.get("run_filter") or reference.get("automation_path") or "").lower()
    target_platforms = [str(item) for item in reference.get("target_platforms", []) or []]
    client_count = _required_client_count(tags, run_filter)

    steps: list[dict[str, object]] = [
        {
            "name": "prepare_packaged_build",
            "runner": "packaged_client_server",
            "target_platforms": target_platforms,
            "map_name": map_name,
            "source": "platform_test_case",
        },
        {
            "name": "start_dedicated_server",
            "runner": "packaged_client_server",
            "map_name": map_name,
            "wait_for": "server_ready",
        },
        {
            "name": "start_clients",
            "runner": "packaged_client_server",
            "client_count": client_count,
            "wait_for": "clients_connected",
        },
        {
            "name": "run_cqtest_filter",
            "runner": "packaged_client_server",
            "automation_name": automation_name,
            "dispatch_to": "client",
        },
        {
            "name": "collect_logs_and_result",
            "runner": "packaged_client_server",
            "sources": ["server_log", "client_logs", "automation_report"],
        },
    ]
    return steps


def _best_platform_reference(similar_tests: list[dict[str, Any]]) -> dict[str, Any]:
    for test in similar_tests:
        if test.get("source") == "platform_test_case" and test.get("implementation"):
            return test
    for test in similar_tests:
        if test.get("source") == "platform_test_case":
            return test
    return {}


def _required_client_count(tags: set[str], run_filter: str) -> int:
    if "performance" in tags or "server_load" in tags or "random_walk" in tags or "multi" in run_filter:
        return 4
    if "damage" in tags or "remoteclient" in run_filter or "fire" in run_filter:
        return 2
    return 1


def cqtest_context(patch_text: str) -> tuple[str, str, str] | None:
    if not patch_text:
        return None
    text = _strip_cpp_comments(_added_text_from_patch(patch_text))
    class_match = re.search(
        r"TEST_CLASS(?:_WITH_BASE)?(?:_AND_FLAGS|_WITH_FLAGS)?\s*\(\s*"
        r"([A-Za-z_][A-Za-z0-9_]*)\s*,\s*\"([^\"]+)\"\s*,",
        text,
        re.M,
    )
    method_match = re.search(r"\bTEST_METHOD\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", text, re.M)
    if not class_match or not method_match:
        return None
    return class_match.group(2), class_match.group(1), method_match.group(1)


def added_text_from_patch(patch_text: str) -> str:
    return _added_text_from_patch(patch_text)


def strip_cpp_comments(text: str) -> str:
    return _strip_cpp_comments(text)


def _added_text_from_patch(patch_text: str) -> str:
    lines: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++") or line.startswith("+diff "):
            continue
        if line.startswith("+"):
            lines.append(line[1:])
    return "\n".join(lines)


def _strip_cpp_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//.*", "", text)
