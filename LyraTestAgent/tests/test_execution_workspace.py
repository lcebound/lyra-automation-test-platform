from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from LyraTestAgent.tools.execution_workspace import ExecutionWorkspaceError, prepare_execution_workspace, remove_execution_workspace
from LyraTestAgent.tools.editor_baseline import EditorBaselineError, verify_editor_baseline
from LyraTestAgent.tools.patch_applier import PatchApplyError, apply_new_file_patch


PATCH = """diff --git a/Source/Tests/Generated.cpp b/Source/Tests/Generated.cpp
new file mode 100644
--- /dev/null
+++ b/Source/Tests/Generated.cpp
@@ -0,0 +1,1 @@
+int Generated = 1;
"""


class ExecutionWorkspaceTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows directory junction semantics")
    def test_source_junction_is_flattened_without_writing_through_external_input(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            repo = base / "repo"
            alias = repo / "Plugins/Alias"
            alias.mkdir(parents=True)
            (repo / "Sample.uproject").write_text("{}", encoding="utf8")
            (alias / "Api.h").write_text("old", encoding="utf8")
            self._git(repo, "init")
            self._git(repo, "add", ".")
            self._git(repo, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-m", "base")
            external = base / "external"
            self.assertTrue(alias.resolve().is_relative_to(base))
            self.assertTrue(external.resolve().is_relative_to(base))
            alias.rename(external)
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(external)], capture_output=True)
            self.assertEqual(result.returncode, 0)
            (external / "Api.h").write_text("current", encoding="utf8")
            config = base / "config.json"
            config.write_text(json.dumps({"project_root": str(repo), "project_path": str(repo / "Sample.uproject")}), encoding="utf8")
            workspace = prepare_execution_workspace(config, PATCH, base / "runs")
            try:
                copied = workspace.project_root / "Plugins/Alias/Api.h"
                self.assertTrue(copied.resolve().is_relative_to(workspace.project_root))
                self.assertEqual(copied.read_text(encoding="utf8"), "current")
                copied.write_text("isolated build input", encoding="utf8")
                self.assertEqual((external / "Api.h").read_text(encoding="utf8"), "current")
                entry = next(item for item in workspace.source_snapshot["files"] if item["path"] == "Plugins/Alias/Api.h")
                self.assertEqual(Path(entry["resolved_source"]), external / "Api.h")
            finally:
                remove_execution_workspace(workspace)

    def test_snapshot_preserves_current_inputs_without_editing_original_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "repo"
            repo.mkdir()
            self._git(repo, "init")
            (repo / "Source").mkdir()
            (repo / "Sample.uproject").write_text("{}", encoding="utf8")
            (repo / "Source/Public.h").write_text("old", encoding="utf8")
            (repo / "Source/Deleted.h").write_text("delete", encoding="utf8")
            self._git(repo, "add", ".")
            self._git(repo, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-m", "base")
            (repo / "Source/Public.h").write_text("current exported API", encoding="utf8")
            (repo / "Source/Deleted.h").unlink()
            (repo / "Source/Untracked.cpp").write_text("current source dependency", encoding="utf8")
            (repo / "Saved").mkdir()
            (repo / "Saved/Unrelated.cpp").write_text("not an input", encoding="utf8")
            before = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"])
            config = base / "config.json"
            config.write_text(json.dumps({"project_root": str(repo), "project_path": str(repo / "Sample.uproject")}), encoding="utf8")
            workspace = prepare_execution_workspace(config, PATCH, base / "runs")
            try:
                self.assertEqual((workspace.project_root / "Source/Public.h").read_bytes(), (repo / "Source/Public.h").read_bytes())
                self.assertTrue((workspace.project_root / "Source/Untracked.cpp").is_file())
                self.assertFalse((workspace.project_root / "Source/Deleted.h").exists())
                self.assertFalse((workspace.project_root / "Saved/Unrelated.cpp").exists())
                entries = {item["path"]: item for item in workspace.source_snapshot["files"]}
                self.assertTrue(entries["Source/Deleted.h"]["deleted"])
                self.assertEqual(len(entries["Source/Public.h"]["sha256"]), 64)
                self.assertEqual(before, subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"]))
            finally:
                remove_execution_workspace(workspace)

    def test_target_info_cache_requires_matching_rules_and_complete_target_set(self) -> None:
        from LyraTestAgent.tools.editor_baseline import stage_target_info_cache
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp); source = base/'source'; target = base/'target'
            for root in (source,target):
                (root/'Source').mkdir(parents=True)
                (root/'Source'/'Sample.Target.cs').write_text('class SampleTarget {}', encoding='utf8')
            (source/'Intermediate').mkdir()
            (source/'Intermediate'/'TargetInfo.json').write_text(json.dumps({'Targets':[{'Name':'Sample','Path':'../Source/Sample.Target.cs','Type':'Editor'}]}), encoding='utf8')
            self.assertTrue(stage_target_info_cache(source,target)['staged'])
            (target/'Intermediate'/'TargetInfo.json').unlink()
            (target/'Source'/'Sample.Target.cs').write_text('different rules', encoding='utf8')
            self.assertEqual(stage_target_info_cache(source,target)['reason'],'target_rules_differ')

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

    def test_preflight_rejects_insufficient_disk_before_worktree_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "repo"
            repo.mkdir()
            self._git(repo, "init")
            (repo / "Sample.uproject").write_bytes(b"project")
            self._git(repo, "add", "Sample.uproject")
            self._git(repo, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-m", "fixture")
            config = base / "config.json"
            config.write_text(json.dumps({"project_root": str(repo), "project_path": str(repo / "Sample.uproject"), "execution_disk_reserve_gib": 1}), encoding="utf-8")
            with patch("LyraTestAgent.tools.execution_workspace.shutil.disk_usage", return_value=SimpleNamespace(free=100)):
                with self.assertRaisesRegex(ExecutionWorkspaceError, "Insufficient disk"):
                    prepare_execution_workspace(config, PATCH, base / "runs", run_id="low-space")
            self.assertFalse((base / "runs" / "low-space").exists())

    def test_stages_matching_editor_baseline_without_debug_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "repo"
            repo.mkdir()
            self._git(repo, "init")
            (repo / "Sample.uproject").write_text("{}", encoding="utf-8")
            plugin = repo / "Plugins" / "Sample"
            plugin.mkdir(parents=True)
            (plugin / "Sample.uplugin").write_text("{}", encoding="utf-8")
            self._git(repo, "add", "Sample.uproject", "Plugins/Sample/Sample.uplugin")
            self._git(repo, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-m", "fixture")
            engine = base / "engine"
            engine_binary = engine / "Engine" / "Binaries" / "Win64"
            engine_binary.mkdir(parents=True)
            (engine_binary / "UnrealEditor.modules").write_text(json.dumps({"BuildId": "same", "Modules": {"Engine": "UnrealEditor-Engine.dll"}}), encoding="utf-8")
            for binary in (repo / "Binaries" / "Win64", plugin / "Binaries" / "Win64"):
                binary.mkdir(parents=True)
                name = "UnrealEditor-Sample.dll" if binary.parent.parent == plugin else "UnrealEditor-Project.dll"
                (binary / name).write_bytes(b"binary")
                (binary / "UnrealEditor.modules").write_text(json.dumps({"BuildId": "same", "Modules": {"Sample": name}}), encoding="utf-8")
                (binary / "UnrealEditor-Sample.pdb").write_bytes(b"debug symbols")
            config = base / "config.json"
            config.write_text(json.dumps({"project_root": str(repo), "project_path": str(repo / "Sample.uproject"), "ue_root": str(engine), "execution_reuse_editor_baseline": True}), encoding="utf-8")
            workspace = prepare_execution_workspace(config, PATCH, base / "runs", run_id="baseline")
            try:
                self.assertEqual(len(workspace.baseline["files"]), 4)
                self.assertTrue(verify_editor_baseline(workspace.project_root, workspace.baseline))
                self.assertFalse((workspace.project_root / "Binaries/Win64/UnrealEditor-Sample.pdb").exists())
                self.assertFalse((workspace.project_root / "Plugins/Sample/Binaries/Win64/UnrealEditor-Sample.pdb").exists())
                self.assertEqual(workspace.disk_preflight["tracked_files"], 2)
                isolated = json.loads(workspace.config_path.read_text(encoding="utf-8"))
                self.assertEqual(isolated["execution_editor_baseline"]["engine_build_id"], "same")
                self.assertEqual(isolated["default_target"], "UnrealEditor")
            finally:
                remove_execution_workspace(workspace)

    def test_rejects_editor_binary_with_different_engine_build_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "repo"
            repo.mkdir()
            self._git(repo, "init")
            (repo / "Sample.uproject").write_text("{}", encoding="utf-8")
            self._git(repo, "add", "Sample.uproject")
            self._git(repo, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-m", "fixture")
            binary = repo / "Binaries" / "Win64"
            binary.mkdir(parents=True)
            (binary / "UnrealEditor-Project.dll").write_bytes(b"binary")
            (binary / "UnrealEditor.modules").write_text(json.dumps({"BuildId": "old", "Modules": {"Project": "UnrealEditor-Project.dll"}}), encoding="utf-8")
            engine_binary = base / "engine" / "Engine" / "Binaries" / "Win64"
            engine_binary.mkdir(parents=True)
            (engine_binary / "UnrealEditor.modules").write_text(json.dumps({"BuildId": "new", "Modules": {"Engine": "UnrealEditor-Engine.dll"}}), encoding="utf-8")
            config = base / "config.json"
            config.write_text(json.dumps({"project_root": str(repo), "project_path": str(repo / "Sample.uproject"), "ue_root": str(base / "engine"), "execution_reuse_editor_baseline": True}), encoding="utf-8")
            with self.assertRaisesRegex(EditorBaselineError, "BuildId mismatch"):
                prepare_execution_workspace(config, PATCH, base / "runs", run_id="mismatch")
            self.assertFalse((base / "runs" / "mismatch").exists())

    @staticmethod
    def _git(repo: Path, *args: str) -> None:
        completed = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise AssertionError(completed.stderr or completed.stdout)


if __name__ == "__main__":
    unittest.main()
