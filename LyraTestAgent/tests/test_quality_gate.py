from __future__ import annotations

import unittest

from LyraTestAgent.run_mvp import _quality_gate
from LyraTestAgent.tools.cqtest_generator import _new_file_patch
from LyraTestAgent.tools.testspec import TestSpec


class QualityGateTests(unittest.TestCase):
    def test_assertions_outside_selected_test_method_are_not_counted(self) -> None:
        cpp = """#include "CQTest.h"
// LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
// LYRA_TRACE ACT-1 phase=act semantics=jump
// LYRA_TRACE ASSERT-1 phase=assert semantics=jump
TEST_CLASS_WITH_FLAGS(FSample, "Project.CQTest", Flags)
{
    void Helper() { ASSERT_THAT(IsTrue(true)); ASSERT_THAT(IsTrue(true)); }
    TEST_METHOD(B_Test_Run) { ASSERT_THAT(IsTrue(Jump())); }
};
"""
        patch = _new_file_patch(
            "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp",
            cpp,
        )
        spec = TestSpec(
            test_name="Sample",
            arrange=["准备"],
            act=["跳跃"],
            assert_=["成功跳跃"],
            similar_tests=["ref"],
            related_sources=["Source/Test.cpp"],
        )
        quality = _quality_gate(spec, patch, {"coverage": 1.0})
        self.assertEqual(quality["assertion_count"], 1)
        self.assertEqual(quality["requirement_coverage"], 1.0)


if __name__ == "__main__":
    unittest.main()
