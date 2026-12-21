"""RBA v0.1.0 - Phase 2 integration validator."""

import copy
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

if __package__:
    from .controller import PROFILE_ID, evaluate_scenario, evaluate_step, schema_validator
else:
    from controller import PROFILE_ID, evaluate_scenario, evaluate_step, schema_validator


ROOT = Path(__file__).resolve().parents[1]

SCHEMAS = (
    "battery-state",
    "reasoning-budget",
    "mode-transition",
)

# Required artifacts for this checkpoint. CI is configured separately.
REQUIRED_FILES = (
    "README.md",
    "specs/rba-v0.1.md",
    "specs/energy-budget-model.md",
    "specs/mode-transition-protocol.md",
    "specs/safe-halt-protocol.md",
    "specs/recovery-protocol.md",
    "schemas/battery-state.schema.json",
    "schemas/reasoning-budget.schema.json",
    "schemas/mode-transition.schema.json",
    "examples/normal-inference.json",
    "examples/insufficient-energy.json",
    "examples/invalid-transition.json",
    "examples/hysteresis-transition.json",
    "examples/emergency-halt.json",
    "examples/safe-recovery.json",
    "scripts/controller.py",
    "scripts/validate.py",
    "tests/test_budget.py",
    "tests/test_transition.py",
    "tests/test_hysteresis.py",
    "tests/test_halt.py",
    "tests/test_recovery.py",
)


def expected(state, admission="NOT_REQUESTED", error=None):
    result = {"next_state": state, "admission_decision": admission}
    if error is not None:
        result["error_code"] = error
    return result


# Independent regression expectations, not derived from fixture outputs.
CONTRACTS = {
    "normal-inference.json": (
        "RBA-EX-001", True, {
            "BOOT": expected("NORMAL"),
            "ADMISSION": expected("NORMAL", "ADMIT"),
        }
    ),
    "insufficient-energy.json": (
        "RBA-EX-002", True, {
            "INSUFFICIENT_BUDGET": expected("NORMAL", "HOLD"),
        }
    ),
    "invalid-transition.json": (
        "RBA-EX-003", False, {
            "INVALID_RECOVERY_BYPASS": expected(
                "SLEEP_HALT", error="INVALID_TRANSITION"
            ),
        }
    ),
    "hysteresis-transition.json": (
        "RBA-EX-004", True, {
            "HIGH_BOUNDARY": expected("HIGH_POWER"),
            "HIGH_DEGRADE": expected("NORMAL"),
            "NORMAL_BOUNDARY": expected("NORMAL"),
            "NORMAL_DEGRADE": expected("ECO_REUSE"),
            "ECO_HYSTERESIS": expected("ECO_REUSE"),
            "NORMAL_DWELL_START": expected("ECO_REUSE"),
            "NORMAL_DWELL_29S": expected("ECO_REUSE"),
            "NORMAL_DWELL_30S": expected("NORMAL"),
            "HIGH_DWELL_START": expected("NORMAL"),
            "HIGH_DWELL_30S": expected("HIGH_POWER"),
        }
    ),
    "emergency-halt.json": (
        "RBA-EX-005", True, {
            "UPWARD_DWELL_START": expected("NORMAL"),
            "EMERGENCY_AT_DWELL_BOUNDARY": expected("SLEEP_HALT", "HALT"),
            "REQUEST_WITHDRAWN": expected("SLEEP_HALT"),
            "FULL_CHARGE_LATCHED": expected("SLEEP_HALT", "HALT"),
        }
    ),
    "safe-recovery.json": (
        "RBA-EX-006", True, {
            "BELOW_RECOVERY_THRESHOLD": expected("SLEEP_HALT"),
            "RECOVERY_STABILITY_START": expected("SLEEP_HALT"),
            "RECOVERY_STABILITY_29S": expected("SLEEP_HALT"),
            "RECOVERY_STABILITY_30S": expected("RECOVERY_CHECK"),
            "RECOVERY_PENDING_TASK_HELD": expected("RECOVERY_CHECK", "HOLD"),
            "RECOVERY_CHECK_PASSED": expected("ECO_REUSE"),
            "TASK_READMISSION": expected("ECO_REUSE", "ADMIT"),
        }
    ),
}

# The three Phase 2 fixtures additionally pin their timing and safety inputs.
# This prevents a boundary test being weakened by changing the fixture.
TIMELINE_KEYS = (
    "soc_percent",
    "monotonic_ms",
    "upward_eligible_since_ms",
    "recovery_eligible_since_ms",
    "emergency_stop_requested",
    "emergency_latch",
    "recovery_check_status",
    "recovery_authorized",
)

TIMELINES = {
    "hysteresis-transition.json": (
        (80, 0, None, None, False, False, "NOT_STARTED", False),
        (79, 1000, None, None, False, False, "NOT_STARTED", False),
        (40, 2000, None, None, False, False, "NOT_STARTED", False),
        (39, 3000, None, None, False, False, "NOT_STARTED", False),
        (45, 4000, None, None, False, False, "NOT_STARTED", False),
        (48, 5000, 5000, None, False, False, "NOT_STARTED", False),
        (48, 34000, 5000, None, False, False, "NOT_STARTED", False),
        (48, 35000, 5000, None, False, False, "NOT_STARTED", False),
        (85, 36000, 36000, None, False, False, "NOT_STARTED", False),
        (85, 66000, 36000, None, False, False, "NOT_STARTED", False),
    ),
    "emergency-halt.json": (
        (85, 0, 0, None, False, False, "NOT_STARTED", False),
        (85, 30000, 0, None, True, False, "NOT_STARTED", False),
        (85, 31000, None, None, False, True, "NOT_STARTED", False),
        (100, 61000, None, None, False, True, "NOT_STARTED", True),
    ),
    "safe-recovery.json": (
        (14, 0, None, None, False, False, "NOT_STARTED", True),
        (15, 1000, None, 1000, False, False, "NOT_STARTED", True),
        (15, 30000, None, 1000, False, False, "NOT_STARTED", True),
        (15, 31000, None, 1000, False, False, "NOT_STARTED", True),
        (15, 32000, None, 1000, False, False, "PENDING", True),
        (15, 33000, None, 1000, False, False, "PASSED", True),
        (15, 34000, None, None, False, False, "NOT_STARTED", False),
    ),
}

INITIAL_STATES = {
    "normal-inference.json": "BOOT_CHECK",
    "insufficient-energy.json": "NORMAL",
    "invalid-transition.json": "SLEEP_HALT",
    "hysteresis-transition.json": "HIGH_POWER",
    "emergency-halt.json": "NORMAL",
    "safe-recovery.json": "SLEEP_HALT",
}

CASE_KEYS = {
    "scenario_id", "description", "profile_id", "expected_valid", "steps"
}
STEP_KEYS = {
    "step_id", "battery_state", "reasoning_budget",
    "mode_transition", "task_requirements", "expected"
}


class ValidationFailure(ValueError):
    pass


def check(condition, message):
    if not condition:
        raise ValidationFailure(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValidationFailure(f"Invalid JSON numeric constant: {value}")


def load_json(path):
    return json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
    )


def check_required_files():
    for relative_path in REQUIRED_FILES:
        path = ROOT / relative_path
        check(path.is_file() and path.stat().st_size > 0,
              f"Required file missing or empty: {relative_path}")
        print(f"[PASS] File: {relative_path}")


def validate_schemas():
    for name in SCHEMAS:
        path = ROOT / "schemas" / f"{name}.schema.json"
        schema = load_json(path)
        Draft202012Validator.check_schema(schema)
        print(f"[PASS] Schema: {path.name}")


def validate_negative_transition(step):
    """Reject the intended forbidden edge, not an unrelated malformed record."""
    transition = step["mode_transition"]
    check(isinstance(transition, dict),
          "Negative example must contain a transition record.")
    check(
        transition.get("from_state") == "SLEEP_HALT"
        and transition.get("to_state") == "HIGH_POWER"
        and transition.get("reason_code") == "RECOVERY_ENTRY",
        "Negative example does not contain the intended recovery bypass."
    )

    validator = schema_validator("mode-transition")
    errors = list(validator.iter_errors(transition))
    check(
        len(errors) == 1
        and errors[0].validator == "oneOf"
        and list(errors[0].absolute_schema_path) == ["allOf", 0, "oneOf"],
        "Negative example must fail at the transition topology only."
    )

    # Positive topology control, not proof of runtime eligibility.
    corrected = copy.deepcopy(transition)
    corrected["to_state"] = "RECOVERY_CHECK"
    validator.validate(corrected)
    print("[PASS] Negative control: recovery bypass rejected; corrected edge valid")


def validate_scenario(path):
    filename = path.name
    case = load_json(path)
    check(isinstance(case, dict) and set(case) == CASE_KEYS,
          f"{filename}: invalid scenario envelope.")
    check(filename in CONTRACTS, f"Unknown scenario: {filename}")

    scenario_id, expected_valid, expected_steps = CONTRACTS[filename]
    check(case["scenario_id"] == scenario_id, f"{filename}: incorrect scenario ID.")
    check(case["profile_id"] == PROFILE_ID, f"{filename}: unsupported profile.")
    check(case["expected_valid"] is expected_valid,
          f"{filename}: unexpected validity expectation.")
    check(isinstance(case["description"], str) and case["description"].strip(),
          f"{filename}: missing description.")

    steps = case["steps"]
    check(isinstance(steps, list) and len(steps) == len(expected_steps),
          f"{filename}: missing or extra scenario steps.")

    snapshots = set()
    transitions = set()
    previous_state = INITIAL_STATES[filename]
    previous_time = None
    previous_clock = None
    timeline = TIMELINES.get(filename)

    # Check the whole fixture before treating it as a trusted event stream.
    for index, (step, expected_id) in enumerate(zip(steps, expected_steps)):
        prefix = f"{filename}/{expected_id}"
        check(isinstance(step, dict) and set(step) == STEP_KEYS,
              f"{prefix}: invalid step envelope.")
        check(step["step_id"] == expected_id, f"{prefix}: incorrect step ID or order.")
        check(step["expected"] == expected_steps[expected_id],
              f"{prefix}: fixture expectations differ from regression contract.")

        battery = step["battery_state"]
        schema_validator("battery-state").validate(battery)
        snapshot = battery["snapshot_id"]
        check(snapshot not in snapshots, f"{prefix}: duplicate snapshot ID.")
        snapshots.add(snapshot)

        check(battery["state"] == previous_state,
              f"{prefix}: discontinuous operating state.")
        if previous_time is not None:
            check(battery["clock_id"] == previous_clock,
                  f"{prefix}: clock epoch changed unexpectedly.")
            check(battery["monotonic_ms"] > previous_time,
                  f"{prefix}: non-increasing decision time.")

        if timeline is not None:
            observed = tuple(battery[key] for key in TIMELINE_KEYS)
            check(observed == timeline[index],
                  f"{prefix}: published timeline or safety inputs changed.")

        transition = step["mode_transition"]
        if transition is not None:
            check(isinstance(transition, dict), f"{prefix}: invalid transition object.")
            transition_id = transition["transition_id"]
            check(transition_id not in transitions, f"{prefix}: duplicate transition ID.")
            transitions.add(transition_id)

        previous_state = expected_steps[expected_id]["next_state"]
        previous_time = battery["monotonic_ms"]
        previous_clock = battery["clock_id"]

    before = copy.deepcopy(case)
    if expected_valid:
        # Each case runs in its own session. Controller-owned timers and
        # latch state are evaluated across the entire trusted simulation.
        results = evaluate_scenario(case)
    else:
        # The published negative example has no trusted recovery history.
        # Verify its precise schema violation and retain stateless rejection.
        check(len(steps) == 1, f"{filename}: unexpected negative scenario length.")
        validate_negative_transition(steps[0])
        results = [evaluate_step(steps[0])]
        # Also prohibit the same bypass through the stateful simulation.
        check(evaluate_scenario(case) == results,
              f"{filename}: stateful and stateless rejection differ.")

    check(case == before, f"{filename}: controller mutated the fixture.")
    check(len(results) == len(expected_steps),
          f"{filename}: incorrect number of controller results.")

    rejected = False
    for expected_id, actual in zip(expected_steps, results):
        prefix = f"{filename}/{expected_id}"
        check(actual == expected_steps[expected_id],
              f"{prefix}: expected {expected_steps[expected_id]}, got {actual}.")
        if "error_code" in actual:
            check(not expected_valid and actual["error_code"] == "INVALID_TRANSITION",
                  f"{prefix}: unexpected rejection reason.")
            rejected = True
        print(f"[PASS] {prefix}: {json.dumps(actual, sort_keys=True)}")

    check((not rejected) is expected_valid,
          f"{filename}: scenario validity outcome mismatch.")
    return len(steps)


def main():
    try:
        print("RBA v0.1.0 - Phase 2 integration validation")
        check_required_files()
        validate_schemas()

        step_count = 0
        for filename in CONTRACTS:
            step_count += validate_scenario(ROOT / "examples" / filename)

        check(len(CONTRACTS) == 6 and step_count == 25,
              "Phase 2 scenario coverage differs from the fixed contract.")

        print(
            f"[PASS] Phase 2 integration: {len(SCHEMAS)} schemas, "
            f"{len(CONTRACTS)} scenarios, {step_count} steps."
        )
        print("[PASS] Expected negative scenario rejected for the intended reason.")
        print("[PASS] Published timelines and controller decisions match.")
        print("Scope: trusted logical simulation; unit tests run separately.")
        return 0

    except Exception as exc:
        # Unexpected exceptions are failures, never successful negative tests.
        print(f"[FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
