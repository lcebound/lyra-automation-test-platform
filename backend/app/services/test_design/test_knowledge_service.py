from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from app.services.test_design.schemas import TestKnowledgeContext, TestKnowledgeEvidence


PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from LyraTestAgent.tools.test_retriever import retrieve_similar_tests  # noqa: E402


class TestKnowledgeService:
    """Retrieve compact TestIR patterns without promoting them to product facts."""

    def __init__(
        self,
        *,
        case_index_path: Path | None = None,
        method_index_path: Path | None = None,
    ) -> None:
        self.case_index_path = (
            case_index_path or PROJECT_ROOT / "LyraTestAgent" / "indexes" / "platform_test_cases.jsonl"
        )
        self.method_index_path = (
            method_index_path or PROJECT_ROOT / "LyraTestAgent" / "indexes" / "cqtest_methods.jsonl"
        )

    def retrieve(self, requirement_text: str, *, limit: int = 5) -> TestKnowledgeContext:
        warnings: list[str] = []
        if not self.case_index_path.exists() or not self.method_index_path.exists():
            return TestKnowledgeContext(
                query=requirement_text,
                warnings=["历史测试索引不存在；本次只使用需求语义推导。"],
            )
        try:
            matches = retrieve_similar_tests(
                requirement_text,
                self.case_index_path,
                limit=limit,
                method_index_path=self.method_index_path,
            )
            retrieval_fallbacks = {
                (
                    str((match.get("retrieval") or {}).get("mode") or ""),
                    str((match.get("retrieval") or {}).get("fallback_reason") or ""),
                )
                for match in matches
                if (match.get("retrieval") or {}).get("fallback_reason")
            }
            warnings.extend(f"历史测试检索已降级（{mode}）：{reason}" for mode, reason in sorted(retrieval_fallbacks))
            method_by_id = {
                str(item.get("id")): item for item in self._read_jsonl(self.method_index_path) if item.get("id")
            }
            evidence = self._build_evidence(matches, method_by_id)
            if not evidence:
                warnings.append("没有达到置信度门槛的历史 TestIR；不会据此阻塞需求。")
            return TestKnowledgeContext(query=requirement_text, evidence=evidence, warnings=warnings)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return TestKnowledgeContext(
                query=requirement_text,
                warnings=[f"历史测试知识检索失败，已降级为需求语义推导：{exc}"],
            )

    def _build_evidence(
        self,
        matches: list[dict[str, object]],
        method_by_id: dict[str, dict[str, object]],
    ) -> list[TestKnowledgeEvidence]:
        values: list[TestKnowledgeEvidence] = []
        seen: set[str] = set()
        for match in matches:
            retrieval = match.get("retrieval") if isinstance(match.get("retrieval"), dict) else {}
            implementation = match.get("implementation") if isinstance(match.get("implementation"), dict) else {}
            method_id = str(retrieval.get("method_index_id") or implementation.get("method_index_id") or "")
            method = method_by_id.get(method_id, {})
            if not method:
                continue
            stable_id = str(method.get("id") or method_id)
            if not stable_id or stable_id in seen:
                continue
            seen.add(stable_id)
            test_ir = method.get("test_ir") if isinstance(method.get("test_ir"), dict) else {}
            setup_ir = test_ir.get("setup") if isinstance(test_ir.get("setup"), dict) else {}
            method_ir = test_ir.get("method") if isinstance(test_ir.get("method"), dict) else {}
            setup_calls = self._useful_calls(setup_ir.get("calls") or [])
            action_calls = self._useful_calls(method_ir.get("calls") or [])
            values.append(
                TestKnowledgeEvidence(
                    evidence_id=f"TK-{len(values) + 1:03d}",
                    source_case_id=str(match.get("id") or stable_id),
                    source_name=str(method.get("name") or match.get("name") or ""),
                    source_file=str(method.get("file") or implementation.get("file") or ""),
                    run_filter=str(method.get("run_filter") or implementation.get("run_filter") or ""),
                    confidence=float(retrieval.get("confidence") or 0.0),
                    semantic_terms=[str(item) for item in method.get("semantic_terms") or []],
                    setup_patterns=setup_calls[:12],
                    action_patterns=action_calls[:12],
                    oracle_patterns=self._oracle_patterns(str(method.get("body") or "")),
                    map_name=str(match.get("map_name") or ""),
                    target_platforms=[str(item) for item in match.get("target_platforms") or []],
                    authority="test_ir",
                )
            )
        return values

    @staticmethod
    def _useful_calls(calls: list[object]) -> list[str]:
        infrastructure = {
            "BEFORE_EACH",
            "TEST_METHOD",
            "Then",
            "Do",
            "Until",
            "StartWhen",
            "ASSERT_THAT",
            "IsTrue",
            "IsFalse",
            "IsNotNull",
            "FromSeconds",
            "TEXT",
        }
        values = list(dict.fromkeys(str(call) for call in calls if str(call) not in infrastructure))
        values.sort(
            key=lambda value: bool(
                re.search(r"weapon|ammo|magazine|fire|input|ready|inventory|health", value, re.IGNORECASE)
            ),
            reverse=True,
        )
        return values

    @staticmethod
    def _oracle_patterns(body: str) -> list[str]:
        patterns: list[str] = []
        comparison = re.compile(r"[A-Za-z_][A-Za-z0-9_:]*(?:\([^\n;]*?\))?\s+(?:<=|>=|<|>|==|!=)\s+[A-Za-z0-9_:().]+")
        for line in body.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if "ASSERT_" in stripped:
                patterns.append(stripped[:240])
                continue
            patterns.extend(match.group(0)[:240] for match in comparison.finditer(stripped))
        unique = list(dict.fromkeys(patterns))
        unique.sort(
            key=lambda value: (
                bool(re.search(r"ammo|magazine|health|inventory|count|state|location", value, re.IGNORECASE)),
                any(operator in value for operator in (" < ", " > ", " == ", " != ", " <= ", " >= ")),
            ),
            reverse=True,
        )
        return unique[:12]

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, object]]:
        values: list[dict[str, object]] = []
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip():
                item = json.loads(line)
                if isinstance(item, dict):
                    values.append(item)
        return values
