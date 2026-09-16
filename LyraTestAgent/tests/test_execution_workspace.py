from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.execution_workspace import prepare_execution_workspace, remove_execution_workspace
from LyraTestAgent.tools.patch_applier import PatchApplyError, apply_new_file_patch


PATCH = """diff --git a/Source/Tests/Generated.cpp b/Source/Tests/Generated.cpp
new file mode 100644
--- /dev/null
+++ b/Source/Tests/Generated.cpp
@@ -0,0 +1,1 @@
+int Generated = 1;
"""


class ExecutionWorkspaceTests(unittest.TestCase):
    def test_patch_applier_creates_new_file_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            applied = apply_new_file_patch(PATCH, root)
            self.assertEqual(applied, ["Source/Tests/Generated.cpp"])
            self.assertEqual((root / applied[0]).read_text(encoding="utf-8"), "int Generated = 1;\n")
            with self.assertRaises(PatchApplyError):
                apply_new_file_patch(PATCH, root)

    def test_execution_workspace_uses_detached_worktree_and_applies_patch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "repo"
            repo.mkdir()
            self._git(repo, "init")
            self._git(repo, "config", "user.email", "lyra-test@example.invalid")
            self._git(repo, "config", "user.name", "Lyra Test")
            (repo / "Sample.uproject").write_text("{}", encoding="utf-8")
            self._git(repo, "add", "Sample.uproject")
            self._git(repo, "commit", "-m", "fixture")
            config = base / "config.json"
            config.write_text(
                json.dumps({"project_root": str(repo), "project_path": str(repo / "Sample.uproject")}),
                encoding="utf-8",
            )

            workspace = prepare_execution_workspace(config, PATCH, base / "runs", run_id="run-1")
            try:
                self.assertNotEqual(workspace.project_root, repo)
                self.assertTrue((workspace.project_root / "Source/Tests/Generated.cpp").exists())
                isolated = json.loads(workspace.config_path.read_text(encoding="utf-8"))
                self.assertEqual(Path(isolated["project_root"]), workspace.project_root)
                self.assertEqual(Path(isolated["project_path"]), workspace.project_root / "Sample.uproject")
                self.assertFalse((repo / "Source/Tests/Generated.cpp").exists())
                manifest = json.loads(workspace.manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(manifest["status"], "prepared")
                self.assertEqual(manifest["applied_files"], ["Source/Tests/Generated.cpp"])
            finally:
                remove_execution_workspace(workspace)

    @staticmethod
    def _git(repo: Path, *args: str) -> None:
        completed = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise AssertionError(completed.stderr or completed.stdout)


if __name__ == "__main__":
    unittest.main()
