from __future__ import annotations

import unittest
from LyraTestAgent.tools.cpp_value_flow import api_evidence, expression_origin


class CppValueFlowTests(unittest.TestCase):
    def test_unrelated_helpers_are_not_traversed_for_a_literal_expression(self):
        # The previous eager traversal expanded every unrelated helper's value
        # graph recursively, even when none was called by the expression.
        from unittest.mock import patch

        helpers = {f"Unrelated{i}": "auto Value = Other(); return Value;" for i in range(40)}
        with patch("LyraTestAgent.tools.cpp_value_flow.observed_expression", side_effect=AssertionError("unreachable helper")):
            self.assertIsNone(expression_origin("true", "Execute", {}, helpers, set()))

    def evidence(self, before: str, assertion: str = 'ASSERT_THAT(IsTrue(Value));', checkpoint: str = 'ACT-1'):
        cpp = '''USensor* Sensor; TEST_METHOD(Check) {
        // LYRA_TRACE ACT-1 phase=act
        ''' + before + '''
        // LYRA_TRACE ASSERT-1 phase=assert
        ''' + assertion + '\n}'
        return api_evidence(cpp, 'ASSERT-1', 'Execute', 'assert', checkpoint)

    def test_saved_command_return_and_copied_value_are_valid_without_second_command(self):
        result = self.evidence('const bool Value = Sensor->Execute();')
        self.assertEqual(result[0]['producer_trace'], 'ACT-1')
        self.assertLess(result[0]['source_line'], result[0]['line'])
        self.assertTrue(self.evidence('const bool Result = Sensor->Execute(); const auto Value = Result;'))

    def test_overwrite_conditional_write_shadow_and_reference_mutation_reject(self):
        for statement in (
            'bool Value = Sensor->Execute(); Value = true;',
            'bool Value = Sensor->Execute(); if (Flag) { Value = true; }',
            'bool Value = Sensor->Execute(); Mutate(Value);',
            'bool Value = Sensor->Execute(); auto Other = Mutate(Flag, Value);',
            'bool Value = Sensor->Execute(); if (Flag) { bool Value = true;',
            'if (Flag) { bool Value = Sensor->Execute(); }',
            'Sensor->Execute(); bool Value = true;',
        ):
            with self.subTest(statement=statement):
                self.assertFalse(self.evidence(statement))

    def test_old_checkpoint_value_future_call_and_other_method_cannot_authorize(self):
        self.assertFalse(self.evidence('bool Value = Sensor->Execute();\n// LYRA_TRACE ACT-2 phase=act\nSensor->Advance();', checkpoint='ACT-2'))
        self.assertFalse(self.evidence('bool Value = true;', 'ASSERT_THAT(IsTrue(Value)); Sensor->Execute();'))
        cpp = '''USensor* Sensor; TEST_METHOD(Other) { bool Value = Sensor->Execute(); }
        TEST_METHOD(Check) {
        // LYRA_TRACE ACT-1 phase=act
        bool Value = true;
        // LYRA_TRACE ASSERT-1 phase=assert
        ASSERT_THAT(IsTrue(Value)); }'''
        self.assertFalse(api_evidence(cpp, 'ASSERT-1', 'Execute', 'assert', 'ACT-1'))

    def test_inner_shadow_does_not_destroy_outer_value_after_scope(self):
        self.assertTrue(self.evidence('const bool Value = Sensor->Execute(); { bool Value = false; }'))

    def test_constant_return_helper_cannot_claim_observed_argument(self):
        cpp = '''USensor* Sensor; bool Fake(bool Ignored) { return true; }
        TEST_METHOD(Check) {
        // LYRA_TRACE ACT-1 phase=act
        const bool Value = Sensor->Execute();
        // LYRA_TRACE ASSERT-1 phase=assert
        ASSERT_THAT(IsTrue(Fake(Value))); }'''
        self.assertFalse(api_evidence(cpp, 'ASSERT-1', 'Execute', 'assert', 'ACT-1'))

    def test_action_binding_requires_action_call_in_its_own_trace(self):
        cpp = '''TEST_METHOD(Check) {
        // LYRA_TRACE ACT-1 phase=act
        // LYRA_TRACE ASSERT-1 phase=assert
        ASSERT_THAT(IsTrue(Sensor->Execute())); }'''
        self.assertFalse(api_evidence(cpp, 'ACT-1', 'Execute', 'act'))
