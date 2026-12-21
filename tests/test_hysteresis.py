"""RBA Phase 2: hysteresis and continuous upward eligibility."""

import copy
import json
import unittest
from pathlib import Path

from scripts.controller import (
    ControllerSession,
    decide_mode,
    evaluate_scenario,
)


ROOT = Path(__file__).resolve().parents[1]


def event(state, soc, ms, *, target=None, reason=None, elapsed=None,
          clock="HYST-CLOCK", permissions=None, committed=0,
          supplied_since=None):
    """Build consistent test inputs without using controller calculations."""
    snapshot = f"HYST-{clock}-{ms}"
    battery_mj = soc * 100
    reserve = 1000
    budget_mj = max(0, battery_mj - reserve)
    allowed = {"HIGH_POWER": True, "NORMAL": True, "ECO_REUSE": True}
    if permissions is not None:
        allowed.update(permissions)

    battery = {
        "schema_version": "0.1",
        "snapshot_id": snapshot,
        "state": state,
        "telemetry_status": "VALID",
        "soc_percent": soc,
        "battery_energy_mj": battery_mj,
        "safety_reserve_mj": reserve,
        "committed_energy_mj": committed,
        "power_status": "OK",
        "thermal_status": "OK",
        "external_halt_required": False,
        "emergency_stop_requested": False,
        "emergency_latch": False,
        "mode_permissions": allowed,
        "clock_id": clock,
        "monotonic_ms": ms,
        "upward_eligible_since_ms": supplied_since,
        "recovery_eligible_since_ms": None,
        "recovery_authorized": False,
        "recovery_check_status": "NOT_STARTED",
    }

    budget = {
        "schema_version": "0.1",
        "snapshot_id": snapshot,
        "energy_unit": "mJ",
        "battery_energy_mj": battery_mj,
        "safety_reserve_mj": reserve,
        "reasoning_budget_mj": budget_mj,
        "committed_energy_mj": committed,
        "available_energy_mj": max(0, budget_mj - committed),
        "commitment_deficit_mj": max(0, committed - budget_mj),
        "allocations": (
            [{"task_id": "HYST-TASK", "remaining_energy_mj": committed}]
            if committed else []
        ),
        "task_id": None,
        "requested_energy_mj": None,
        "cost_breakdown_mj": None,
    }

    transition = None
    if target is not None:
        transition = {
            "schema_version": "0.1",
            "transition_id": f"HYST-T-{clock}-{ms}",
            "snapshot_id": snapshot,
            "profile_id": "rba-default-v0.1",
            "from_state": state,
            "to_state": target,
            "reason_code": reason,
            "halt_causes": [],
            "clock_id": clock,
            "monotonic_ms": ms,
            "eligibility_elapsed_ms": elapsed,
        }

    return {
        "step_id": snapshot,
        "battery_state": battery,
        "reasoning_budget": budget,
        "mode_transition": transition,
        "task_requirements": None,
    }


class HysteresisTests(unittest.TestCase):
    def assert_step(self, session, step, target, *, continuous=True):
        before = copy.deepcopy(step)
        result = session.evaluate_step(step, continuous=continuous)
        self.assertEqual(result, {
            "next_state": target,
            "admission_decision": "NOT_REQUESTED",
        })
        self.assertEqual(session.state, target)
        self.assertEqual(step, before)

    def test_published_hysteresis_fixture(self):
        case = json.loads(
            (ROOT / "examples" / "hysteresis-transition.json")
            .read_text(encoding="utf-8")
        )
        expected = [
            "HIGH_POWER", "NORMAL", "NORMAL", "ECO_REUSE",
            "ECO_REUSE", "ECO_REUSE", "ECO_REUSE", "NORMAL",
            "NORMAL", "HIGH_POWER",
        ]
        expected_results = [
            {"next_state": state, "admission_decision": "NOT_REQUESTED"}
            for state in expected
        ]
        self.assertEqual(
            [step["expected"] for step in case["steps"]],
            expected_results,
        )
        before = copy.deepcopy(case)
        self.assertEqual(evaluate_scenario(case), expected_results)
        self.assertEqual(case, before)

    def test_downward_boundaries(self):
        for state, boundary, lower in (
            ("HIGH_POWER", 80, "NORMAL"),
            ("NORMAL", 40, "ECO_REUSE"),
        ):
            with self.subTest(state=state):
                session = ControllerSession(state, False)
                self.assert_step(session, event(state, boundary, 0), state)
                self.assert_step(session, event(
                    state, boundary - 1, 1, target=lower,
                    reason="REQUIRED_DEGRADATION",
                ), lower)

    def test_hysteresis_band_retains_current_mode(self):
        for state, soc in (("ECO_REUSE", 45), ("NORMAL", 84)):
            with self.subTest(state=state):
                session = ControllerSession(state, False)
                self.assert_step(session, event(state, soc, 0), state)
                self.assert_step(session, event(state, soc, 60000), state)
                self.assertIsNone(session.upward_since)

    def test_one_millisecond_before_and_at_dwell_boundary(self):
        for state, soc, target in (
            ("ECO_REUSE", 48, "NORMAL"),
            ("NORMAL", 85, "HIGH_POWER"),
        ):
            with self.subTest(state=state):
                session = ControllerSession(state, False)
                self.assert_step(session, event(state, soc, 0), state)
                self.assert_step(session, event(state, soc, 29999), state)
                self.assert_step(session, event(
                    state, soc, 30000, target=target,
                    reason="UPWARD_ELIGIBLE", elapsed=30000,
                ), target)

    def test_soc_drop_resets_timer(self):
        session = ControllerSession("ECO_REUSE", False)
        self.assert_step(session, event("ECO_REUSE", 48, 0), "ECO_REUSE")
        self.assert_step(session, event("ECO_REUSE", 47, 29000), "ECO_REUSE")
        self.assertIsNone(session.upward_since)
        self.assert_step(session, event("ECO_REUSE", 48, 30000), "ECO_REUSE")
        self.assert_step(session, event("ECO_REUSE", 48, 59999), "ECO_REUSE")
        self.assert_step(session, event(
            "ECO_REUSE", 48, 60000, target="NORMAL",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "NORMAL")

    def test_target_permission_loss_resets_timer(self):
        session = ControllerSession("NORMAL", False)
        self.assert_step(session, event("NORMAL", 85, 0), "NORMAL")
        self.assert_step(session, event(
            "NORMAL", 85, 29000, permissions={"HIGH_POWER": False},
        ), "NORMAL")
        self.assertIsNone(session.upward_since)
        self.assert_step(session, event("NORMAL", 85, 30000), "NORMAL")
        self.assert_step(session, event(
            "NORMAL", 85, 60000, target="HIGH_POWER",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "HIGH_POWER")

    def test_zero_available_energy_and_deficit_reset_timer(self):
        for committed in (7500, 7501):
            with self.subTest(committed=committed):
                session = ControllerSession("NORMAL", False)
                self.assert_step(session, event("NORMAL", 85, 0), "NORMAL")
                self.assert_step(session, event(
                    "NORMAL", 85, 29000, committed=committed,
                ), "NORMAL")
                self.assertIsNone(session.upward_since)
                self.assert_step(session, event("NORMAL", 85, 30000), "NORMAL")
                self.assert_step(session, event("NORMAL", 85, 59999), "NORMAL")
                self.assert_step(session, event(
                    "NORMAL", 85, 60000, target="HIGH_POWER",
                    reason="UPWARD_ELIGIBLE", elapsed=30000,
                ), "HIGH_POWER")

    def test_clock_epoch_change_resets_timer(self):
        session = ControllerSession("ECO_REUSE", False)
        self.assert_step(session, event("ECO_REUSE", 48, 0), "ECO_REUSE")
        self.assert_step(session, event(
            "ECO_REUSE", 48, 30000, clock="NEW-CLOCK",
        ), "ECO_REUSE")
        self.assertEqual(session.upward_since, 30000)
        self.assert_step(session, event(
            "ECO_REUSE", 48, 60000, clock="NEW-CLOCK", target="NORMAL",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "NORMAL")

    def test_non_increasing_clock_resets_timer(self):
        for invalid_time in (10000, 5000):
            with self.subTest(invalid_time=invalid_time):
                session = ControllerSession("NORMAL", False)
                self.assert_step(session, event("NORMAL", 85, 0), "NORMAL")
                self.assert_step(session, event("NORMAL", 85, 10000), "NORMAL")
                self.assert_step(session, event(
                    "NORMAL", 85, invalid_time,
                ), "NORMAL")
                self.assertEqual(session.upward_since, invalid_time)
                self.assert_step(session, event(
                    "NORMAL", 85, invalid_time + 30000,
                    target="HIGH_POWER", reason="UPWARD_ELIGIBLE", elapsed=30000,
                ), "HIGH_POWER")

    def test_untrusted_interval_resets_timer(self):
        session = ControllerSession("NORMAL", False)
        self.assert_step(session, event("NORMAL", 85, 0), "NORMAL")
        self.assert_step(session, event("NORMAL", 85, 30000), "NORMAL",
                         continuous=False)
        self.assertEqual(session.upward_since, 30000)
        self.assert_step(session, event(
            "NORMAL", 85, 60000, target="HIGH_POWER",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "HIGH_POWER")

    def test_supplied_timer_cannot_create_history(self):
        session = ControllerSession("NORMAL", False)
        self.assert_step(session, event(
            "NORMAL", 85, 60000, supplied_since=0,
        ), "NORMAL")
        self.assertEqual(session.upward_since, 60000)

    def test_stateless_decision_cannot_escalate(self):
        step = event("ECO_REUSE", 90, 60000, supplied_since=0)
        decision = decide_mode(step["battery_state"])
        self.assertEqual(decision.next_state, "ECO_REUSE")
        self.assertIsNone(decision.reason_code)

    def test_direct_degradation_ignores_dwell(self):
        session = ControllerSession("HIGH_POWER", False)
        self.assert_step(session, event(
            "HIGH_POWER", 30, 0, target="ECO_REUSE",
            reason="REQUIRED_DEGRADATION", supplied_since=0,
        ), "ECO_REUSE")
        self.assertIsNone(session.upward_since)

    def test_degradation_clears_armed_upward_timer(self):
        session = ControllerSession("NORMAL", False)
        self.assert_step(session, event("NORMAL", 85, 0), "NORMAL")
        self.assert_step(session, event(
            "NORMAL", 39, 1000, target="ECO_REUSE",
            reason="REQUIRED_DEGRADATION",
        ), "ECO_REUSE")
        self.assertIsNone(session.upward_since)
        self.assert_step(session, event("ECO_REUSE", 90, 30000), "ECO_REUSE")
        self.assert_step(session, event(
            "ECO_REUSE", 90, 60000, target="NORMAL",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "NORMAL")

    def test_no_upward_skip_and_no_timer_carryover(self):
        session = ControllerSession("ECO_REUSE", False)
        self.assert_step(session, event("ECO_REUSE", 95, 0), "ECO_REUSE")
        self.assert_step(session, event(
            "ECO_REUSE", 95, 30000, target="NORMAL",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "NORMAL")
        self.assertIsNone(session.upward_since)
        self.assert_step(session, event("NORMAL", 95, 31000), "NORMAL")
        self.assert_step(session, event("NORMAL", 95, 60999), "NORMAL")
        self.assert_step(session, event(
            "NORMAL", 95, 61000, target="HIGH_POWER",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), "HIGH_POWER")

    def test_forged_elapsed_record_is_rejected(self):
        session = ControllerSession("NORMAL", False)
        self.assert_step(session, event("NORMAL", 85, 0), "NORMAL")
        result = session.evaluate_step(event(
            "NORMAL", 85, 30000, target="HIGH_POWER",
            reason="UPWARD_ELIGIBLE", elapsed=60000,
        ), continuous=True)
        self.assertEqual(result, {
            "next_state": "SLEEP_HALT",
            "admission_decision": "NOT_REQUESTED",
            "error_code": "INVALID_TRANSITION",
        })
        self.assertEqual(session.state, "SLEEP_HALT")

    def test_invalid_upward_skip_record_is_rejected(self):
        session = ControllerSession("ECO_REUSE", False)
        self.assert_step(session, event("ECO_REUSE", 95, 0), "ECO_REUSE")
        result = session.evaluate_step(event(
            "ECO_REUSE", 95, 30000, target="HIGH_POWER",
            reason="UPWARD_ELIGIBLE", elapsed=30000,
        ), continuous=True)
        self.assertEqual(result["error_code"], "INVALID_TRANSITION")
        self.assertEqual(result["next_state"], "SLEEP_HALT")
        self.assertEqual(session.state, "SLEEP_HALT")

    def test_fresh_boot_does_not_require_upward_dwell(self):
        session = ControllerSession("BOOT_CHECK", False)
        self.assert_step(session, event(
            "BOOT_CHECK", 85, 0, target="HIGH_POWER",
            reason="BOOT_SELECTION",
        ), "HIGH_POWER")


if __name__ == "__main__":
    unittest.main()
