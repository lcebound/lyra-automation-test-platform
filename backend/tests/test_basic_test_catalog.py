from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from app.services.adb import AdbService, AndroidDevice
from app.services.catalog import TestCaseRunCreate as CaseRunCreate
from app.services.catalog import TestCatalogService as CatalogService


class BasicTestCatalogTests(unittest.TestCase):
    def test_recorded_android_case_rejects_demo_device_before_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            adb_service = AdbService(allow_demo=True)
            catalog = CatalogService(adb_service, db_path=Path(temp_dir) / "catalog.db")
            recorded_case = catalog.create_recorded_case(
                "Recorded Android case",
                str(Path(temp_dir) / "recording.json"),
                "/Game/TestMap",
                "",
            )
            demo_device = AndroidDevice(
                id="demo-device-001",
                model="Demo",
                android_version="14",
                state="device",
                source="demo",
            )

            with (
                patch.object(adb_service, "list_devices", return_value=[demo_device]),
                self.assertRaisesRegex(ValueError, "online real ADB device"),
            ):
                catalog.run_case(
                    recorded_case["id"],
                    CaseRunCreate(
                        device_id="demo-device-001",
                        target_platform="android",
                    ),
                )

            self.assertEqual(catalog.list_runs()["total"], 0)

    def test_minimal_world_cqtests_are_visible_and_runnable_from_the_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")

            categories = {category["id"]: category for category in catalog.list_categories()}
            cases = catalog.list_cases(category_id="basic")

            self.assertEqual(categories["basic"]["name"], "基础测试")
            self.assertEqual(len(cases), 8)
            self.assertTrue(all(case["framework"] == "cqtest" for case in cases))
            self.assertTrue(all(case["target_platforms"] == ["windows"] for case in cases))
            self.assertTrue(all(case["map_name"] == "" for case in cases))
            self.assertTrue(all(case["execution_mode"] == "minimal_world" for case in cases))
            self.assertTrue(all(case["supports_performance_capture"] is False for case in cases))
            self.assertTrue(all(case["requires_game_map"] is False for case in cases))
            self.assertTrue(all(case["requires_device"] is False for case in cases))
            for case in cases:
                configs = catalog.list_execution_configs(case["id"])
                self.assertIsNotNone(configs)
                self.assertEqual(len(configs), 1)
                self.assertEqual(configs[0]["target_platform"], "windows")
                self.assertEqual(configs[0]["suite_id"], "automation_platform_minimal_cqtest")
                self.assertEqual(configs[0]["map_name"], "")
                self.assertIsNone(configs[0]["client_count"])
                self.assertFalse(configs[0]["profile_server"])

    def test_packaged_gameplay_cqtests_use_map_and_gauntlet_suite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            expected_ids = {
                "lyra.cqtest.gameplay.map_ready",
                "lyra.cqtest.gameplay.empty_magazine",
                "lyra.cqtest.gameplay.manual_reload",
                "lyra.cqtest.gameplay.weapon_spawner_refresh",
            }

            cases = {
                case["id"]: case
                for case in catalog.list_cases(category_id="functional")
                if case["id"] in expected_ids
            }

            self.assertEqual(set(cases), expected_ids)
            self.assertEqual(cases["lyra.cqtest.gameplay.map_ready"]["map_name"], "/ShooterTests/Maps/L_ShooterTest_Basic")
            self.assertEqual(cases["lyra.cqtest.gameplay.empty_magazine"]["map_name"], "/ShooterTests/Maps/L_ShooterTest_FireWeapon")
            self.assertEqual(cases["lyra.cqtest.gameplay.manual_reload"]["map_name"], "/ShooterTests/Maps/L_ShooterTest_FireWeapon")
            self.assertEqual(
                cases["lyra.cqtest.gameplay.empty_magazine"]["name"],
                "Lyra CQTest - 空弹匣触发自动换弹并恢复开火",
            )
            self.assertEqual(
                cases["lyra.cqtest.gameplay.empty_magazine"]["automation_path"],
                "Project.CQTest.ShooterTests.Generated.GameplayBasics."
                "FLyraPackagedGameplayBasics.EmptyMagazine_FireTriggersAutoReloadAndRestoresFire",
            )
            self.assertEqual(cases["lyra.cqtest.gameplay.weapon_spawner_refresh"]["map_name"], "/ShooterTests/Maps/L_ShooterTest_FireWeapon")
            self.assertTrue(all(case["requires_game_map"] is True for case in cases.values()))
            self.assertTrue(all(case["execution_mode"] != "minimal_world" for case in cases.values()))
            self.assertTrue(all(set(case["target_platforms"]) == {"windows", "android"} for case in cases.values()))
            self.assertTrue(
                all(
                    config["suite_id"] == "automation_platform_cqtest"
                    for case in cases.values()
                    for config in case["execution_configs"]
                )
            )

    def test_thrown_grenade_network_case_is_visible_and_uses_two_clients(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")

            test_case = catalog.get_case("lyra.cqtest.agent_generated_thrown_grenade_enemy_only")

            self.assertIsNotNone(test_case)
            self.assertEqual(test_case["name"], "Lyra CQTest - 投掷物伤害端到端验证")
            self.assertEqual(test_case["category_id"], "network")
            self.assertEqual(test_case["target_platforms"], ["windows_server"])
            self.assertEqual(test_case["map_name"], "/ShooterTests/Maps/L_ShooterTest_Basic")
            self.assertEqual(
                test_case["automation_path"],
                "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest."
                "B_Test_AgentGeneratedThrownGrenade_DamagesEnemyOnly",
            )
            self.assertEqual(len(test_case["execution_configs"]), 1)
            self.assertEqual(test_case["execution_configs"][0]["client_count"], 2)
            self.assertEqual(test_case["execution_configs"][0]["suite_id"], "automation_platform_cqtest")


if __name__ == "__main__":
    unittest.main()
