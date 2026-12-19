"""RBA v0.1.0 - Phase 1 logical reference controller.

Pure snapshot evaluation; no model execution, physical cutoff, or reservation
mutation. Upward escalation and recovery remain disabled until Phase 2.
BOOT_CHECK represents a known fresh boot, not a restart of a halted session.
"""

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
PROFILE_ID = "rba-default-v0.1"

ACTIVE_MODES = ("ECO_REUSE", "NORMAL", "HIGH_POWER")
BOOT_THRESHOLDS = {"HIGH_POWER": 85, "NORMAL": 48, "ECO_REUSE": 10}
DOWN_THRESHOLDS = {"HIGH_POWER": 80, "NORMAL": 40, "ECO_REUSE": 10}

HALT_SOC = 10


class ControllerError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ModeDecision(NamedTuple):
    next_state: str
    reason_code: str | None
    halt_causes: tuple[str, ...] = ()


@lru_cache(maxsize=None)
def schema_validator(name):
    path = ROOT / "schemas" / f"{name}.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def require(condition, code, message):
    if not condition:
        raise ControllerError(code, message)


def validate_record(name, record):
    errors = list(schema_validator(name).iter_errors(record))
    if errors:
        code = "INVALID_RECORD"
        if name == "mode-transition" and all(
            list(error.absolute_schema_path) == ["allOf", 0, "oneOf"]
            for error in errors
        ):
            code = "INVALID_TRANSITION"
        raise ControllerError(code, errors[0].message)


def energy(value):
    require(type(value) is int and value >= 0,
            "INVALID_ENERGY", "Energy must be a nonnegative integer in mJ.")
    return value


def compute_budget(battery_energy_mj, safety_reserve_mj, committed_energy_mj=0):
    battery = energy(battery_energy_mj)
    reserve = energy(safety_reserve_mj)
    committed = energy(committed_energy_mj)
    budget = max(0, battery - reserve)
    return {
        "reasoning_budget_mj": budget,
        "available_energy_mj": max(0, budget - committed),
        "commitment_deficit_mj": max(0, committed - budget),
    }


def validate_budget(battery, budget):
    validate_record("reasoning-budget", budget)
    for key in ("snapshot_id", "battery_energy_mj",
                "safety_reserve_mj", "committed_energy_mj"):
        require(battery[key] == budget[key], "SNAPSHOT_MISMATCH",
                f"Battery and budget disagree on {key}.")

    calculated = compute_budget(
        budget["battery_energy_mj"], budget["safety_reserve_mj"],
        budget["committed_energy_mj"]
    )
    for key, value in calculated.items():
        require(energy(budget[key]) == value, "BUDGET_MISMATCH",
                f"Incorrect {key}: expected {value}.")

    allocations = budget["allocations"]
    ids = [item["task_id"] for item in allocations]
    require(len(ids) == len(set(ids)), "DUPLICATE_ALLOCATION",
            "Task allocation IDs must be unique.")
    total = sum(energy(item["remaining_energy_mj"]) for item in allocations)
    require(total == budget["committed_energy_mj"], "COMMITMENT_MISMATCH",
            "Allocation sum does not equal committed energy.")

    if budget["requested_energy_mj"] is not None:
        requested = energy(budget["requested_energy_mj"])
        total_cost = sum(energy(v) for v in budget["cost_breakdown_mj"].values())
        require(requested == total_cost, "COST_MISMATCH",
                "Cost breakdown does not equal requested energy.")
    return calculated


def halt_causes(battery):
    causes = []
    flags = (
        ("emergency_stop_requested", "EMERGENCY_STOP_REQUESTED"),
        ("emergency_latch", "EMERGENCY_LATCH_ACTIVE"),
        ("external_halt_required", "EXTERNAL_HALT_REQUIRED"),
    )
    for field, cause in flags:
        if battery[field]:
            causes.append(cause)

    soc = battery["soc_percent"]
    remaining = battery["battery_energy_mj"]
    if (battery["telemetry_status"] != "VALID"
            or soc is None or not math.isfinite(soc)
            or remaining is None or type(remaining) is not int
            or battery["power_status"] == "UNKNOWN"
            or battery["thermal_status"] == "UNKNOWN"):
        causes.append("INVALID_TELEMETRY")

    if soc is not None and soc <= HALT_SOC:
        causes.append("SOC_AT_OR_BELOW_HALT")
    if remaining is not None and remaining <= battery["safety_reserve_mj"]:
        causes.append("SAFETY_RESERVE_REACHED")
    if battery["power_status"] == "CRITICAL":
        causes.append("CRITICAL_POWER")
    if battery["thermal_status"] == "CRITICAL":
        causes.append("CRITICAL_THERMAL")
    return tuple(causes)


def decide_mode(battery):
    """Evaluate the logical mode before evaluating any task."""
    validate_record("battery-state", battery)
    energy(battery["safety_reserve_mj"])
    energy(battery["committed_energy_mj"])
    current = battery["state"]
    causes = halt_causes(battery)

    if causes:
        reason = None if current == "SLEEP_HALT" else "HALT_REQUIRED"
        return ModeDecision("SLEEP_HALT", reason, causes)

    # Recovery and escalation are deliberately disabled in Phase 1.
    if current == "SLEEP_HALT":
        return ModeDecision(current, None)
    if current == "RECOVERY_CHECK":
        return ModeDecision("SLEEP_HALT", "RECOVERY_FAILED")

    soc = battery["soc_percent"]
    permissions = battery["mode_permissions"]

    if current == "BOOT_CHECK":
        for target in reversed(ACTIVE_MODES):
            if permissions[target] and soc >= BOOT_THRESHOLDS[target]:
                return ModeDecision(target, "BOOT_SELECTION")
    else:
        current_rank = ACTIVE_MODES.index(current)
        for target in reversed(ACTIVE_MODES[:current_rank + 1]):
            if permissions[target] and soc >= DOWN_THRESHOLDS[target]:
                reason = None if target == current else "REQUIRED_DEGRADATION"
                return ModeDecision(target, reason)

    return ModeDecision("SLEEP_HALT", "HALT_REQUIRED",
                        ("NO_PERMITTED_MODE",))


def validate_transition(battery, transition, decision):
    """Validate a proposed transition record against the independent decision."""
    if transition is None:
        require(decision.reason_code is None, "MISSING_TRANSITION",
                "A required state transition was not recorded.")
        return

    validate_record("mode-transition", transition)
    for key in ("snapshot_id", "clock_id", "monotonic_ms"):
        require(transition[key] == battery[key], "SNAPSHOT_MISMATCH",
                f"Transition and battery disagree on {key}.")
    require(transition["profile_id"] == PROFILE_ID, "INVALID_PROFILE",
            "Only the default v0.1 profile is supported in Phase 1.")
    require(transition["from_state"] == battery["state"]
            and transition["to_state"] == decision.next_state
            and transition["reason_code"] == decision.reason_code
            and set(transition["halt_causes"]) == set(decision.halt_causes),
            "INVALID_TRANSITION", "Transition does not match the controller decision.")


def admit_task(battery, budget, requirements, decision):
    """Return a preflight decision, never allocate or execute a task."""
    if budget is None or budget["requested_energy_mj"] is None:
        require(requirements is None, "INVALID_REQUEST",
                "Task requirements supplied without a request.")
        return "NOT_REQUESTED"

    require(isinstance(requirements, dict), "INVALID_REQUEST",
            "Missing task requirements.")
    if decision.next_state == "SLEEP_HALT":
        return "HALT"
    if requirements.get("authorized") is not True:
        return "ABORT"

    def defer():
        return "HOLD" if requirements.get("resume_permitted") is True else "ABORT"

    if (battery["state"] != decision.next_state
            or battery["state"] not in ACTIVE_MODES
            or budget["commitment_deficit_mj"] > 0):
        return defer()

    required_mode = requirements.get("required_mode")
    require(required_mode in ACTIVE_MODES, "INVALID_REQUEST",
            "Unknown required task mode.")
    if (ACTIVE_MODES.index(required_mode) > ACTIVE_MODES.index(battery["state"])
            or any(requirements.get(key) is not True for key in
                   ("power_requirements_met", "thermal_requirements_met",
                    "verification_plan_valid"))
            or budget["requested_energy_mj"] > budget["available_energy_mj"]):
        if requirements.get("alternative_plan_available") is True:
            return "REEVALUATE"
        return defer()

    return "ADMIT"


def evaluate_step(step):
    """Evaluate a fixture step without mutating its input snapshot.

    An invalid transition is rejected as a record, not executed.
    Other invalid records raise ControllerError and cannot authorize work.
    """
    battery = step["battery_state"]
    budget = step["reasoning_budget"]
    decision = decide_mode(battery)

    if budget is not None:
        validate_budget(battery, budget)
    else:
        require(battery["telemetry_status"] != "VALID", "MISSING_BUDGET",
                "A valid telemetry snapshot requires a budget record.")

    try:
        validate_transition(battery, step["mode_transition"], decision)
    except ControllerError as exc:
        if exc.code != "INVALID_TRANSITION":
            raise
        # No invalid record may suppress a separately required safety halt.
        safe_state = ("SLEEP_HALT" if decision.next_state == "SLEEP_HALT"
                      else battery["state"])
        return {
            "next_state": safe_state,
            "admission_decision": (
                "NOT_REQUESTED" if budget is None
                or budget["requested_energy_mj"] is None
                else "HALT" if safe_state == "SLEEP_HALT" else "ABORT"
            ),
            "error_code": exc.code,
        }

    return {
        "next_state": decision.next_state,
        "admission_decision": admit_task(
            battery, budget, step["task_requirements"], decision
        ),
    }
