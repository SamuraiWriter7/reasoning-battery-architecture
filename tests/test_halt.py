"""RBA Phase 2: mandatory halt, emergency latch and checkpoint guards."""

import copy
import json
import unittest
from pathlib import Path

from scripts.controller import (
    ControllerError,
    ControllerSession,
    checkpoint_permitted,
    evaluate_scenario,
)


ROOT = Path(__file__).resolve().parents[1]


def load_case(name):
    return json.loads(
        (ROOT / "examples" / name).read_text(encoding="utf-8")
    )


def halt_event(state="NORMAL", *, causes=("EMERGENCY_STOP_REQUESTED",)):
    step = load_case("emergency-halt.json")["steps"][1]
    step["battery_state"]["state"] = state
    if state == "SLEEP_HALT":
        step["mode_transition"] = None
    else:
        step["mode_transition"]["from_state"] = state
        step["mode_transition"]["halt_causes"] = list(causes)
    return step


class HaltTests(unittest.TestCase):
    def assert_halted(self, session, step, *, continuous=True,
                      admission="HALT"):
        before = copy.deepcopy(step)
        result = session.evaluate_step(step, continuous=continuous)
        self.assertEqual(result, {
            "next_state": "SLEEP_HALT",
            "admission_decision": admission,
        })
        self.assertEqual(session.state, "SLEEP_HALT")
        self.assertIsNone(session.upward_since)
        self.assertIsNone(session.recovery_since)
        self.assertIsNone(session.recovery_started)
        self.assertIsNone(session.attempt_id)
        self.assertEqual(session.recovery_status, "NOT_STARTED")
        self.assertEqual(step, before)

    def latched_session(self):
        session = ControllerSession("NORMAL", False)
        self.assert_halted(session, halt_event())
        self.assertTrue(session.emergency_latch)
        return session

    def test_published_emergency_halt_fixture(self):
        case = load_case("emergency-halt.json")
        expected = [
            {"next_state": "NORMAL", "admission_decision": "NOT_REQUESTED"},
            {"next_state": "SLEEP_HALT", "admission_decision": "HALT"},
            {"next_state": "SLEEP_HALT", "admission_decision": "NOT_REQUESTED"},
            {"next_state": "SLEEP_HALT", "admission_decision": "HALT"},
        ]
        self.assertEqual(
            [step["expected"] for step in case["steps"]], expected
        )
        before = copy.deepcopy(case)
        self.assertEqual(evaluate_scenario(case), expected)
        self.assertEqual(case, before)

    def test_emergency_halt_from_active_boot_and_halted_states(self):
        for state in (
            "HIGH_POWER", "NORMAL", "ECO_REUSE", "BOOT_CHECK", "SLEEP_HALT",
        ):
            with self.subTest(state=state):
                session = ControllerSession(state, False)
                self.assert_halted(session, halt_event(state))
                self.assertTrue(session.emergency_latch)

    def test_emergency_overrides_completed_upward_dwell(self):
        steps = load_case("emergency-halt.json")["steps"]
        session = ControllerSession("NORMAL", False)
        self.assertEqual(session.evaluate_step(steps[0])["next_state"], "NORMAL")
        self.assertEqual(session.upward_since, 0)
        self.assert_halted(session, steps[1])
        self.assertTrue(session.emergency_latch)

    def test_emergency_overrides_successful_recovery_check(self):
        steps = load_case("safe-recovery.json")["steps"]
        session = ControllerSession("SLEEP_HALT", False)
        for i, step in enumerate(steps[:4]):
            session.evaluate_step(step, continuous=i > 0)
        self.assertEqual(session.state, "RECOVERY_CHECK")
        session.report_recovery_result(session.attempt_id, "PASSED")

        step = copy.deepcopy(steps[5])
        step["battery_state"]["emergency_stop_requested"] = True
        step["mode_transition"].update({
            "to_state": "SLEEP_HALT",
            "reason_code": "HALT_REQUIRED",
            "halt_causes": ["EMERGENCY_STOP_REQUESTED"],
        })
        self.assert_halted(session, step, admission="NOT_REQUESTED")
        self.assertTrue(session.emergency_latch)
        self.assertTrue(session.rearm_required)

    def test_latch_survives_request_withdrawal_and_false_input(self):
        session = self.latched_session()
        step = load_case("emergency-halt.json")["steps"][2]
        step["battery_state"]["emergency_latch"] = False
        self.assert_halted(session, step, admission="NOT_REQUESTED")
        self.assertTrue(session.emergency_latch)

    def test_full_charge_and_recovery_authorization_cannot_clear_latch(self):
        session = self.latched_session()
        step = load_case("emergency-halt.json")["steps"][3]
        step["battery_state"]["emergency_latch"] = False
        self.assert_halted(session, step)
        self.assertTrue(session.emergency_latch)

    def test_simulated_restart_preserves_latch(self):
        session = self.latched_session()
        session.restart()
        self.assertTrue(session.emergency_latch)
        self.assertIsNone(session.clock_id)
        self.assertIsNone(session.last_ms)
        self.assertTrue(session.rearm_required)
        self.assert_halted(
            session, load_case("emergency-halt.json")["steps"][3]
        )

    def test_unknown_persisted_latch_fails_closed(self):
        for state in ("BOOT_CHECK", "NORMAL", "SLEEP_HALT"):
            with self.subTest(state=state):
                session = ControllerSession(state, None)
                self.assertEqual(session.state, "SLEEP_HALT")
                self.assertTrue(session.emergency_latch)

    def test_unauthorized_latch_reset_is_denied(self):
        session = self.latched_session()
        battery = load_case("emergency-halt.json")["steps"][3]["battery_state"]
        self.assertFalse(session.reset_emergency_latch(battery))
        self.assertTrue(session.emergency_latch)
        self.assertEqual(session.state, "SLEEP_HALT")

    def test_unsafe_conditions_block_authorized_reset(self):
        conditions = (
            {"emergency_stop_requested": True},
            {"external_halt_required": True},
            {"thermal_status": "CRITICAL"},
            {"power_status": "CRITICAL"},
            {"telemetry_status": "STALE"},
            {"soc_percent": 10},
            {"battery_energy_mj": 1000},
        )
        for fields in conditions:
            with self.subTest(fields=fields):
                session = self.latched_session()
                battery = load_case("emergency-halt.json")["steps"][3]["battery_state"]
                battery.update(fields)
                self.assertFalse(session.reset_emergency_latch(
                    battery, authorized=True
                ))
                self.assertTrue(session.emergency_latch)
                self.assertEqual(session.state, "SLEEP_HALT")

    def test_authorized_reset_does_not_resume_inference(self):
        session = self.latched_session()
        step = load_case("emergency-halt.json")["steps"][3]
        battery = step["battery_state"]
        self.assertTrue(session.reset_emergency_latch(battery, authorized=True))
        self.assertFalse(session.emergency_latch)
        self.assertTrue(session.rearm_required)
        self.assertEqual(session.state, "SLEEP_HALT")
        battery["emergency_latch"] = False
        self.assert_halted(session, step)

    def test_external_halt_thermal_and_power_triggers(self):
        for key, value, cause in (
            ("external_halt_required", True, "EXTERNAL_HALT_REQUIRED"),
            ("thermal_status", "CRITICAL", "CRITICAL_THERMAL"),
            ("power_status", "CRITICAL", "CRITICAL_POWER"),
        ):
            with self.subTest(cause=cause):
                session = ControllerSession("NORMAL", False)
                step = halt_event(causes=(cause,))
                step["battery_state"].update({
                    "emergency_stop_requested": False, key: value,
                })
                self.assert_halted(session, step)
                self.assertFalse(session.emergency_latch)

    def test_multiple_halt_causes_are_recorded(self):
        session = ControllerSession("NORMAL", False)
        step = halt_event(causes=(
            "EMERGENCY_STOP_REQUESTED", "CRITICAL_THERMAL",
            "EXTERNAL_HALT_REQUIRED",
        ))
        step["battery_state"].update({
            "thermal_status": "CRITICAL",
            "external_halt_required": True,
        })
        self.assert_halted(session, step)
        self.assertTrue(session.emergency_latch)

    def test_low_soc_and_reserve_boundary_require_halt(self):
        for soc, remaining, causes in (
            (10, 1000, ("SOC_AT_OR_BELOW_HALT", "SAFETY_RESERVE_REACHED")),
            (50, 1000, ("SAFETY_RESERVE_REACHED",)),
        ):
            with self.subTest(soc=soc):
                session = ControllerSession("NORMAL", False)
                step = halt_event(causes=causes)
                step["battery_state"].update({
                    "soc_percent": soc, "battery_energy_mj": remaining,
                    "emergency_stop_requested": False,
                })
                step["reasoning_budget"].update({
                    "battery_energy_mj": remaining,
                    "reasoning_budget_mj": 0, "available_energy_mj": 0,
                })
                self.assert_halted(session, step)

    def test_invalid_or_unknown_telemetry_requires_halt(self):
        for status in ("INVALID", "STALE", "UNKNOWN"):
            with self.subTest(status=status):
                session = ControllerSession("NORMAL", False)
                step = halt_event(causes=("INVALID_TELEMETRY",))
                step["battery_state"].update({
                    "telemetry_status": status,
                    "emergency_stop_requested": False,
                    "soc_percent": None, "battery_energy_mj": None,
                    "power_status": "UNKNOWN", "thermal_status": "UNKNOWN",
                })
                step["reasoning_budget"] = None
                step["task_requirements"] = None
                self.assert_halted(session, step, admission="NOT_REQUESTED")

    def test_no_permitted_mode_requires_halt(self):
        session = ControllerSession("NORMAL", False)
        step = halt_event(causes=("NO_PERMITTED_MODE",))
        step["battery_state"].update({
            "emergency_stop_requested": False,
            "mode_permissions": {
                "HIGH_POWER": False, "NORMAL": False, "ECO_REUSE": False,
            },
        })
        self.assert_halted(session, step)

    def test_invalid_transition_cannot_override_halt(self):
        session = ControllerSession("NORMAL", False)
        step = halt_event()
        step["mode_transition"].update({
            "to_state": "HIGH_POWER",
            "reason_code": "UPWARD_ELIGIBLE",
            "halt_causes": [],
            "eligibility_elapsed_ms": 30000,
        })
        self.assertEqual(session.evaluate_step(step), {
            "next_state": "SLEEP_HALT",
            "admission_decision": "HALT",
            "error_code": "INVALID_TRANSITION",
        })
        self.assertEqual(session.state, "SLEEP_HALT")
        self.assertTrue(session.emergency_latch)

    def test_malformed_battery_cannot_erase_stop_request(self):
        session = ControllerSession("NORMAL", False)
        step = halt_event()
        step["battery_state"]["soc_percent"] = 101
        with self.assertRaises(ControllerError):
            session.evaluate_step(step)
        self.assertEqual(session.state, "SLEEP_HALT")
        self.assertTrue(session.emergency_latch)

    def test_budget_validation_failure_cannot_erase_halt(self):
        session = ControllerSession("NORMAL", False)
        step = halt_event()
        step["reasoning_budget"]["available_energy_mj"] += 1
        with self.assertRaises(ControllerError) as ctx:
            session.evaluate_step(step)
        self.assertEqual(ctx.exception.code, "BUDGET_MISMATCH")
        self.assertEqual(session.state, "SLEEP_HALT")
        self.assertTrue(session.emergency_latch)


class CheckpointSafetyTests(unittest.TestCase):
    def setUp(self):
        self.guards = {
            "immediate_cutoff": False,
            "telemetry_valid": True,
            "policy_authorized": True,
            "available_safety_mj": 1000,
            "minimum_safety_mj": 600,
            "checkpoint_mj": 400,
            "timeout_ms": 100,
        }

    def permitted(self, **changes):
        return checkpoint_permitted(**(self.guards | changes))

    def test_checkpoint_exact_budget_boundary(self):
        self.assertTrue(self.permitted())
        self.assertFalse(self.permitted(checkpoint_mj=401))

    def test_checkpoint_never_delays_immediate_cutoff(self):
        self.assertFalse(self.permitted(immediate_cutoff=True))
        self.assertFalse(self.permitted(immediate_cutoff=True, checkpoint_mj=0))

    def test_checkpoint_requires_valid_telemetry_and_authorization(self):
        self.assertFalse(self.permitted(telemetry_valid=False))
        self.assertFalse(self.permitted(policy_authorized=False))

    def test_checkpoint_preserves_minimum_safety_energy(self):
        self.assertFalse(self.permitted(
            available_safety_mj=599, checkpoint_mj=0
        ))
        self.assertFalse(self.permitted(
            available_safety_mj=600, checkpoint_mj=1
        ))
        self.assertTrue(self.permitted(
            available_safety_mj=600, checkpoint_mj=0
        ))

    def test_checkpoint_requires_positive_timeout(self):
        self.assertFalse(self.permitted(timeout_ms=0))
        self.assertTrue(self.permitted(timeout_ms=1))

    def test_checkpoint_rejects_invalid_numeric_inputs(self):
        for field in (
            "available_safety_mj", "minimum_safety_mj",
            "checkpoint_mj", "timeout_ms",
        ):
            for value in (-1, 1.5, True, None):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ControllerError) as ctx:
                        self.permitted(**{field: value})
                    self.assertEqual(ctx.exception.code, "INVALID_ENERGY")


if __name__ == "__main__":
    unittest.main()
