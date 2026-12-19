"""RBA v0.1.0 - Phase 1 integration validator."""

import copy
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

if __package__:
    from .controller import PROFILE_ID, evaluate_step, schema_validator
else:
    from controller import PROFILE_ID, evaluate_step, schema_validator


ROOT = Path(__file__).resolve().parents[1]

SCHEMAS = (
    "battery-state",
    "reasoning-budget",
    "mode-transition",
)

# Only artifacts required at this checkpoint.
# Tests, LICENSE, CI, and later-phase files are not required here.
REQUIRED_FILES = (
    "README.md",
    "specs/rba-v0.1.md",
    "specs/energy-budget-model.md",
    "specs/mode-transition-protocol.md",
    "schemas/battery-state.schema.json",
    "schemas/reasoning-budget.schema.json",
    "schemas/mode-transition.schema.json",
    "examples/normal-inference.json",
    "examples/insufficient-energy.json",
    "examples/invalid-transition.json",
    "scripts/controller.py",
    "scripts/validate.py",
)

# Independent regression expectations for the published Phase 1 examples.
# A fixture cannot turn a failing test into a pass by changing its expectations.
CONTRACTS = {
    "normal-inference.json": (
        "RBA-EX-001", True, {
            "BOOT": {
                "next_state": "NORMAL",
                "admission_decision": "NOT_REQUESTED",
            },
            "ADMISSION": {
                "next_state": "NORMAL",
                "admission_decision": "ADMIT",
            },
        }
    ),
    "insufficient-energy.json": (
        "RBA-EX-002", True, {
            "INSUFFICIENT_BUDGET": {
                "next_state": "NORMAL",
                "admission_decision": "HOLD",
            },
        }
    ),
    "invalid-transition.json": (
        "RBA-EX-003", False, {
            "INVALID_RECOVERY_BYPASS": {
                "next_state": "SLEEP_HALT",
                "admission_decision": "NOT_REQUESTED",
                "error_code": "INVALID_TRANSITION",
            },
        }
    ),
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
    """Ensure rejection is caused by the intended forbidden recovery edge."""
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

    # Positive control: change just the target state.
    corrected = copy.deepcopy(transition)
    corrected["to_state"] = "RECOVERY_CHECK"
    validator.validate(corrected)
    print("[PASS] Negative control: recovery bypass rejected; corrected edge valid")


def validate_scenario(path):
    case = load_json(path)
    check(isinstance(case, dict) and set(case) == CASE_KEYS,
          f"{path.name}: invalid scenario envelope.")

    scenario_id, expected_valid, expected_steps = CONTRACTS[path.name]
    check(case["scenario_id"] == scenario_id,
          f"{path.name}: incorrect scenario ID.")
    check(case["profile_id"] == PROFILE_ID,
          f"{path.name}: unsupported profile.")
    check(case["expected_valid"] is expected_valid,
          f"{path.name}: unexpected validity expectation.")
    check(isinstance(case["description"], str) and case["description"].strip(),
          f"{path.name}: missing description.")

    steps = case["steps"]
    check(isinstance(steps, list) and len(steps) == len(expected_steps),
          f"{path.name}: missing or extra scenario steps.")

    snapshots = set()
    transitions = set()
    previous_state = None
    previous_time = None
    previous_clock = None
    rejected = False

    for step, expected_id in zip(steps, expected_steps):
        check(isinstance(step, dict) and set(step) == STEP_KEYS,
              f"{path.name}: invalid step envelope.")
        prefix = f"{path.name}/{expected_id}"
        check(step["step_id"] == expected_id,
              f"{prefix}: incorrect step ID or step order.")
        check(step["expected"] == expected_steps[expected_id],
              f"{prefix}: fixture expectations differ from regression contract.")

        # The controller checks schemas, arithmetic, cross-record references,
        # mode safety, and the requested admission decision.
        before = copy.deepcopy(step)
        actual = evaluate_step(step)
        check(step == before, f"{prefix}: controller mutated the input.")
        check(actual == expected_steps[expected_id],
              f"{prefix}: expected {expected_steps[expected_id]}, got {actual}.")

        battery = step["battery_state"]
        snapshot = battery["snapshot_id"]
        check(snapshot not in snapshots, f"{prefix}: duplicate snapshot ID.")
        snapshots.add(snapshot)

        if previous_state is not None:
            check(battery["state"] == previous_state,
                  f"{prefix}: discontinuous operating state.")
            check(battery["clock_id"] == previous_clock,
                  f"{prefix}: clock epoch changed unexpectedly.")
            check(battery["monotonic_ms"] > previous_time,
                  f"{prefix}: non-increasing decision time.")

        transition = step["mode_transition"]
        if transition is not None:
            transition_id = transition["transition_id"]
            check(transition_id not in transitions,
                  f"{prefix}: duplicate transition ID.")
            transitions.add(transition_id)

        if "error_code" in actual:
            check(actual["error_code"] == "INVALID_TRANSITION",
                  f"{prefix}: unexpected rejection reason.")
            validate_negative_transition(step)
            rejected = True

        previous_state = actual["next_state"]
        previous_time = battery["monotonic_ms"]
        previous_clock = battery["clock_id"]
        print(f"[PASS] {prefix}: {json.dumps(actual, sort_keys=True)}")

    check((not rejected) is expected_valid,
          f"{path.name}: scenario validity outcome mismatch.")
    return len(steps)


def main():
    try:
        print("RBA v0.1.0 - Phase 1 integration validation")
        check_required_files()
        validate_schemas()

        step_count = 0
        for filename in CONTRACTS:
            step_count += validate_scenario(ROOT / "examples" / filename)

        print(
            f"[PASS] Phase 1 integration: {len(SCHEMAS)} schemas, "
            f"{len(CONTRACTS)} scenarios, {step_count} steps."
        )
        print("[PASS] Expected negative scenario rejected for the intended reason.")
        return 0

    except Exception as exc:
        # Unexpected exceptions are failures, never successful negative tests.
        print(f"[FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
