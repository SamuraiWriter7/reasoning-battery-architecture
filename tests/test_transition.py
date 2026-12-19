"""RBA Phase 1 unit tests: mode selection, degradation, and halt."""

import copy
import itertools
import json
import unittest
from pathlib import Path

from scripts.controller import (
    ControllerError,
    decide_mode,
    evaluate_step,
    schema_validator,
    validate_transition,
)


ROOT = Path(__file__).resolve().parents[1]
STATES = (
    "BOOT_CHECK", "HIGH_POWER", "NORMAL", "ECO_REUSE",
    "SLEEP_HALT", "RECOVERY_CHECK",
)
REASONS = (
    "BOOT_SELECTION", "REQUIRED_DEGRADATION", "UPWARD_ELIGIBLE",
    "HALT_REQUIRED", "RECOVERY_ENTRY", "RECOVERY_PASSED",
    "RECOVERY_FAILED",
)


def load_step(filename, index=0):
    data = json.loads((ROOT / "examples" / filename).read_text(encoding="utf-8"))
    return copy.deepcopy(data["steps"][index])


def transition_record(battery, target, reason, causes=(), elapsed=None):
    return {
        "schema_version": "0.1",
        "transition_id": "TEST-TRANSITION-001",
        "snapshot_id": battery["snapshot_id"],
        "profile_id": "rba-default-v0.1",
        "from_state": battery["state"],
        "to_state": target,
        "reason_code": reason,
        "halt_causes": list(causes),
        "clock_id": battery["clock_id"],
        "monotonic_ms": battery["monotonic_ms"],
        "eligibility_elapsed_ms": elapsed,
    }


class ModeDecisionTests(unittest.TestCase):
    def setUp(self):
        self.battery = load_step("normal-inference.json", 1)["battery_state"]

    def test_boot_selection_boundaries(self):
        for soc, target in (
            (100, "HIGH_POWER"), (85, "HIGH_POWER"), (84, "NORMAL"),
            (48, "NORMAL"), (47, "ECO_REUSE"), (11, "ECO_REUSE"),
            (10, "SLEEP_HALT"), (0, "SLEEP_HALT"),
        ):
            with self.subTest(soc=soc):
                b = self.battery | {"state": "BOOT_CHECK", "soc_percent": soc}
                d = decide_mode(b)
                self.assertEqual(d.next_state, target)
                self.assertEqual(d.reason_code,
                                 "HALT_REQUIRED" if soc <= 10 else "BOOT_SELECTION")

    def test_boot_respects_mode_permissions(self):
        b = self.battery | {
            "state": "BOOT_CHECK", "soc_percent": 90,
            "mode_permissions": {
                "HIGH_POWER": False, "NORMAL": True, "ECO_REUSE": True
            },
        }
        self.assertEqual(decide_mode(b).next_state, "NORMAL")
        b["mode_permissions"]["NORMAL"] = False
        self.assertEqual(decide_mode(b).next_state, "ECO_REUSE")

    def test_high_power_downward_boundaries(self):
        for soc, target in (
            (80, "HIGH_POWER"), (79, "NORMAL"), (40, "NORMAL"),
            (39, "ECO_REUSE"), (30, "ECO_REUSE"),
            (11, "ECO_REUSE"), (10, "SLEEP_HALT"),
        ):
            with self.subTest(soc=soc):
                d = decide_mode(self.battery | {
                    "state": "HIGH_POWER", "soc_percent": soc
                })
                self.assertEqual(d.next_state, target)

    def test_normal_downward_boundaries(self):
        for soc, target in (
            (40, "NORMAL"), (39, "ECO_REUSE"),
            (11, "ECO_REUSE"), (10, "SLEEP_HALT"),
        ):
            with self.subTest(soc=soc):
                self.assertEqual(decide_mode(self.battery | {
                    "state": "NORMAL", "soc_percent": soc
                }).next_state, target)

    def test_direct_degradation_ignores_dwell_timer(self):
        b = self.battery | {
            "state": "HIGH_POWER", "soc_percent": 30,
            "upward_eligible_since_ms": self.battery["monotonic_ms"],
        }
        d = decide_mode(b)
        self.assertEqual((d.next_state, d.reason_code),
                         ("ECO_REUSE", "REQUIRED_DEGRADATION"))

    def test_power_restriction_requires_degradation(self):
        b = self.battery | {
            "state": "HIGH_POWER", "soc_percent": 95, "power_status": "LIMITED",
            "mode_permissions": {
                "HIGH_POWER": False, "NORMAL": True, "ECO_REUSE": True
            },
        }
        self.assertEqual(decide_mode(b).next_state, "NORMAL")

    def test_no_permitted_lower_mode_halts(self):
        b = self.battery | {
            "state": "NORMAL", "soc_percent": 30,
            "mode_permissions": {
                "HIGH_POWER": True, "NORMAL": True, "ECO_REUSE": False
            },
        }
        d = decide_mode(b)
        self.assertEqual(d.next_state, "SLEEP_HALT")
        self.assertIn("NO_PERMITTED_MODE", d.halt_causes)

    def test_emergency_stop_from_every_state(self):
        for state in STATES:
            with self.subTest(state=state):
                d = decide_mode(self.battery | {
                    "state": state, "soc_percent": 95,
                    "emergency_stop_requested": True,
                })
                self.assertEqual(d.next_state, "SLEEP_HALT")
                self.assertIn("EMERGENCY_STOP_REQUESTED", d.halt_causes)
                self.assertEqual(d.reason_code,
                                 None if state == "SLEEP_HALT" else "HALT_REQUIRED")

    def test_safety_conditions_override_mode_selection(self):
        conditions = (
            ({"emergency_latch": True}, "EMERGENCY_LATCH_ACTIVE"),
            ({"external_halt_required": True}, "EXTERNAL_HALT_REQUIRED"),
            ({"power_status": "CRITICAL"}, "CRITICAL_POWER"),
            ({"thermal_status": "CRITICAL"}, "CRITICAL_THERMAL"),
            ({"battery_energy_mj": 2000}, "SAFETY_RESERVE_REACHED"),
            ({"soc_percent": 10}, "SOC_AT_OR_BELOW_HALT"),
        )
        for fields, cause in conditions:
            with self.subTest(cause=cause):
                d = decide_mode(self.battery | fields)
                self.assertEqual(d.next_state, "SLEEP_HALT")
                self.assertIn(cause, d.halt_causes)

    def test_multiple_halt_causes_are_preserved(self):
        d = decide_mode(self.battery | {
            "emergency_stop_requested": True, "thermal_status": "CRITICAL",
            "battery_energy_mj": 2000,
        })
        self.assertEqual(d.next_state, "SLEEP_HALT")
        self.assertEqual(set(d.halt_causes), {
            "EMERGENCY_STOP_REQUESTED", "CRITICAL_THERMAL",
            "SAFETY_RESERVE_REACHED",
        })

    def test_invalid_or_stale_telemetry_halts(self):
        for status in ("STALE", "INVALID", "UNKNOWN"):
            with self.subTest(status=status):
                d = decide_mode(self.battery | {
                    "telemetry_status": status, "soc_percent": None,
                    "battery_energy_mj": None, "power_status": "UNKNOWN",
                    "thermal_status": "UNKNOWN",
                })
                self.assertEqual(d.next_state, "SLEEP_HALT")
                self.assertIn("INVALID_TELEMETRY", d.halt_causes)

    def test_malformed_battery_record_is_rejected(self):
        with self.assertRaises(ControllerError) as ctx:
            decide_mode(self.battery | {"soc_percent": 101})
        self.assertEqual(ctx.exception.code, "INVALID_RECORD")

    def test_phase1_upward_escalation_disabled(self):
        for state in ("ECO_REUSE", "NORMAL"):
            with self.subTest(state=state):
                d = decide_mode(self.battery | {
                    "state": state, "soc_percent": 95,
                    "monotonic_ms": 60000, "upward_eligible_since_ms": 0,
                })
                self.assertEqual((d.next_state, d.reason_code), (state, None))

    def test_phase1_recovery_entry_disabled(self):
        d = decide_mode(self.battery | {
            "state": "SLEEP_HALT", "soc_percent": 95,
            "monotonic_ms": 60000, "recovery_eligible_since_ms": 0,
            "recovery_authorized": True,
        })
        self.assertEqual((d.next_state, d.reason_code), ("SLEEP_HALT", None))

    def test_phase1_recovery_check_cannot_restart_inference(self):
        d = decide_mode(self.battery | {
            "state": "RECOVERY_CHECK", "soc_percent": 95,
            "recovery_authorized": True, "recovery_check_status": "PASSED",
        })
        self.assertEqual((d.next_state, d.reason_code),
                         ("SLEEP_HALT", "RECOVERY_FAILED"))

    def test_charging_does_not_bypass_emergency_latch(self):
        d = decide_mode(self.battery | {
            "state": "SLEEP_HALT", "soc_percent": 100,
            "emergency_latch": True, "recovery_authorized": True,
        })
        self.assertEqual(d.next_state, "SLEEP_HALT")
        self.assertIn("EMERGENCY_LATCH_ACTIVE", d.halt_causes)


class TransitionRecordTests(unittest.TestCase):
    def setUp(self):
        self.step = load_step("normal-inference.json")
        self.battery = self.step["battery_state"]

    def test_valid_boot_transition(self):
        decision = decide_mode(self.battery)
        validate_transition(self.battery, self.step["mode_transition"], decision)
        self.assertEqual(evaluate_step(self.step), {
            "next_state": "NORMAL", "admission_decision": "NOT_REQUESTED"
        })

    def test_missing_required_transition(self):
        with self.assertRaises(ControllerError) as ctx:
            validate_transition(self.battery, None, decide_mode(self.battery))
        self.assertEqual(ctx.exception.code, "MISSING_TRANSITION")

    def test_wrong_snapshot_rejected(self):
        record = self.step["mode_transition"] | {"snapshot_id": "WRONG"}
        with self.assertRaises(ControllerError) as ctx:
            validate_transition(self.battery, record, decide_mode(self.battery))
        self.assertEqual(ctx.exception.code, "SNAPSHOT_MISMATCH")

    def test_wrong_clock_or_time_rejected(self):
        for fields in ({"clock_id": "WRONG"}, {"monotonic_ms": 100}):
            with self.subTest(fields=fields):
                record = self.step["mode_transition"] | fields
                with self.assertRaises(ControllerError) as ctx:
                    validate_transition(self.battery, record, decide_mode(self.battery))
                self.assertEqual(ctx.exception.code, "SNAPSHOT_MISMATCH")

    def test_unknown_profile_rejected(self):
        record = self.step["mode_transition"] | {"profile_id": "WRONG"}
        with self.assertRaises(ControllerError) as ctx:
            validate_transition(self.battery, record, decide_mode(self.battery))
        self.assertEqual(ctx.exception.code, "INVALID_PROFILE")

    def test_structurally_valid_but_wrong_boot_target_rejected(self):
        record = self.step["mode_transition"] | {"to_state": "HIGH_POWER"}
        schema_validator("mode-transition").validate(record)
        with self.assertRaises(ControllerError) as ctx:
            validate_transition(self.battery, record, decide_mode(self.battery))
        self.assertEqual(ctx.exception.code, "INVALID_TRANSITION")

    def test_no_transition_when_state_is_unchanged(self):
        step = load_step("normal-inference.json", 1)
        battery = step["battery_state"]
        validate_transition(battery, None, decide_mode(battery))
        self.assertEqual(evaluate_step(step)["next_state"], "NORMAL")

    def test_invalid_recovery_bypass_fixture(self):
        step = load_step("invalid-transition.json")
        before = copy.deepcopy(step)
        self.assertEqual(evaluate_step(step), {
            "next_state": "SLEEP_HALT",
            "admission_decision": "NOT_REQUESTED",
            "error_code": "INVALID_TRANSITION",
        })
        self.assertEqual(step, before)

    def test_recovery_entry_edge_is_structurally_valid_only(self):
        step = load_step("invalid-transition.json")
        record = step["mode_transition"] | {"to_state": "RECOVERY_CHECK"}
        schema_validator("mode-transition").validate(record)
        with self.assertRaises(ControllerError) as ctx:
            validate_transition(
                step["battery_state"], record, decide_mode(step["battery_state"])
            )
        self.assertEqual(ctx.exception.code, "INVALID_TRANSITION")

    def test_invalid_escalation_cannot_override_required_halt(self):
        step = load_step("normal-inference.json", 1)
        b = step["battery_state"]
        b["emergency_stop_requested"] = True
        step["mode_transition"] = transition_record(
            b, "HIGH_POWER", "UPWARD_ELIGIBLE", elapsed=30000
        )
        self.assertEqual(evaluate_step(step), {
            "next_state": "SLEEP_HALT",
            "admission_decision": "HALT",
            "error_code": "INVALID_TRANSITION",
        })

    def test_exhaustive_transition_topology(self):
        expected = {
            ("BOOT_CHECK", target, "BOOT_SELECTION")
            for target in ("HIGH_POWER", "NORMAL", "ECO_REUSE")
        }
        expected.update({
            ("HIGH_POWER", "NORMAL", "REQUIRED_DEGRADATION"),
            ("HIGH_POWER", "ECO_REUSE", "REQUIRED_DEGRADATION"),
            ("NORMAL", "ECO_REUSE", "REQUIRED_DEGRADATION"),
            ("ECO_REUSE", "NORMAL", "UPWARD_ELIGIBLE"),
            ("NORMAL", "HIGH_POWER", "UPWARD_ELIGIBLE"),
            ("SLEEP_HALT", "RECOVERY_CHECK", "RECOVERY_ENTRY"),
            ("RECOVERY_CHECK", "ECO_REUSE", "RECOVERY_PASSED"),
            ("RECOVERY_CHECK", "SLEEP_HALT", "RECOVERY_FAILED"),
        })
        expected.update(
            (source, "SLEEP_HALT", "HALT_REQUIRED")
            for source in STATES if source != "SLEEP_HALT"
        )
        validator = schema_validator("mode-transition")
        accepted = set()
        for source, target, reason in itertools.product(STATES, STATES, REASONS):
            record = transition_record(
                self.battery | {"state": source}, target, reason,
                causes=("EXTERNAL_HALT_REQUIRED",) if reason == "HALT_REQUIRED" else (),
                elapsed=30000 if reason in ("UPWARD_ELIGIBLE", "RECOVERY_ENTRY") else None,
            )
            if validator.is_valid(record):
                accepted.add((source, target, reason))
        self.assertEqual(accepted, expected)
        self.assertEqual(len(accepted), 16)

    def test_halt_requires_cause(self):
        record = transition_record(self.battery, "SLEEP_HALT", "HALT_REQUIRED")
        self.assertFalse(schema_validator("mode-transition").is_valid(record))

    def test_halt_does_not_require_dwell_time(self):
        record = transition_record(
            self.battery, "SLEEP_HALT", "HALT_REQUIRED",
            causes=("EMERGENCY_STOP_REQUESTED",)
        )
        schema_validator("mode-transition").validate(record)
        self.assertIsNone(record["eligibility_elapsed_ms"])

    def test_upward_transition_requires_elapsed_time_field(self):
        battery = self.battery | {"state": "NORMAL"}
        record = transition_record(battery, "HIGH_POWER", "UPWARD_ELIGIBLE")
        self.assertFalse(schema_validator("mode-transition").is_valid(record))


if __name__ == "__main__":
    unittest.main()
