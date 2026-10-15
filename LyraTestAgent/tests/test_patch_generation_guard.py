from __future__ import annotations

import unittest

from LyraTestAgent.tools.cqtest_generator import _new_file_patch
from LyraTestAgent.tools.patch_guard import patch_guard


class PatchGenerationGuardTests(unittest.TestCase):
    def test_plugin_build_dependency_fix_requires_explicit_flag(self) -> None:
        path = "Plugins/LyraTestAgent/Source/LyraTestAgent/LyraTestAgent.Build.cs"
        patch = "\n".join([
            f"diff --git a/{path} b/{path}",
            f"--- a/{path}", f"+++ b/{path}",
            "@@ -1 +1,2 @@", " old line", '+ AddDependency("AIModule");',
        ])
        self.assertEqual(patch_guard(patch)["status"], "fail")
        approved = patch_guard(patch, dependency_fix=True)
        self.assertEqual(approved["status"], "pass")
        self.assertEqual(approved["build_cs_edits"], [path])

    def test_new_file_patch_contains_content_hunk(self) -> None:
        patch = _new_file_patch(
            "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp",
            "#include \"CQTest.h\"\n\n#if WITH_AUTOMATION_TESTS\n#endif",
        )

        self.assertIn("@@ -0,0 +1,4 @@", patch)
        self.assertIn("+#include \"CQTest.h\"", patch)
        self.assertEqual(patch_guard(patch)["status"], "pass")

    def test_guard_rejects_new_file_without_content_hunk(self) -> None:
        patch = "\n".join(
            [
                "diff --git a/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Empty.cpp b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Empty.cpp",
                "new file mode 100644",
                "index 0000000..1111111",
                "--- /dev/null",
                "+++ b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Empty.cpp",
                "",
            ]
        )

        result = patch_guard(patch)

        self.assertEqual(result["status"], "fail")
        self.assertIn(
            "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Empty.cpp",
            result["new_files_without_hunks"],
        )
        self.assertIn("New file diff has no content hunk.", result["errors"])

    def test_guard_rejects_deleted_file_diff(self) -> None:
        patch = "\n".join(
            [
                "diff --git a/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp",
                "deleted file mode 100644",
                "index 1111111..0000000",
                "--- a/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp",
                "+++ /dev/null",
                "@@ -1 +0,0 @@",
                "-#include \"CQTest.h\"",
            ]
        )

        result = patch_guard(patch)

        self.assertEqual(result["status"], "fail")
        self.assertIn(
            "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp",
            result["deleted_files"],
        )
        self.assertIn("Diff deletes files.", result["errors"])

    def test_guard_rejects_placeholder_assertions(self) -> None:
        patch = _new_file_patch(
            "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp",
            "\n".join(
                [
                    '#include "CQTest.h"',
                    "#if WITH_AUTOMATION_TESTS",
                    "TEST_CLASS_WITH_FLAGS(FSample, \"Project.CQTest.ShooterTests.Generated\", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)",
                    "{",
                    "\tTEST_METHOD(B_Test_Sample)",
                    "\t{",
                    "\t\tASSERT_THAT(IsTrue(false)); // 待实现：真实断言",
                    "\t}",
                    "};",
                    "#endif",
                ]
            ),
        )

        result = patch_guard(patch)

        self.assertEqual(result["status"], "fail")
        self.assertTrue(result["placeholder_assertions"])
        self.assertIn("Generated C++ contains placeholder or intentionally failing assertions.", result["errors"])


if __name__ == "__main__":
    unittest.main()
