from __future__ import annotations

import unittest

from pydantic import ValidationError

from app.services.chaos import ChaosFaultChainStep, ChaosCaseGenerateRequest, generate_chaos_case
from app.services.fault_workload import FaultWorkload, require_workload_capability, validate_workload_receipt
from app.services.performance_faults import FaultPlanConfig, FaultRequest, generate_fault_plan


class FaultWorkloadTests(unittest.TestCase):
    def test_legacy_plan_keeps_frame_based_churn(self):
        fault = generate_fault_plan(FaultPlanConfig(seed=7, faults=[
            FaultRequest(type="memory_churn", intensity=8),
        ])).faults[0]
        self.assertEqual(fault.intensity, 8)
        self.assertEqual(fault.workload_version, 1)
        self.assertIsNone(fault.workload)
        require_workload_capability(fault.model_dump(), {})

    def test_workload_parameters_are_frozen_and_change_digest(self):
        first = FaultRequest(type="memory_churn", workload=FaultWorkload(seed=99, allocation_rate_per_second=500))
        second = FaultRequest(type="memory_churn", workload=FaultWorkload(seed=99, allocation_rate_per_second=600))
        a = generate_fault_plan(FaultPlanConfig(seed=42, faults=[first]))
        b = generate_fault_plan(FaultPlanConfig(seed=42, faults=[first]))
        c = generate_fault_plan(FaultPlanConfig(seed=42, faults=[second]))
        self.assertEqual(a.model_dump(), b.model_dump())
        self.assertNotEqual(a.digest, c.digest)
        self.assertEqual(a.faults[0].workload_version, 2)
        self.assertEqual(a.faults[0].workload.seed, 99)

    def test_cross_field_and_memory_limits_fail_before_execution(self):
        invalid = [
            {"min_block_bytes": 2048, "max_block_bytes": 1024},
            {"min_lifetime_ms": 100, "max_lifetime_ms": 10},
            {"max_live_mib": 0.25, "max_block_bytes": 1024 * 1024},
            {"buffer_mib": 65}, {"execution_thread": "render_thread"},
            {"allocation_mib_per_second": float("nan")}, {"unknown": 1},
        ]
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(ValidationError):
                FaultWorkload(**options)
        with self.assertRaises(ValidationError):
            FaultRequest(type="memory_retention", intensity=100, workload=FaultWorkload(max_live_mib=64))
        with self.assertRaises(ValidationError):
            FaultRequest(type="memory_retention", duration_seconds=5, pattern="recover",
                         workload=FaultWorkload(growth_seconds=3))
        with self.assertRaises(ValidationError):
            FaultRequest(type="gpu", workload=FaultWorkload())

    def test_bandwidth_is_v2_and_requires_updated_runtime(self):
        fault = FaultRequest(type="memory_bandwidth", intensity=256)
        self.assertEqual(fault.workload_version, 2)
        with self.assertRaises(RuntimeError):
            require_workload_capability(fault.model_dump(), {"memory_bandwidth": True})
        require_workload_capability(fault.model_dump(), {"workload_version": 2})

    def test_v2_requires_stopped_released_evidence(self):
        fault = FaultRequest(type="memory_churn", workload=FaultWorkload()).model_dump()
        evidence = {"workload_version": 2, "stopped": True, "released": True, "failed": False,
                    "allocation_count": 20, "allocated_bytes": 4096, "freed_bytes": 4096}
        receipt = {"workload_evidence": evidence, "restoration_verified": True}
        self.assertEqual(validate_workload_receipt(fault, receipt), evidence)
        for missing in ("stopped", "released", "failed", "workload_version"):
            with self.subTest(missing=missing), self.assertRaises(RuntimeError):
                validate_workload_receipt(fault, {**receipt, "workload_evidence": {
                    key: value for key, value in evidence.items() if key != missing}})
        with self.assertRaises(RuntimeError):
            validate_workload_receipt(fault, {**receipt, "restoration_verified": False})
        with self.assertRaises(RuntimeError):
            validate_workload_receipt(fault, {**receipt, "workload_evidence": {**evidence, "freed_bytes": 0}})
        with self.assertRaises(RuntimeError):
            validate_workload_receipt({"type": "memory_bandwidth", "workload_version": 2}, receipt)

    def test_chaos_chain_preserves_memory_controls(self):
        step = ChaosFaultChainStep(type="memory_bandwidth", intensity=256,
                                  workload=FaultWorkload(execution_thread="game_thread", seed=5))
        case = generate_chaos_case(ChaosCaseGenerateRequest(
            topology="windows", fault_chain=[step],
        ))
        action = next(item for item in case.actions if item.action == "start_performance_fault")
        self.assertEqual(action.parameters["fault"]["workload_version"], 2)
        self.assertEqual(action.parameters["fault"]["workload"]["execution_thread"], "game_thread")
        self.assertEqual(action.parameters["fault"]["workload"]["seed"], 5)
        inherited = generate_chaos_case(ChaosCaseGenerateRequest(seed=19, topology="windows", fault_chain=[
            ChaosFaultChainStep(type="memory_bandwidth", workload=FaultWorkload()),
        ]))
        inherited_action = next(item for item in inherited.actions if item.action == "start_performance_fault")
        self.assertEqual(inherited_action.parameters["fault"]["workload"]["seed"], 19)


if __name__ == "__main__":
    unittest.main()
