"""RBA Phase 1 unit tests: budget arithmetic and task preflight."""

import copy
import json
import unittest
from pathlib import Path

from scripts.controller import (
    ControllerError,
    admit_task,
    compute_budget,
    decide_mode,
    evaluate_step,
    validate_budget,
)


ROOT = Path(__file__).resolve().parents[1]


class BudgetArithmeticTests(unittest.TestCase):
    def test_budget_equations(self):
        cases = (
            (10000, 2000, 0, 8000, 8000, 0),
            (10000, 2000, 3000, 8000, 5000, 0),
            (9000, 2000, 4000, 7000, 3000, 0),
            (3000, 2000, 2000, 1000, 0, 1000),
            (10000, 2000, 8000, 8000, 0, 0),
            (2000, 2000, 0, 0, 0, 0),
            (1000, 2000, 0, 0, 0, 0),
            (0, 2000, 300, 0, 0, 300),
            (0, 0, 0, 0, 0, 0),
        )
        for battery, reserve, committed, budget, available, deficit in cases:
            with self.subTest(battery=battery, reserve=reserve,
                              committed=committed):
                self.assertEqual(
                    compute_budget(battery, reserve, committed),
                    {
                        "reasoning_budget_mj": budget,
                        "available_energy_mj": available,
                        "commitment_deficit_mj": deficit,
                    },
                )

    def test_reject_invalid_energy_values(self):
        for invalid in (-1, 1.5, 1.0, True, "1000", None,
                        float("nan"), float("inf")):
            for position in range(3):
                with self.subTest(value=invalid, position=position):
                    args = [10000, 2000, 0]
                    args[position] = invalid
                    with self.assertRaises(ControllerError) as ctx:
                        compute_budget(*args)
                    self.assertEqual(ctx.exception.code, "INVALID_ENERGY")


class BudgetRecordTests(unittest.TestCase):
    def setUp(self):
        example = ROOT / "examples" / "normal-inference.json"
        scenario = json.loads(example.read_text(encoding="utf-8"))
        self.step = copy.deepcopy(scenario["steps"][1])
        self.battery = self.step["battery_state"]
        self.budget = self.step["reasoning_budget"]

    def set_commitments(self, allocations):
        committed = sum(a["remaining_energy_mj"] for a in allocations)
        self.battery["committed_energy_mj"] = committed
        self.budget["committed_energy_mj"] = committed
        self.budget["allocations"] = copy.deepcopy(allocations)
        available = max(0, self.budget["reasoning_budget_mj"] - committed)
        deficit = max(0, committed - self.budget["reasoning_budget_mj"])
        self.budget["available_energy_mj"] = available
        self.budget["commitment_deficit_mj"] = deficit

    def set_request(self, amount):
        breakdown = {
            key: 0 for key in self.budget["cost_breakdown_mj"]
        }
        # Keep a nonzero verification estimate for positive test requests.
        breakdown["verification_mj"] = min(amount, 100)
        breakdown["generation_mj"] = amount - breakdown["verification_mj"]
        self.budget["requested_energy_mj"] = amount
        self.budget["cost_breakdown_mj"] = breakdown

    def assert_budget_error(self, code):
        with self.assertRaises(ControllerError) as ctx:
            validate_budget(self.battery, self.budget)
        self.assertEqual(ctx.exception.code, code)

    def test_valid_budget(self):
        self.assertEqual(
            validate_budget(self.battery, self.budget),
            {
                "reasoning_budget_mj": 8000,
                "available_energy_mj": 8000,
                "commitment_deficit_mj": 0,
            },
        )

    def test_snapshot_mismatch(self):
        self.budget["snapshot_id"] = "WRONG-SNAPSHOT"
        self.assert_budget_error("SNAPSHOT_MISMATCH")

    def test_battery_energy_mismatch(self):
        self.budget["battery_energy_mj"] = 9999
        self.assert_budget_error("SNAPSHOT_MISMATCH")

    def test_incorrect_reasoning_budget(self):
        self.budget["reasoning_budget_mj"] = 10000
        self.assert_budget_error("BUDGET_MISMATCH")

    def test_reserve_not_deducted_twice(self):
        self.budget["available_energy_mj"] = 6000
        self.assert_budget_error("BUDGET_MISMATCH")

    def test_incorrect_available_energy(self):
        self.budget["available_energy_mj"] = 9000
        self.assert_budget_error("BUDGET_MISMATCH")

    def test_incorrect_deficit(self):
        self.budget["commitment_deficit_mj"] = 100
        self.assert_budget_error("BUDGET_MISMATCH")

    def test_duplicate_task_allocation_ids(self):
        self.set_commitments([
            {"task_id": "TASK-A", "remaining_energy_mj": 2000},
            {"task_id": "TASK-A", "remaining_energy_mj": 1000},
        ])
        self.assert_budget_error("DUPLICATE_ALLOCATION")

    def test_commitment_sum_mismatch(self):
        self.set_commitments([
            {"task_id": "TASK-A", "remaining_energy_mj": 3000}
        ])
        self.budget["allocations"][0]["remaining_energy_mj"] = 1000
        self.assert_budget_error("COMMITMENT_MISMATCH")

    def test_cost_breakdown_mismatch(self):
        self.budget["requested_energy_mj"] = 2999
        self.assert_budget_error("COST_MISMATCH")

    def test_missing_verification_cost_field(self):
        del self.budget["cost_breakdown_mj"]["verification_mj"]
        self.assert_budget_error("INVALID_RECORD")

    def test_negative_allocation_rejected(self):
        self.budget["allocations"] = [
            {"task_id": "TASK-A", "remaining_energy_mj": -1}
        ]
        self.assert_budget_error("INVALID_RECORD")

    def test_normal_task_admitted(self):
        self.assertEqual(evaluate_step(self.step), {
            "next_state": "NORMAL",
            "admission_decision": "ADMIT",
        })

    def test_request_at_exact_budget_boundary(self):
        self.set_request(8000)
        self.assertEqual(evaluate_step(self.step)["admission_decision"], "ADMIT")

    def test_request_one_mj_over_budget(self):
        self.set_request(8001)
        self.step["task_requirements"]["resume_permitted"] = True
        self.assertEqual(evaluate_step(self.step), {
            "next_state": "NORMAL",
            "admission_decision": "HOLD",
        })

    def test_insufficient_energy_does_not_halt_system(self):
        self.set_commitments([
            {"task_id": "TASK-A", "remaining_energy_mj": 4000},
            {"task_id": "TASK-B", "remaining_energy_mj": 2000},
        ])
        self.step["task_requirements"]["resume_permitted"] = True
        self.assertEqual(evaluate_step(self.step), {
            "next_state": "NORMAL",
            "admission_decision": "HOLD",
        })

    def test_positive_commitment_deficit_blocks_new_admission(self):
        self.set_commitments([
            {"task_id": "TASK-A", "remaining_energy_mj": 9000}
        ])
        self.set_request(0)
        self.step["task_requirements"]["resume_permitted"] = True
        self.assertEqual(evaluate_step(self.step), {
            "next_state": "NORMAL",
            "admission_decision": "HOLD",
        })

    def test_budget_fully_committed_blocks_positive_request(self):
        self.set_commitments([
            {"task_id": "TASK-A", "remaining_energy_mj": 8000}
        ])
        self.set_request(1)
        self.step["task_requirements"]["resume_permitted"] = True
        self.assertEqual(evaluate_step(self.step)["admission_decision"], "HOLD")

    def test_insufficient_energy_without_resume_permission(self):
        self.set_request(8001)
        self.step["task_requirements"]["resume_permitted"] = False
        self.assertEqual(evaluate_step(self.step)["admission_decision"], "ABORT")

    def test_alternative_plan_requires_reevaluation(self):
        self.set_request(8001)
        self.step["task_requirements"]["alternative_plan_available"] = True
        self.assertEqual(
            evaluate_step(self.step)["admission_decision"], "REEVALUATE"
        )

    def test_unauthorized_task_rejected_despite_budget(self):
        self.step["task_requirements"]["authorized"] = False
        self.assertEqual(evaluate_step(self.step)["admission_decision"], "ABORT")

    def test_verification_plan_cannot_be_bypassed(self):
        self.step["task_requirements"]["verification_plan_valid"] = False
        self.step["task_requirements"]["resume_permitted"] = True
        self.assertEqual(evaluate_step(self.step)["admission_decision"], "HOLD")

    def test_task_exceeding_mode_capability_held(self):
        self.step["task_requirements"]["required_mode"] = "HIGH_POWER"
        self.step["task_requirements"]["resume_permitted"] = True
        self.assertEqual(evaluate_step(self.step)["admission_decision"], "HOLD")

    def test_no_request_requires_no_admission(self):
        self.budget["task_id"] = None
        self.budget["requested_energy_mj"] = None
        self.budget["cost_breakdown_mj"] = None
        self.step["task_requirements"] = None
        self.assertEqual(evaluate_step(self.step)["admission_decision"],
                         "NOT_REQUESTED")

    def test_reserve_boundary_prevents_admission(self):
        self.battery["battery_energy_mj"] = 2000
        self.budget["battery_energy_mj"] = 2000
        self.budget["reasoning_budget_mj"] = 0
        self.budget["available_energy_mj"] = 0
        validate_budget(self.battery, self.budget)
        decision = decide_mode(self.battery)
        self.assertEqual(decision.next_state, "SLEEP_HALT")
        self.assertIn("SAFETY_RESERVE_REACHED", decision.halt_causes)
        self.assertEqual(
            admit_task(self.battery, self.budget,
                       self.step["task_requirements"], decision),
            "HALT",
        )

    def test_preflight_does_not_mutate_or_consume_energy(self):
        before = copy.deepcopy(self.step)
        first = evaluate_step(self.step)
        second = evaluate_step(self.step)
        self.assertEqual(first, second)
        self.assertEqual(first["admission_decision"], "ADMIT")
        self.assertEqual(self.step, before)


if __name__ == "__main__":
    unittest.main()
