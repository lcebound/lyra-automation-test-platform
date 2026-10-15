from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from LyraTestAgent.tools.ue_build import assess_build_scope, run_unreal_build


class UeBuildTests(unittest.TestCase):
    def test_build_scope_distinguishes_unrelated_full_build_failure(self) -> None:
        result = assess_build_scope(
            {"executed": True, "passed": True},
            {
                "executed": True,
                "passed": False,
                "stdout": "Module.Other.cpp.obj : error LNK2019: unresolved external symbol",
                "stderr": "",
            },
            "Plugins/Tests/Generated/MyGenerated.cpp",
            "ShooterTestsRuntime",
        )
        self.assertEqual(result["scope"], "baseline_or_unrelated_module")
        self.assertTrue(result["target_module_passed"])

    def test_build_scope_attributes_generated_file_error(self) -> None:
        result = assess_build_scope(
            {"executed": True, "passed": False, "stdout": "MyGenerated.cpp(10): error C2065"},
            {"executed": True, "passed": False, "stdout": "MyGenerated.cpp(10): error C2065"},
            "Plugins/Tests/Generated/MyGenerated.cpp",
            "ShooterTestsRuntime",
        )
        self.assertEqual(result["scope"], "generated_target")
        self.assertTrue(result["generated_file_in_error"])

    def test_build_uses_utf8_replacement_and_handles_empty_streams(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "build_bat": "Build.bat",
                        "project_path": "Sample.uproject",
                        "default_target": "Editor",
                        "default_platform": "Win64",
                        "default_configuration": "Development",
                    }
                ),
                encoding="utf-8",
            )
            with patch("LyraTestAgent.tools.ue_build.subprocess.run") as mocked:
                mocked.return_value = subprocess.CompletedProcess([], 0, stdout=None, stderr=None)
                result = run_unreal_build(config, execute=True)
        self.assertTrue(result["passed"])
        self.assertEqual(result["stdout"], "")
        self.assertEqual(mocked.call_args.kwargs["encoding"], "utf-8")
        self.assertEqual(mocked.call_args.kwargs["errors"], "replace")

    def test_isolated_runtime_uses_staged_baseline_after_target_module_build(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "Binaries" / "Win64" / "UnrealEditor-Project.dll"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"baseline")
            config = root / "config.json"
            config.write_text(json.dumps({
                "build_bat": "Build.bat", "project_path": str(root / "Sample.uproject"),
                "project_root": str(root), "execution_editor_baseline": {
                    "engine_build_id": "build-1", "bytes": 8,
                    "files": [{"path": "Binaries/Win64/UnrealEditor-Project.dll"}],
                },
            }), encoding="utf-8")
            (root / ".lyra_target_module_build.json").write_text(json.dumps({"module": "Sample", "project_root": str(root)}), encoding="utf-8")
            with patch("LyraTestAgent.tools.ue_build.subprocess.run") as mocked:
                result = run_unreal_build(config, execute=True)
            mocked.assert_not_called()
            self.assertTrue(result["passed"])
            self.assertFalse(result["executed"])
            self.assertEqual(result["status"], "staged_editor_baseline")
            scope = assess_build_scope({"passed": True, "executed": True}, result, "Generated.cpp", "Sample")
            self.assertEqual(scope["scope"], "target_module_plus_staged_baseline")
            self.assertFalse(scope["full_build_executed"])
            self.assertFalse(scope["full_build_passed"])
            self.assertTrue(scope["staged_baseline_passed"])

    def test_staged_baseline_requires_successful_target_module_build(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "Binaries" / "Win64" / "UnrealEditor-Project.dll"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"baseline")
            config = root / "config.json"
            config.write_text(json.dumps({
                "build_bat": "Build.bat", "project_path": str(root / "Sample.uproject"),
                "project_root": str(root),
                "execution_source_project_root": str(root / "original"),
                "execution_editor_baseline": {"files": [{"path": "Binaries/Win64/UnrealEditor-Project.dll"}]},
            }), encoding="utf-8")
            with patch("LyraTestAgent.tools.ue_build.subprocess.run") as mocked:
                result = run_unreal_build(config, execute=True)
            mocked.assert_not_called()
            self.assertIn("-NoEngineChanges", result["command"])
            self.assertFalse(result["passed"])
            self.assertEqual(result["status"], "baseline_not_ready")

    def test_explicit_full_target_is_not_substituted_with_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "config.json"
            config.write_text(json.dumps({
                "build_bat": "Build.bat", "project_path": str(root / "Sample.uproject"),
                "project_root": str(root), "execution_source_project_root": str(root / "source"),
                "execution_editor_baseline": {"files": [{"path": "missing.dll"}]},
            }), encoding="utf-8")
            with patch("LyraTestAgent.tools.ue_build.subprocess.run") as mocked:
                mocked.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
                result = run_unreal_build(config, target="LyraEditor", execute=True)
            mocked.assert_called_once()
            self.assertTrue(result["executed"])
            self.assertIn("-NoEngineChanges", result["command"])


if __name__ == "__main__":
    unittest.main()
