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


if __name__ == "__main__":
    unittest.main()
