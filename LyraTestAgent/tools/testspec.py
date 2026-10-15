from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


TestType = Literal["CQTest", "AutomationTest"]
ExecutionMode = Literal["编辑器自动化", "Gauntlet", "Android 自动化", "Editor Automation", "Android Automation"]


@dataclass
class TestSpec:
    test_name: str
    test_type: TestType = "CQTest"
    target_module: str = "LyraGameTests"
    target_behavior: str = ""
    arrange: list[str] = field(default_factory=list)
    act: list[str] = field(default_factory=list)
    assert_: list[str] = field(default_factory=list)
    source_dependencies: list[str] = field(default_factory=list)
    execution_mode: ExecutionMode = "编辑器自动化"
    risk: list[str] = field(default_factory=list)
    similar_tests: list[str] = field(default_factory=list)
    related_sources: list[str] = field(default_factory=list)
    estimated_modified_files: list[str] = field(default_factory=list)
    notes: str = ""
    forbidden_behaviors: list[str] = field(default_factory=list)
    source_case_id: str = ""
    requirement_refs: list[dict[str, Any]] = field(default_factory=list)
    environment: dict[str, Any] = field(default_factory=dict)
    oracle_contracts: list[dict[str, Any]] = field(default_factory=list)
    design_contracts: list[dict[str, Any]] = field(default_factory=list)
    requested_platforms: list[str] = field(default_factory=list)
    recommended_runner: str = ""
    design_version: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "test_name": self.test_name,
            "test_type": self.test_type,
            "target_module": self.target_module,
            "target_behavior": self.target_behavior,
            "arrange": self.arrange,
            "act": self.act,
            "assert": self.assert_,
            "source_dependencies": self.source_dependencies,
            "execution_mode": self.execution_mode,
            "risk": self.risk,
            "similar_tests": self.similar_tests,
            "related_sources": self.related_sources,
            "related_source_files": self.related_sources,
            "estimated_modified_files": self.estimated_modified_files,
            "notes": self.notes,
            "forbidden_behaviors": self.forbidden_behaviors,
            "source_case_id": self.source_case_id,
            "requirement_refs": self.requirement_refs,
            "environment": self.environment,
            "oracle_contracts": self.oracle_contracts,
            "design_contracts": self.design_contracts,
            "requested_platforms": self.requested_platforms,
            "recommended_runner": self.recommended_runner,
            "design_version": self.design_version,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "TestSpec":
        return cls(
            test_name=str(value.get("test_name") or "Lyra.Generated.Test"),
            test_type=str(value.get("test_type") or "CQTest"),  # type: ignore[arg-type]
            target_module=str(value.get("target_module") or "LyraGameTests"),
            target_behavior=str(value.get("target_behavior") or ""),
            arrange=_string_list(value.get("arrange")),
            act=_string_list(value.get("act")),
            assert_=_string_list(value.get("assert")),
            source_dependencies=_string_list(value.get("source_dependencies")),
            execution_mode=str(value.get("execution_mode") or "编辑器自动化"),  # type: ignore[arg-type]
            risk=_string_list(value.get("risk")),
            similar_tests=_string_list(value.get("similar_tests")),
            related_sources=_string_list(value.get("related_source_files") or value.get("related_sources")),
            estimated_modified_files=_string_list(value.get("estimated_modified_files")),
            notes=str(value.get("notes") or ""),
            forbidden_behaviors=_string_list(value.get("forbidden_behaviors")),
            source_case_id=str(value.get("source_case_id") or ""),
            requirement_refs=_dict_list(value.get("requirement_refs")),
            environment=dict(value.get("environment") or {}) if isinstance(value.get("environment"), dict) else {},
            oracle_contracts=_dict_list(value.get("oracle_contracts")),
            design_contracts=_dict_list(value.get("design_contracts")),
            requested_platforms=_string_list(value.get("requested_platforms")),
            recommended_runner=str(value.get("recommended_runner") or ""),
            design_version=int(value.get("design_version") or 0),
        )


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _dict_list(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]
