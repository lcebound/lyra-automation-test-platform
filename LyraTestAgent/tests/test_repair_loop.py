from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from LyraTestAgent.run_mvp import _run_repair_if_requested


PATCH = """diff --git a/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp
new file mode 100644
--- /dev/null
+++ b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp
@@ -0,0 +1,2 @@
+#include "CQTest.h"
+UFoo* Foo; UBar* Bar;
"""


class RepairLoopTests(unittest.TestCase):
    def test_repair_loop_rebuilds_until_pass_or_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            patch_path = root / "sample.patch"
            patch_path.write_text(PATCH, encoding="utf-8")
            symbols = root / "symbols.jsonl"
            symbols.write_text(
                "\n".join(
                    [
                        json.dumps({"symbol": "UFoo", "header": "Source/LyraGame/Foo.h"}),
                        json.dumps({"symbol": "UBar", "header": "Source/LyraGame/Bar.h"}),
                    ]
                ),
                encoding="utf-8",
            )
            cqtests = root / "cqtests.jsonl"
            cqtests.write_text("", encoding="utf-8")
            args = SimpleNamespace(
                repair_log=None,
                repair_on_failure=True,
                max_repair_rounds=3,
                execute_test=False,
            )
            executions: list[int] = []

            def rerun(patch: str, attempt: int):
                executions.append(attempt)
                if attempt == 1:
                    return {
                        "build": {
                            "executed": True,
                            "passed": False,
                            "stdout": "Sample.cpp(1): error C2065: 'UBar': undeclared identifier",
                            "stderr": "",
                        },
                        "test": {"executed": False, "passed": None},
                    }
                return {"build": {"executed": True, "passed": True}, "test": {"executed": False, "passed": None}}

            result = _run_repair_if_requested(
                args=args,
                patch_text=PATCH,
                patch_path=patch_path,
                build={
                    "executed": True,
                    "passed": False,
                    "stdout": "fatal error C1083: Cannot open include file: 'Foo.h': No such file",
                    "stderr": "",
                },
                test={"executed": False, "passed": None},
                symbols_index=symbols,
                cqtest_index=cqtests,
                rerun_patch=rerun,
            )

        self.assertEqual(result["repair_count"], 2)
        self.assertEqual(executions, [1, 2])
        self.assertIn('#include "Foo.h"', result["patch_text"])
        self.assertIn('#include "Bar.h"', result["patch_text"])
        self.assertTrue(result["rounds"][-1]["passed"])


if __name__ == "__main__":
    unittest.main()
