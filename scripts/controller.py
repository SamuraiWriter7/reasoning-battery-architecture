"""RBA v0.1.0 - Phase 2 logical reference controller.

Stateless decisions cannot prove timer continuity or recovery results.
ControllerSession owns simulated history and latch state. The scenario
runner explicitly trusts fixture events, not arbitrary telemetry snapshots.
No model execution, physical cutoff, durable storage or energy mutation.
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
RECOVERY_SOC = 15
UPWARD_DWELL_MS = 30000
RECOVERY_STABLE_MS = 30000
RECOVERY_TIMEOUT_MS = 60000
STATES = ("BOOT_CHECK", *ACTIVE_MODES, "SLEEP_HALT", "RECOVERY_CHECK")


class ControllerError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ModeDecision(NamedTuple):
    next_state: str
    reason_code: str | None
    halt_causes: tuple[str, ...] = ()
    eligibility_elapsed_ms: int | None = None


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
        budget["battery_energy_mj"],
        budget["safety_reserve_mj"],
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

    # A standalone snapshot cannot authorize escalation or recovery.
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
            "Only the default v0.1 profile is supported.")
    require(transition["from_state"] == battery["state"]
            and transition["to_state"] == decision.next_state
            and transition["reason_code"] == decision.reason_code
            and set(transition["halt_causes"]) == set(decision.halt_causes)
            and transition["eligibility_elapsed_ms"] == decision.eligibility_elapsed_ms,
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


def _evaluate_step(step, decision):
    """Evaluate a fixture step without mutating its input snapshot.

    An invalid transition is rejected as a record, not executed.
    Other invalid records raise ControllerError and cannot authorize work.
    """
    battery = step["battery_state"]
    budget = step["reasoning_budget"]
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


def evaluate_step(step):
    """Stateless preflight; no trusted history, no recovery or escalation."""
    return _evaluate_step(step, decide_mode(step["battery_state"]))


def recovery_eligible(battery):
    """Current guards only; duration and attempt provenance are separate."""
    if halt_causes(battery):
        return False
    budget = compute_budget(
        battery["battery_energy_mj"], battery["safety_reserve_mj"],
        battery["committed_energy_mj"],
    )
    return (
        battery["soc_percent"] >= RECOVERY_SOC
        and battery["mode_permissions"]["ECO_REUSE"]
        and battery["recovery_authorized"] is True
        and budget["commitment_deficit_mj"] == 0
    )


def upward_target(battery):
    """Return the next higher eligible mode, or None."""
    current = battery["state"]
    if current not in ACTIVE_MODES[:-1] or halt_causes(battery):
        return None
    target = ACTIVE_MODES[ACTIVE_MODES.index(current) + 1]
    budget = compute_budget(
        battery["battery_energy_mj"], battery["safety_reserve_mj"],
        battery["committed_energy_mj"],
    )
    if (battery["soc_percent"] >= BOOT_THRESHOLDS[target]
            and battery["mode_permissions"][target]
            and budget["available_energy_mj"] > 0
            and budget["commitment_deficit_mj"] == 0):
        return target
    return None


def checkpoint_permitted(*, immediate_cutoff, telemetry_valid,
                         policy_authorized, available_safety_mj,
                         minimum_safety_mj, checkpoint_mj, timeout_ms):
    """Logical admission only; available_safety_mj is already net of
    competing safety commitments and bounded by battery and reserve."""
    for value in (available_safety_mj, minimum_safety_mj,
                  checkpoint_mj, timeout_ms):
        energy(value)
    return (
        immediate_cutoff is False
        and telemetry_valid is True
        and policy_authorized is True
        and timeout_ms > 0
        and available_safety_mj >= minimum_safety_mj
        and checkpoint_mj <= available_safety_mj - minimum_safety_mj
    )


class ControllerSession:
    """Trusted, in-memory reference simulation.

    Initialize with a trusted prior state and latch, or default to a
    fail-closed halt. Only a trusted event source may attest continuity,
    recovery authorization or check completion. A snapshot timer alone
    never establishes history. This is not a production safety controller.
    """

    def __init__(self, initial_state="SLEEP_HALT", emergency_latch=None):
        require(initial_state in STATES and initial_state != "RECOVERY_CHECK",
                "INVALID_STATE", "No restoration of an interrupted recovery.")
        require(emergency_latch is None or type(emergency_latch) is bool,
                "INVALID_LATCH", "Invalid persisted latch.")
        self.emergency_latch = emergency_latch is not False
        self.state = "SLEEP_HALT" if self.emergency_latch else initial_state
        self.clock_id = None
        self.last_ms = None
        self.upward_since = None
        self.recovery_since = None
        self.recovery_started = None
        self.recovery_status = "NOT_STARTED"
        self.attempt_id = None
        self.attempt_counter = 0
        self.rearm_required = False

    def _clear_attempt(self):
        self.recovery_since = None
        self.recovery_started = None
        self.recovery_status = "NOT_STARTED"
        self.attempt_id = None

    def _halt(self):
        self.rearm_required |= self.state == "RECOVERY_CHECK"
        self.state = "SLEEP_HALT"
        self.upward_since = None
        self._clear_attempt()

    def restart(self):
        """Simulated restart. Latch retained; no recovery attempt survives."""
        self._halt()
        self.clock_id = None
        self.last_ms = None
        self.rearm_required = True

    def reset_emergency_latch(self, battery, *, authorized=False):
        """A separate trusted reset, not a recovery authorization."""
        validate_record("battery-state", battery)
        if (authorized is not True or self.state != "SLEEP_HALT"
                or battery["state"] != "SLEEP_HALT"
                or halt_causes(battery | {"emergency_latch": False})):
            return False
        self.emergency_latch = False
        self.upward_since = None
        self._clear_attempt()
        self.rearm_required = True
        return True

    def report_recovery_result(self, attempt_id, status):
        """Trusted check producer only; reject stale or repeated results."""
        require(self.state == "RECOVERY_CHECK"
                and self.attempt_id is not None
                and attempt_id == self.attempt_id
                and self.recovery_status == "PENDING"
                and status in ("PASSED", "FAILED"),
                "INVALID_RECOVERY_RESULT", "Not a pending current attempt.")
        self.recovery_status = status

    def _decision(self, battery, continuous):
        validate_record("battery-state", battery)
        require(battery["state"] == self.state, "STATE_MISMATCH",
                "Snapshot does not match committed controller state.")
        energy(battery["safety_reserve_mj"])
        energy(battery["committed_energy_mj"])

        now = energy(battery["monotonic_ms"])
        clock = battery["clock_id"]
        consecutive = (
            continuous is True and self.clock_id == clock
            and self.last_ms is not None and now > self.last_ms
        )
        self.clock_id, self.last_ms = clock, now
        if not consecutive:
            self.upward_since = None
            self.recovery_since = None

        # Effective latch never clears by receiving a false telemetry flag.
        self.emergency_latch |= battery["emergency_latch"]
        b = battery | {"emergency_latch": self.emergency_latch}
        base = decide_mode(b)

        # Record causes from the boundary before activating a new latch.
        if b["emergency_stop_requested"]:
            self.emergency_latch = True
        if base.reason_code == "HALT_REQUIRED" or base.halt_causes:
            return base

        if self.state == "SLEEP_HALT":
            self.upward_since = None
            if not b["recovery_authorized"]:
                self.rearm_required = False
            if (self.rearm_required or not recovery_eligible(b)
                    or b["recovery_check_status"] != "NOT_STARTED"):
                self.recovery_since = None
                return base
            if self.recovery_since is None:
                self.recovery_since = now
            elapsed = now - self.recovery_since
            if elapsed >= RECOVERY_STABLE_MS:
                return ModeDecision("RECOVERY_CHECK", "RECOVERY_ENTRY", (), elapsed)
            return base

        if self.state == "RECOVERY_CHECK":
            if (not consecutive or self.recovery_started is None
                    or now - self.recovery_started >= RECOVERY_TIMEOUT_MS
                    or not recovery_eligible(b)
                    or self.recovery_status not in ("PENDING", "PASSED")
                    or b["recovery_check_status"] != self.recovery_status):
                return ModeDecision("SLEEP_HALT", "RECOVERY_FAILED")
            if self.recovery_status == "PASSED":
                return ModeDecision("ECO_REUSE", "RECOVERY_PASSED")
            return ModeDecision("RECOVERY_CHECK", None)

        # Mandatory degradation and fresh boot take priority over escalation.
        if base.next_state != self.state:
            self.upward_since = None
            return base
        target = upward_target(b)
        if target is None:
            self.upward_since = None
            return base
        if self.upward_since is None:
            self.upward_since = now
        elapsed = now - self.upward_since
        if elapsed >= UPWARD_DWELL_MS:
            return ModeDecision(target, "UPWARD_ELIGIBLE", (), elapsed)
        return base

    def evaluate_step(self, step, *, continuous=False):
        """Evaluate one trusted simulation event and commit its control state.

        An exception or invalid record closes the session. No fixture can
        authorize reasoning by supplying its expected output or a timer.
        """
        battery = step.get("battery_state")
        # Preserve asserted emergency signals even on malformed records.
        emergency_asserted = isinstance(battery, dict) and (
            battery.get("emergency_stop_requested") is True
            or battery.get("emergency_latch") is True
        )
        try:
            decision = self._decision(battery, continuous)
            # Logical halt is committed before checking record consistency.
            if (decision.next_state == "SLEEP_HALT"
                    and (decision.reason_code is not None or decision.halt_causes)):
                self._halt()
            result = _evaluate_step(step, decision)
            if "error_code" in result:
                self._halt()
                return {
                    "next_state": "SLEEP_HALT",
                    "admission_decision": (
                        "NOT_REQUESTED"
                        if result["admission_decision"] == "NOT_REQUESTED"
                        else "HALT"
                    ),
                    "error_code": result["error_code"],
                }
        except Exception:
            self.emergency_latch |= emergency_asserted
            self._halt()
            raise
        previous = battery["state"]
        self.state = decision.next_state
        if decision.reason_code == "RECOVERY_ENTRY":
            self.attempt_counter += 1
            self.attempt_id = self.attempt_counter
            self.recovery_started = self.last_ms
            self.recovery_status = "PENDING"
        elif decision.reason_code == "RECOVERY_PASSED":
            self._clear_attempt()
        if previous != self.state:
            self.upward_since = None
        return result


def evaluate_scenario(case):
    """Run a trusted event-driven fixture; no expected values are read.

    The fixture explicitly models unchanged inputs between events.
    Simulated check reports represent trusted completion of the
    current attempt. A real system must authenticate those reports.
    """
    steps = case["steps"]
    require(bool(steps), "INVALID_SCENARIO", "Empty scenario.")
    first = steps[0]["battery_state"]
    validate_record("battery-state", first)
    session = ControllerSession(first["state"], first["emergency_latch"])
    results = []
    for i, step in enumerate(steps):
        b = step["battery_state"]
        if (session.state == "RECOVERY_CHECK"
                and b["recovery_check_status"] in ("PASSED", "FAILED")):
            session.report_recovery_result(
                session.attempt_id, b["recovery_check_status"]
            )
        results.append(session.evaluate_step(step, continuous=i > 0))
    return results
