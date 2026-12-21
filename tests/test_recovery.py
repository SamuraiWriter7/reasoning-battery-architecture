"""RBA Phase 2: safe recovery and independent task readmission."""

import copy
import json
import unittest
from pathlib import Path

from scripts.controller import (
    ControllerError,
    ControllerSession,
    decide_mode,
    evaluate_scenario,
)


ROOT = Path(__file__).resolve().parents[1]


def load_case():
    return json.loads(
        (ROOT / "examples" / "safe-recovery.json").read_text(encoding="utf-8")
    )


def event(index, *, ms=None, battery_changes=None):
    """Clone a fixture event; synchronize its record and budget references."""
    step = load_case()["steps"][index]
    battery = step["battery_state"]
    if ms is not None:
        battery["monotonic_ms"] = ms
    if battery_changes:
        battery.update(battery_changes)
    budget = step["reasoning_budget"]
    for key in ("snapshot_id", "battery_energy_mj", "safety_reserve_mj",
                "committed_energy_mj"):
        budget[key] = battery[key]
    ordinary = max(0, budget["battery_energy_mj"] - budget["safety_reserve_mj"])
    committed = budget["committed_energy_mj"]
    budget.update({
        "reasoning_budget_mj": ordinary,
        "available_energy_mj": max(0, ordinary - committed),
        "commitment_deficit_mj": max(0, committed - ordinary),
        "allocations": (
            [{"task_id": "REC-COMMIT", "remaining_energy_mj": committed}]
            if committed else []
        ),
    })
    transition = step["mode_transition"]
    if transition is not None:
        for key in ("snapshot_id", "clock_id", "monotonic_ms"):
            transition[key] = battery[key]
    return step


def failure_event(*, ms=33000, changes=None):
    step = event(5, ms=ms, battery_changes=changes)
    step["mode_transition"].update({
        "to_state": "SLEEP_HALT",
        "reason_code": "RECOVERY_FAILED",
        "halt_causes": [],
        "eligibility_elapsed_ms": None,
    })
    return step


class RecoveryTests(unittest.TestCase):
    def assert_step(self, session, step, state, admission="NOT_REQUESTED",
                    *, continuous=True):
        before = copy.deepcopy(step)
        self.assertEqual(session.evaluate_step(step, continuous=continuous), {
            "next_state": state,
            "admission_decision": admission,
        })
        self.assertEqual(session.state, state)
        self.assertEqual(step, before)

    def pending_session(self):
        session = ControllerSession("SLEEP_HALT", False)
        for i in range(3):
            self.assert_step(session, event(i), "SLEEP_HALT",
                             continuous=i > 0)
        self.assert_step(session, event(3), "RECOVERY_CHECK")
        self.assertEqual(session.recovery_status, "PENDING")
        self.assertIsNotNone(session.attempt_id)
        return session

    def assert_failed(self, session, step, *, continuous=True):
        self.assert_step(session, step, "SLEEP_HALT", continuous=continuous)
        self.assertIsNone(session.recovery_since)
        self.assertIsNone(session.recovery_started)
        self.assertIsNone(session.attempt_id)
        self.assertIsNone(session.upward_since)
        self.assertEqual(session.recovery_status, "NOT_STARTED")
        self.assertTrue(session.rearm_required)

    def test_published_safe_recovery_fixture(self):
        case = load_case()
        expected = [
            ("SLEEP_HALT", "NOT_REQUESTED"),
            ("SLEEP_HALT", "NOT_REQUESTED"),
            ("SLEEP_HALT", "NOT_REQUESTED"),
            ("RECOVERY_CHECK", "NOT_REQUESTED"),
            ("RECOVERY_CHECK", "HOLD"),
            ("ECO_REUSE", "NOT_REQUESTED"),
            ("ECO_REUSE", "ADMIT"),
        ]
        results = [
            {"next_state": state, "admission_decision": admission}
            for state, admission in expected
        ]
        self.assertEqual([s["expected"] for s in case["steps"]], results)
        before = copy.deepcopy(case)
        self.assertEqual(evaluate_scenario(case), results)
        self.assertEqual(case, before)

    def test_recovery_threshold_and_millisecond_boundary(self):
        session = ControllerSession("SLEEP_HALT", False)
        self.assert_step(session, event(0), "SLEEP_HALT")
        self.assertIsNone(session.recovery_since)
        self.assert_step(session, event(1), "SLEEP_HALT")
        self.assertEqual(session.recovery_since, 1000)
        self.assert_step(session, event(2, ms=30999), "SLEEP_HALT")
        self.assert_step(session, event(3), "RECOVERY_CHECK")

    def test_full_charge_without_authorization_cannot_recover(self):
        session = ControllerSession("SLEEP_HALT", False)
        changes = {
            "soc_percent": 100, "battery_energy_mj": 10000,
            "recovery_authorized": False,
        }
        for now in (1000, 61000):
            self.assert_step(session, event(
                1, ms=now, battery_changes=changes,
            ), "SLEEP_HALT")
        self.assertIsNone(session.recovery_since)

    def test_active_latch_prevents_recovery(self):
        session = ControllerSession("SLEEP_HALT", True)
        for now in (1000, 61000):
            self.assert_step(session, event(
                1, ms=now, battery_changes={"soc_percent": 100},
            ), "SLEEP_HALT")
        self.assertTrue(session.emergency_latch)
        self.assertIsNone(session.recovery_since)

    def test_unpermitted_eco_or_commitment_deficit_blocks_recovery(self):
        conditions = (
            {"mode_permissions": {
                "HIGH_POWER": True, "NORMAL": True, "ECO_REUSE": False,
            }},
            {"committed_energy_mj": 501},
        )
        for changes in conditions:
            with self.subTest(changes=changes):
                session = ControllerSession("SLEEP_HALT", False)
                for now in (1000, 61000):
                    self.assert_step(session, event(
                        1, ms=now, battery_changes=changes,
                    ), "SLEEP_HALT")
                self.assertIsNone(session.recovery_since)

    def test_lost_soc_or_authorization_resets_stability_timer(self):
        for changes in ({"soc_percent": 14}, {"recovery_authorized": False}):
            with self.subTest(changes=changes):
                session = ControllerSession("SLEEP_HALT", False)
                self.assert_step(session, event(1), "SLEEP_HALT")
                self.assert_step(session, event(
                    1, ms=30000, battery_changes=changes,
                ), "SLEEP_HALT")
                self.assertIsNone(session.recovery_since)
                self.assert_step(session, event(1, ms=31000), "SLEEP_HALT")
                self.assert_step(session, event(2, ms=60999), "SLEEP_HALT")
                self.assert_step(session, event(3, ms=61000), "RECOVERY_CHECK")

    def test_untrusted_interval_and_clock_change_reset_stability(self):
        for clock, continuous in (
            ("RBA-REC-C001", False), ("NEW-CLOCK", True),
        ):
            with self.subTest(clock=clock, continuous=continuous):
                session = ControllerSession("SLEEP_HALT", False)
                self.assert_step(session, event(1), "SLEEP_HALT")
                self.assert_step(session, event(
                    1, ms=31000, battery_changes={"clock_id": clock},
                ), "SLEEP_HALT", continuous=continuous)
                self.assertEqual(session.recovery_since, 31000)
                self.assert_step(session, event(
                    3, ms=61000, battery_changes={"clock_id": clock},
                ), "RECOVERY_CHECK")

    def test_forged_snapshot_timer_cannot_create_recovery_history(self):
        session = ControllerSession("SLEEP_HALT", False)
        step = event(1, ms=60000, battery_changes={
            "recovery_eligible_since_ms": 0,
        })
        self.assert_step(session, step, "SLEEP_HALT")
        self.assertEqual(session.recovery_since, 60000)
        self.assertEqual(decide_mode(step["battery_state"]).next_state,
                         "SLEEP_HALT")

    def test_pending_recovery_holds_even_a_budgeted_task(self):
        session = self.pending_session()
        self.assert_step(session, event(4), "RECOVERY_CHECK", "HOLD")
        self.assertEqual(session.recovery_status, "PENDING")

    def test_passed_recovery_does_not_automatically_resume_task(self):
        session = self.pending_session()
        self.assert_step(session, event(4), "RECOVERY_CHECK", "HOLD")
        session.report_recovery_result(session.attempt_id, "PASSED")
        self.assert_step(session, event(5), "ECO_REUSE")
        self.assertIsNone(session.attempt_id)
        self.assertIsNone(session.recovery_since)
        self.assertIsNone(session.upward_since)
        self.assert_step(session, event(6), "ECO_REUSE", "ADMIT")

    def test_recovery_at_high_soc_enters_eco_only(self):
        session = ControllerSession("SLEEP_HALT", False)
        changes = {"soc_percent": 95, "battery_energy_mj": 9500}
        self.assert_step(session, event(1, battery_changes=changes), "SLEEP_HALT")
        self.assert_step(session, event(3, battery_changes=changes),
                         "RECOVERY_CHECK")
        session.report_recovery_result(session.attempt_id, "PASSED")
        self.assert_step(session, event(5, battery_changes=changes), "ECO_REUSE")
        self.assertIsNone(session.upward_since)

    def test_failed_check_clears_attempt(self):
        session = self.pending_session()
        session.report_recovery_result(session.attempt_id, "FAILED")
        self.assert_failed(session, failure_event(changes={
            "recovery_check_status": "FAILED",
        }))

    def test_lost_recovery_guards_force_halt(self):
        conditions = (
            {"recovery_authorized": False},
            {"soc_percent": 14},
            {"committed_energy_mj": 501},
            {"mode_permissions": {
                "HIGH_POWER": True, "NORMAL": True, "ECO_REUSE": False,
            }},
        )
        for changes in conditions:
            with self.subTest(changes=changes):
                session = self.pending_session()
                session.report_recovery_result(session.attempt_id, "PASSED")
                self.assert_failed(session, failure_event(changes=changes))

    def test_timeout_boundary_overrides_success(self):
        session = self.pending_session()
        self.assert_step(session, event(4, ms=90999), "RECOVERY_CHECK", "HOLD")
        session.report_recovery_result(session.attempt_id, "PASSED")
        self.assert_failed(session, failure_event(ms=91000))

    def test_result_before_timeout_is_accepted(self):
        session = self.pending_session()
        session.report_recovery_result(session.attempt_id, "PASSED")
        self.assert_step(session, event(5, ms=90999), "ECO_REUSE")

    def test_discontinuous_recovery_cannot_pass(self):
        session = self.pending_session()
        session.report_recovery_result(session.attempt_id, "PASSED")
        self.assert_failed(session, failure_event(), continuous=False)

    def test_unreported_passed_status_cannot_resume(self):
        session = self.pending_session()
        self.assert_failed(session, failure_event())

    def test_invalid_and_repeated_recovery_results_are_rejected(self):
        session = self.pending_session()
        for attempt, status in (
            (session.attempt_id + 1, "PASSED"),
            (session.attempt_id, "PENDING"),
        ):
            with self.subTest(attempt=attempt, status=status):
                with self.assertRaises(ControllerError) as ctx:
                    session.report_recovery_result(attempt, status)
                self.assertEqual(ctx.exception.code, "INVALID_RECOVERY_RESULT")
                self.assertEqual(session.recovery_status, "PENDING")
        session.report_recovery_result(session.attempt_id, "PASSED")
        with self.assertRaises(ControllerError):
            session.report_recovery_result(session.attempt_id, "FAILED")

    def test_retry_requires_renewed_authorization_and_fresh_attempt(self):
        session = self.pending_session()
        old_attempt = session.attempt_id
        session.report_recovery_result(old_attempt, "FAILED")
        self.assert_failed(session, failure_event(changes={
            "recovery_check_status": "FAILED",
        }))
        self.assert_step(session, event(1, ms=34000), "SLEEP_HALT")
        self.assert_step(session, event(1, ms=64000), "SLEEP_HALT")
        self.assertIsNone(session.recovery_since)
        self.assert_step(session, event(1, ms=65000, battery_changes={
            "recovery_authorized": False,
        }), "SLEEP_HALT")
        self.assert_step(session, event(1, ms=66000), "SLEEP_HALT")
        self.assert_step(session, event(3, ms=96000), "RECOVERY_CHECK")
        self.assertNotEqual(session.attempt_id, old_attempt)
        with self.assertRaises(ControllerError):
            session.report_recovery_result(old_attempt, "PASSED")

    def test_restart_invalidates_pending_attempt(self):
        session = self.pending_session()
        old_attempt = session.attempt_id
        session.restart()
        self.assertEqual(session.state, "SLEEP_HALT")
        self.assertIsNone(session.attempt_id)
        self.assertTrue(session.rearm_required)
        with self.assertRaises(ControllerError):
            session.report_recovery_result(old_attempt, "PASSED")

    def test_direct_halt_to_high_power_record_rejected(self):
        session = ControllerSession("SLEEP_HALT", False)
        self.assert_step(session, event(1), "SLEEP_HALT")
        step = event(3)
        step["mode_transition"]["to_state"] = "HIGH_POWER"
        result = session.evaluate_step(step, continuous=True)
        self.assertEqual(result["error_code"], "INVALID_TRANSITION")
        self.assertEqual(result["next_state"], "SLEEP_HALT")

    def test_readmission_rechecks_task_authorization_and_budget(self):
        for changes, expected in (
            ({"authorized": False}, "ABORT"),
            ({"required_mode": "NORMAL"}, "HOLD"),
            ({"verification_plan_valid": False}, "HOLD"),
        ):
            with self.subTest(changes=changes):
                session = self.pending_session()
                session.report_recovery_result(session.attempt_id, "PASSED")
                self.assert_step(session, event(5), "ECO_REUSE")
                step = event(6)
                step["task_requirements"].update(changes)
                self.assert_step(session, step, "ECO_REUSE", expected)

        session = self.pending_session()
        session.report_recovery_result(session.attempt_id, "PASSED")
        self.assert_step(session, event(5), "ECO_REUSE")
        step = event(6, battery_changes={"committed_energy_mj": 300})
        self.assert_step(session, step, "ECO_REUSE", "HOLD")


if __name__ == "__main__":
    unittest.main()
