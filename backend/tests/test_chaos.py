from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from typing import get_args

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.chaos import create_chaos_router
from app.services.chaos import (
    ChaosCaseConfig,
    ChaosCaseGenerateRequest,
    ChaosFaultChainStep,
    compile_chaos_plan,
    generate_chaos_case,
    get_chaos_fault_catalog,
)


def sample_case() -> dict:
    return {
        "schema_version": 1,
        "case_id": "android_packet_loss_recovery",
        "name": "Android packet loss recovery",
        "map_name": "/ShooterMaps/Maps/L_Expanse",
        "seed": 42,
        "warmup_seconds": 5,
        "cooldown_seconds": 5,
        "topology": {
            "roles": [
                {"role_id": "server", "kind": "dedicated_server"},
                {
                    "role_id": "client_a",
                    "kind": "android_client",
                    "device_id": "android-001",
                },
                {"role_id": "client_b", "kind": "windows_client"},
            ],
            "links": [
                {
                    "link_id": "client_a_server",
                    "source_role_id": "client_a",
                    "target_role_id": "server",
                },
                {
                    "link_id": "client_b_server",
                    "source_role_id": "client_b",
                    "target_role_id": "server",
                },
            ],
        },
        "actions": [
            {
                "action_id": "fire",
                "role_id": "client_a",
                "at_seconds": 7,
                "action": "fire_for_seconds",
                "parameters": {"duration_seconds": 3},
            }
        ],
        "faults": [
            {
                "fault_id": "loss",
                "type": "packet_loss",
                "link_id": "client_a_server",
                "direction": "bidirectional",
                "start_seconds": 8,
                "start_jitter_seconds": 0.5,
                "duration_seconds": 15,
                "parameters": {"packet_loss_percent": 10},
            }
        ],
        "assertions": [
            {
                "assertion_id": "server_alive",
                "phase": "during_fault",
                "observer_role_id": "server",
                "metric": "process_alive",
                "operator": "equals",
                "expected": True,
            },
            {
                "assertion_id": "client_converged",
                "phase": "recovery",
                "observer_role_id": "server",
                "subject_role_id": "client_a",
                "metric": "replicated_state_converged",
                "operator": "equals",
                "expected": True,
                "within_seconds": 5,
            },
        ],
    }


class ChaosPlanTests(unittest.TestCase):
    def test_fault_catalog_matches_chain_schema_and_safety_contract(self):
        catalog = get_chaos_fault_catalog()
        definitions = {item["type"]: item for item in catalog["fault_types"]}
        declared_types = set(get_args(ChaosFaultChainStep.model_fields["type"].annotation))

        self.assertEqual(catalog["schema_version"], 1)
        self.assertEqual(set(definitions), declared_types)
        grouped_types = {
            fault_type
            for group in catalog["groups"]
            for fault_type in group["types"]
        }
        self.assertEqual(grouped_types, declared_types)
        self.assertEqual(len(grouped_types), sum(len(group["types"]) for group in catalog["groups"]))
        self.assertEqual(definitions["bandwidth_limit"]["provider"], "UDP Fault Gateway")
        self.assertEqual(definitions["bandwidth_limit"]["minimum"], 8)
        self.assertEqual(definitions["disk_io"]["maximum"], 16)
        self.assertIn("dedicated_server", definitions["disk_io"]["supported_role_kinds"])
        self.assertEqual(definitions["memory_churn"]["unit"], "MB/frame")
        self.assertEqual(definitions["memory_churn"]["patterns"], ["sustained", "burst"])
        self.assertEqual(definitions["forced_gc"]["maximum"], 5)
        self.assertEqual(definitions["forced_gc"]["evidence"][-2], "operation_count")
        self.assertTrue(definitions["synchronous_asset_load"]["must_be_first"])
        self.assertEqual(definitions["game_thread_hitch"]["maximum"], 500)
        self.assertEqual(definitions["world_time_dilation"]["step"], 0.05)
        self.assertNotIn("dedicated_server", definitions["gpu"]["supported_role_kinds"])
        self.assertEqual(catalog["runtime_verification"]["mode"], "per_role_handshake")

    def test_fault_catalog_api_exposes_frontend_contract(self):
        app = FastAPI()
        app.include_router(create_chaos_router())

        response = TestClient(app).get("/api/chaos/fault-catalog")

        self.assertEqual(response.status_code, 200, response.text)
        definitions = {item["type"]: item for item in response.json()["fault_types"]}
        self.assertEqual(definitions["packet_loss"]["field"], "packet_loss_percent")
        self.assertEqual(definitions["memory_retention"]["patterns"][-1], "ramp")

    def test_example_compiles_to_reproducible_plan(self):
        example_path = Path(__file__).resolve().parents[2] / "examples" / "chaos_network_case.json"
        config = ChaosCaseConfig.model_validate_json(example_path.read_text(encoding="utf-8"))

        first = compile_chaos_plan(config)
        second = compile_chaos_plan(config)

        self.assertEqual(first.model_dump(), second.model_dump())
        self.assertEqual(len(first.digest), 64)
        self.assertGreater(first.total_duration_seconds, first.faults[0].planned_start_seconds)

    def test_canonical_plan_is_independent_of_input_list_order(self):
        original = sample_case()
        reordered = copy.deepcopy(original)
        reordered["topology"]["roles"].reverse()
        reordered["topology"]["links"].reverse()
        reordered["assertions"].reverse()

        first = compile_chaos_plan(ChaosCaseConfig.model_validate(original))
        second = compile_chaos_plan(ChaosCaseConfig.model_validate(reordered))

        self.assertEqual(first.digest, second.digest)
        self.assertEqual(first.model_dump(), second.model_dump())

    def test_different_seed_changes_jittered_schedule(self):
        first_payload = sample_case()
        second_payload = copy.deepcopy(first_payload)
        second_payload["seed"] = 43

        first = compile_chaos_plan(ChaosCaseConfig.model_validate(first_payload))
        second = compile_chaos_plan(ChaosCaseConfig.model_validate(second_payload))

        self.assertNotEqual(
            first.faults[0].planned_start_seconds,
            second.faults[0].planned_start_seconds,
        )
        self.assertNotEqual(first.digest, second.digest)

    def test_client_requires_explicit_server_link(self):
        payload = sample_case()
        payload["topology"]["links"] = [payload["topology"]["links"][0]]

        with self.assertRaisesRegex(ValidationError, "client_b requires an explicit game link"):
            ChaosCaseConfig.model_validate(payload)

    def test_fault_cannot_overlap_warmup_due_to_jitter(self):
        payload = sample_case()
        payload["faults"][0]["start_seconds"] = 5
        payload["faults"][0]["start_jitter_seconds"] = 1

        with self.assertRaisesRegex(ValidationError, "may start before warmup completes"):
            ChaosCaseConfig.model_validate(payload)

    def test_fault_requires_type_specific_parameter(self):
        payload = sample_case()
        payload["faults"][0]["parameters"] = {}

        with self.assertRaisesRegex(ValidationError, "packet_loss_percent"):
            ChaosCaseConfig.model_validate(payload)

    def test_recovery_assertion_is_required(self):
        payload = sample_case()
        payload["assertions"] = [payload["assertions"][0], copy.deepcopy(payload["assertions"][0])]
        payload["assertions"][1]["assertion_id"] = "server_still_alive"

        with self.assertRaisesRegex(ValidationError, "requires at least one recovery assertion"):
            ChaosCaseConfig.model_validate(payload)

    def test_preview_api_returns_compiled_plan(self):
        app = FastAPI()
        app.include_router(create_chaos_router())
        response = TestClient(app).post("/api/chaos/plans/preview", json=sample_case())

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["valid"])
        self.assertEqual(body["plan"]["case_id"], "android_packet_loss_recovery")
        self.assertEqual(body["plan"]["faults"][0]["type"], "packet_loss")

    def test_preview_api_rejects_unknown_fault_link(self):
        payload = sample_case()
        payload["faults"][0]["link_id"] = "missing_link"
        app = FastAPI()
        app.include_router(create_chaos_router())

        response = TestClient(app).post("/api/chaos/plans/preview", json=payload)

        self.assertEqual(response.status_code, 422)
        self.assertIn("references unknown link", json.dumps(response.json()))

    def test_generate_api_builds_editable_dual_client_case(self):
        app = FastAPI()
        app.include_router(create_chaos_router())

        response = TestClient(app).post(
            "/api/chaos/cases/generate",
            json={
                "scenario": "disconnect_recovery",
                "topology": "dual_client",
                "android_device_id": "pixel-001",
                "seed": 9,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(len(body["case"]["faults"]), 2)
        self.assertEqual(len(body["case"]["actions"]), 2)
        self.assertEqual(body["case"]["topology"]["roles"][1]["device_id"], "pixel-001")
        self.assertEqual(len(body["plan"]["digest"]), 64)

    def test_assertion_template_catalog_describes_supported_business_profiles(self):
        app = FastAPI()
        app.include_router(create_chaos_router())

        response = TestClient(app).get("/api/chaos/assertion-templates")

        self.assertEqual(response.status_code, 200)
        profiles = {item["id"]: item for item in response.json()["profiles"]}
        self.assertIn("player.weapon_equipped", profiles["combat"]["metrics"])
        self.assertIn("diagnostics.critical_log_count", profiles["resource"]["metrics"])

    def test_combat_profile_adds_continuous_business_assertions_and_stable_recovery(self):
        case = generate_chaos_case(ChaosCaseGenerateRequest(
            topology="windows",
            business_profile="combat",
            fault_chain=[{
                "type": "packet_loss",
                "packet_loss_percent": 20,
                "duration_seconds": 4,
                "recovery_seconds": 6,
            }],
        ))

        weapon_assertions = [
            item for item in case.assertions if item.metric == "player.weapon_equipped"
        ]
        self.assertCountEqual(
            [item.phase for item in weapon_assertions],
            ["steady_state", "during_fault", "recovery"],
        )
        recovery = next(item for item in weapon_assertions if item.phase == "recovery")
        self.assertEqual(recovery.stable_for_seconds, 2)
        ready = next(
            item for item in case.assertions
            if item.phase == "recovery" and item.metric == "player.ready"
        )
        self.assertEqual(ready.stable_for_seconds, 2)

    def test_performance_fault_gets_business_assertions_with_a_valid_fault_reference(self):
        case = generate_chaos_case(ChaosCaseGenerateRequest(
            topology="windows",
            business_profile="resource",
            fault_chain=[{
                "type": "memory_retention",
                "target_role_id": "windows_client",
                "intensity": 64,
                "duration_seconds": 4,
                "recovery_seconds": 5,
            }],
        ))

        start = next(item for item in case.actions if item.action == "start_performance_fault")
        fault_id = start.parameters["fault"]["id"]
        related = [item for item in case.assertions if item.fault_id == fault_id]
        self.assertCountEqual([item.phase for item in related], ["during_fault", "during_fault", "recovery", "recovery"])
        self.assertTrue(any(item.metric == "diagnostics.critical_log_count" for item in related))

    def test_recording_backed_case_uses_network_environment_and_starts_replay(self):
        request = ChaosCaseGenerateRequest(
            topology="windows",
            recording_id="recording-1",
            fault_duration_seconds=3,
        )
        case = generate_chaos_case(
            request,
            {
                "chaos_description": {
                    "map_name": "/Game/RecordedMap",
                    "movement": {
                        "action_count": 1,
                        "start_seconds": 2.5,
                        "end_seconds": 8.0,
                    },
                    "environment": {
                        "seed": 77,
                        "bot_count": 0,
                        "team_id": 2,
                        "initial_pose": {"location": {"x": 1, "y": 2, "z": 3}},
                    },
                }
            },
        )

        self.assertEqual(case.map_name, "/Game/RecordedMap")
        self.assertEqual(case.environment.seed, 77)
        self.assertEqual(case.environment.bot_count, 0)
        replay = next(action for action in case.actions if action.action == "start_replay")
        self.assertEqual(replay.parameters["recording_id"], "recording-1")
        self.assertLess(replay.at_seconds, case.faults[0].start_seconds)
        self.assertEqual(case.faults[0].start_seconds, 7.5)
        capture = next(action for action in case.actions if action.action == "query_state")
        self.assertEqual(capture.parameters["minimum_displacement_2d"], 25)
        authority_actions = [
            action for action in case.actions if action.action == "query_authority_pair"
        ]
        self.assertEqual(len(authority_actions), 2)
        during = next(
            action for action in authority_actions
            if action.parameters["phase"] == "during_fault"
        )
        recovery = next(
            action for action in authority_actions
            if action.parameters["phase"] == "recovery"
        )
        recovery_window = next(
            assertion.within_seconds
            for assertion in case.assertions
            if assertion.phase == "recovery"
        )
        self.assertEqual(during.parameters["client_role_id"], "windows_client")
        self.assertEqual(
            recovery.at_seconds,
            case.faults[0].start_seconds
            + case.faults[0].duration_seconds
            + recovery_window
            - 0.5,
        )
        self.assertEqual(recovery.parameters["max_position_error_2d"], 150)

    def test_fault_chain_builds_ordered_independent_fault_windows(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "latency",
                        "latency_ms": 220,
                        "duration_seconds": 4,
                        "recovery_seconds": 3,
                    },
                    {
                        "type": "packet_loss",
                        "packet_loss_percent": 25,
                        "direction": "source_to_target",
                        "duration_seconds": 5,
                        "recovery_seconds": 6,
                    },
                    {
                        "type": "disconnect",
                        "duration_seconds": 2,
                        "recovery_seconds": 8,
                    },
                ],
            )
        )

        self.assertEqual([fault.type for fault in case.faults], [
            "latency", "packet_loss", "disconnect"
        ])
        self.assertEqual(case.faults[0].parameters.latency_ms, 220)
        self.assertEqual(case.faults[1].parameters.packet_loss_percent, 25)
        self.assertEqual(case.faults[1].direction, "source_to_target")
        self.assertGreater(
            case.faults[1].start_seconds,
            case.faults[0].start_seconds + case.faults[0].duration_seconds,
        )
        self.assertEqual(
            len([item for item in case.assertions if item.phase == "recovery"]), 3
        )

    def test_fault_chain_compiles_bandwidth_limit_as_a_real_network_fault(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "bandwidth_limit",
                        "bandwidth_kbps": 256,
                        "direction": "target_to_source",
                        "duration_seconds": 4,
                        "recovery_seconds": 3,
                    }
                ],
            )
        )
        plan = compile_chaos_plan(case)

        self.assertEqual(len(plan.faults), 1)
        self.assertEqual(plan.faults[0].type, "bandwidth_limit")
        self.assertEqual(plan.faults[0].parameters.bandwidth_kbps, 256)
        self.assertEqual(plan.faults[0].direction, "target_to_source")

    def test_fault_experiment_starts_faults_in_parallel_at_exact_recording_anchor(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                recording_id="recording-1",
                fault_experiment={
                    "anchor_action_index": 2,
                    "faults": [
                        {"type": "packet_loss", "packet_loss_percent": 15},
                        {"type": "bandwidth_limit", "bandwidth_kbps": 256},
                        {"type": "disk_io", "target_role_id": "server", "intensity": 2},
                    ],
                },
            ),
            {
                "chaos_description": {
                    "map_name": "/Game/RecordedMap",
                    "duration_seconds": 20,
                    "action_times_seconds": [0.2, 1.0, 3.25, 8.0],
                    "movement": {"action_count": 2, "start_seconds": 0.2},
                    "environment": {"initial_pose": {"location": {"x": 0, "y": 0, "z": 0}}},
                }
            },
        )

        self.assertEqual(len([item for item in case.actions if item.action == "start_replay"]), 1)
        starts = {fault.start_seconds for fault in case.faults}
        starts.update(
            item.at_seconds for item in case.actions if item.action == "start_performance_fault"
        )
        self.assertEqual(starts, {8.25})
        replay = next(item for item in case.actions if item.action == "start_replay")
        self.assertEqual(replay.at_seconds, 5)
        self.assertEqual(replay.parameters["anchor_action_index"], 2)

    def test_fault_experiment_rejects_two_netdriver_profiles(self):
        with self.assertRaisesRegex(ValidationError, "one UE NetDriver fault"):
            ChaosCaseGenerateRequest(
                fault_experiment={
                    "faults": [
                        {"type": "latency", "latency_ms": 100},
                        {"type": "packet_loss", "packet_loss_percent": 10},
                    ]
                }
            )

    def test_recording_restarts_without_overlap_for_each_fault_chain_node(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                recording_id="recording-1",
                fault_chain=[
                    {"type": "latency", "latency_ms": 200},
                    {"type": "jitter", "jitter_ms": 70},
                ],
            ),
            {
                "chaos_description": {
                    "map_name": "/Game/RecordedMap",
                    "duration_seconds": 18,
                    "movement": {"action_count": 2, "start_seconds": 2},
                    "environment": {"initial_pose": {"location": {"x": 0, "y": 0, "z": 0}}},
                }
            },
        )

        replays = sorted(
            [item for item in case.actions if item.action == "start_replay"],
            key=lambda item: item.at_seconds,
        )
        self.assertEqual(len(replays), 2)
        self.assertGreaterEqual(replays[1].at_seconds, replays[0].at_seconds + 19)
        authority_actions = [
            item for item in case.actions if item.action == "query_authority_pair"
        ]
        self.assertEqual(len(authority_actions), 4)
        recoveries = sorted(
            [item for item in authority_actions if item.parameters["phase"] == "recovery"],
            key=lambda item: item.at_seconds,
        )
        self.assertGreaterEqual(recoveries[0].at_seconds, replays[0].at_seconds + 18.5)
        self.assertGreaterEqual(recoveries[1].at_seconds, replays[1].at_seconds + 18.5)

    def test_ue_performance_nodes_share_the_chaos_chain_without_fake_network_faults(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "game_thread_cpu",
                        "target_role_id": "windows_client",
                        "intensity": 8,
                        "pattern": "burst",
                        "duration_seconds": 4,
                        "recovery_seconds": 5,
                    },
                    {
                        "type": "memory_retention",
                        "target_role_id": "server",
                        "intensity": 64,
                        "pattern": "growth",
                        "duration_seconds": 6,
                        "recovery_seconds": 5,
                    },
                ],
            )
        )
        plan = compile_chaos_plan(case)

        self.assertEqual(case.faults, [])
        starts = [item for item in case.actions if item.action == "start_performance_fault"]
        stops = [item for item in case.actions if item.action == "stop_performance_fault"]
        self.assertEqual(len(starts), 2)
        self.assertEqual(len(stops), 2)
        self.assertEqual(starts[0].parameters["fault"]["intensity"], 8)
        self.assertEqual(starts[1].role_id, "server")
        self.assertGreater(starts[1].at_seconds, stops[0].at_seconds)
        self.assertGreater(plan.total_duration_seconds, stops[1].at_seconds)

    def test_disk_io_node_compiles_as_a_bounded_ue_fault(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "disk_io",
                        "target_role_id": "server",
                        "intensity": 4,
                        "pattern": "burst",
                        "duration_seconds": 4,
                        "recovery_seconds": 3,
                    }
                ],
            )
        )

        self.assertEqual(case.faults, [])
        started = next(
            item for item in case.actions if item.action == "start_performance_fault"
        )
        self.assertEqual(started.role_id, "server")
        self.assertEqual(started.parameters["fault"]["type"], "disk_io")
        self.assertEqual(started.parameters["fault"]["intensity"], 4)
        self.assertEqual(started.parameters["fault"]["pattern"], "burst")

    def test_memory_churn_node_compiles_with_runtime_evidence_contract(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "memory_churn",
                        "target_role_id": "windows_client",
                        "intensity": 4,
                        "pattern": "burst",
                        "duration_seconds": 2,
                        "recovery_seconds": 3,
                    }
                ],
            )
        )

        started = next(
            item for item in case.actions if item.action == "start_performance_fault"
        )
        self.assertEqual(started.parameters["fault"]["type"], "memory_churn")
        self.assertEqual(started.parameters["fault"]["intensity"], 4)
        self.assertEqual(started.parameters["fault"]["pattern"], "burst")

    def test_forced_gc_node_is_bounded_and_targets_one_role(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "forced_gc",
                        "target_role_id": "server",
                        "intensity": 2,
                        "duration_seconds": 3,
                        "recovery_seconds": 3,
                    }
                ],
            )
        )
        started = next(
            item for item in case.actions if item.action == "start_performance_fault"
        )
        self.assertEqual(started.role_id, "server")
        self.assertEqual(started.parameters["fault"]["type"], "forced_gc")
        self.assertEqual(started.parameters["fault"]["intensity"], 2)

        with self.assertRaisesRegex(ValidationError, "safety limit 5"):
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[{"type": "forced_gc", "intensity": 6}],
            )

    def test_cold_asset_load_must_be_the_first_chain_node(self):
        with self.assertRaisesRegex(ValidationError, "must be the first fault-chain node"):
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {"type": "latency", "latency_ms": 100},
                    {
                        "type": "synchronous_asset_load",
                        "intensity": 1,
                        "asset_path": "/Game/Test/ColdAsset.ColdAsset",
                    },
                ],
            )

    def test_new_ue_internal_faults_compile_as_role_actions(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {
                        "type": "game_thread_hitch",
                        "target_role_id": "windows_client",
                        "intensity": 120,
                        "duration_seconds": 2,
                    },
                    {
                        "type": "world_time_dilation",
                        "target_role_id": "server",
                        "intensity": 0.25,
                        "duration_seconds": 2,
                    },
                ],
            )
        )

        starts = [item for item in case.actions if item.action == "start_performance_fault"]
        self.assertEqual([item.parameters["fault"]["type"] for item in starts], [
            "game_thread_hitch", "world_time_dilation"
        ])
        self.assertEqual(starts[1].parameters["fault"]["intensity"], 0.25)

    def test_mixed_network_and_ue_fault_chain_preserves_provider_boundaries(self):
        case = generate_chaos_case(
            ChaosCaseGenerateRequest(
                topology="windows",
                fault_chain=[
                    {"type": "latency", "latency_ms": 180},
                    {
                        "type": "gpu",
                        "target_role_id": "windows_client",
                        "intensity": 150,
                        "pattern": "ramp",
                    },
                ],
            )
        )

        self.assertEqual(len(case.faults), 1)
        self.assertEqual(case.faults[0].type, "latency")
        performance = next(
            item for item in case.actions if item.action == "start_performance_fault"
        )
        self.assertEqual(performance.parameters["fault"]["type"], "gpu")
        self.assertGreater(performance.at_seconds, case.faults[0].start_seconds)

    def test_mvp_link_direction_must_be_client_to_server(self):
        payload = sample_case()
        payload["topology"]["links"][0]["source_role_id"] = "server"
        payload["topology"]["links"][0]["target_role_id"] = "client_a"

        with self.assertRaisesRegex(ValidationError, "must be directed from one client"):
            ChaosCaseConfig.model_validate(payload)

    def test_mvp_rejects_potentially_overlapping_fault_windows(self):
        payload = sample_case()
        second = copy.deepcopy(payload["faults"][0])
        second["fault_id"] = "second_loss"
        second["start_seconds"] = 20
        payload["faults"].append(second)

        with self.assertRaisesRegex(ValidationError, "non-overlapping fault windows"):
            ChaosCaseConfig.model_validate(payload)


if __name__ == "__main__":
    unittest.main()
