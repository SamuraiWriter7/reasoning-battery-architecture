#!/usr/bin/env python3
"""RBA v0.1.0 Phase 4: shared-ledger and control-state reference validation.

Run from the repository: python scripts/validate_phase4.py
This is a scoped accounting validator, not proof of full Phase 4 conformance.
--require-complete fails until every required integration case is implemented.
"""

import argparse
import copy
import hashlib
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    from jsonschema import Draft202012Validator, FormatChecker, validators
except ImportError:
    print("[FAIL] jsonschema is required (pip install 'jsonschema>=4,<5')")
    sys.exit(1)

MAX_INT = 9007199254740991
SCHEMA_PATH = "schemas/energy-ledger-event.schema.json"
SHARED_PATH = "examples/shared-energy-budget.json"
INVALID_PATH = "examples/invalid-energy-ledger.json"
RECONCILIATION_PATH = "examples/energy-ledger-reconciliation.json"
EMERGENCY_PATH = "examples/emergency-safety-epoch.json"
MODE_RECOVERY_PATH = "examples/mode-recovery-integration.json"
REUSE_PATH = "examples/reuse-verification-integration.json"
REUSE_SOURCE_PATHS = ("examples/ras-direct-reuse.json", "examples/ras-adapted-reuse.json", "examples/verification-failed.json")
PHASE3_EMERGENCY_PATH = "examples/emergency-interruption.json"
PHASE3_SCHEMAS = ("schemas/ras-reuse-record.schema.json", "schemas/verification-record.schema.json", "schemas/task-lifecycle-record.schema.json")
REQUIRED = (
    "specs/energy-accounting.md", "specs/invariants.md",
    SCHEMA_PATH, SHARED_PATH, INVALID_PATH, RECONCILIATION_PATH,
    EMERGENCY_PATH, MODE_RECOVERY_PATH, PHASE3_EMERGENCY_PATH, *PHASE3_SCHEMAS,
    "specs/mode-transition-protocol.md", "specs/safe-halt-protocol.md", "specs/recovery-protocol.md",
    REUSE_PATH, *REUSE_SOURCE_PATHS,
    "specs/ras-reuse-policy.md", "specs/verification-gate.md", "specs/task-lifecycle-protocol.md",
)
ACTIVE_MODES = {"HIGH_POWER", "NORMAL", "ECO_REUSE"}
ALLOCATION_KEYS = (
    "task_id", "attempt_id", "allocation_id",
    "admission_commit_id", "execution_plan_ref",
)
# These identify the scenarios exercised by this validator, not merely IDs
# appearing in the fixture. P4-05 and P4-24 still need cross-state tests.
COVERED = {"P4-01", "P4-02", "P4-03", "P4-04", "P4-06", "P4-07", "P4-08", "P4-09", "P4-10", "P4-11", "P4-12", "P4-13", "P4-14", "P4-17", "P4-18", "P4-19", "P4-22", "P4-23"}
# P4-21 remains partial until verification/acceptance denial is exercised.
PARTIAL = {"P4-05", "P4-15", "P4-21", "P4-24", "P4-25"}
ALL_CASES = {f"P4-{n:02d}" for n in range(1, 26)}
NEGATIVE_CODES = {
    **{f"IL-{i:02d}": "SCHEMA_INVALID" for i in range(1, 7)},
    "IL-07": "ALLOCATION_OVERCONSUMPTION",
    "IL-08": "ALLOCATION_OVERRELEASE",
    "IL-09": "SNAPSHOT_MISMATCH",
    "IL-10": "SNAPSHOT_MISMATCH",
    "IL-11": "STALE_LEDGER_REVISION",
    "IL-12": "BROKEN_CAUSAL_PREDECESSOR",
    "IL-13": None,
    "IL-14": "CONFLICTING_EVENT_ID",
    "IL-15": "STALE_SAFETY_EPOCH",
    "IL-16": "INSUFFICIENT_AVAILABLE_ENERGY",
    "IL-17": "PROTECTED_RESERVE_BREACH",
    "IL-18": "SAFETY_RESERVE_EXCEEDED",
}


class ValidationFailure(Exception):
    """Unexpected validation outcome or invalid fixture."""


class Denied(Exception):
    """A proposed operation was rejected by an independently evaluated guard."""

    def __init__(self, code, detail, guards=()):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.guards = tuple(guards) or (code,)


def require(test, message):
    if not test:
        raise ValidationFailure(message)


def guard(test, code, detail):
    if not test:
        raise Denied(code, detail)


def equal(actual, expected, label):
    # Canonical JSON comparison distinguishes true from 1 and 1.0 from 1.
    require(canonical(actual) == canonical(expected), f"{label}: expected {expected!r}, got {actual!r}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def integer(value, label, minimum=0):
    require(type(value) is int and minimum <= value <= MAX_INT, f"{label}: invalid integer")
    return value


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def reject_constant(value):
    raise ValidationFailure(f"non-finite JSON constant: {value}")


def finite_float(value):
    result = float(value)
    require(math.isfinite(result), f"non-finite numeric value: {value}")
    return result


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique_object,
                         parse_constant=reject_constant, parse_float=finite_float)


# JSON Schema's default integer semantics also accept 1.0. RBA's simulation
# profile deliberately requires the actual JSON integer representation.
StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int
    ),
)
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=(ValueError, TypeError))
def check_datetime(value):
    if not isinstance(value, str):
        return True
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?([Zz]|[+-][0-9]{2}:[0-9]{2})"
    if not re.fullmatch(pattern, value):
        return False
    normalized = value.upper().replace("Z", "+00:00")
    return datetime.fromisoformat(normalized).tzinfo is not None


def schema_error(validator, value):
    errors = sorted(validator.iter_errors(value), key=lambda e: (list(map(str, e.absolute_path)), e.message))
    if errors:
        error = errors[0]
        return f"{'/'.join(map(str, error.absolute_path)) or '$'}: {error.message}"
    return None


def derive(snapshot):
    b = integer(snapshot["battery_energy_mj"], "battery")
    r = integer(snapshot["safety_reserve_mj"], "reserve")
    seen = set()
    task_attempts = set()
    committed = 0
    for a in snapshot["allocations"]:
        aid = a["allocation_id"]
        require(aid not in seen, f"duplicate allocation ID: {aid}")
        seen.add(aid)
        pair = (a["task_id"], a["attempt_id"])
        require(pair not in task_attempts, f"duplicate allocation for task attempt: {pair}")
        task_attempts.add(pair)
        g = integer(a["granted_mj"], "granted", 1)
        c = integer(a["consumed_mj"], "consumed")
        rel = integer(a["released_mj"], "released")
        left = integer(a["unspent_mj"], "unspent")
        require(g - c - rel == left, f"allocation counter mismatch: {aid}")
        require(a["status"] in {"ACTIVE", "CLOSED"}, f"invalid allocation status: {aid}")
        require(a["status"] != "CLOSED" or left == 0, f"closed allocation has balance: {aid}")
        committed += left
    integer(committed, "committed sum")
    budget = max(0, b - r)
    snapshot.update(budget_mj=budget, committed_mj=committed,
                    available_mj=max(0, budget-committed),
                    deficit_mj=max(0, committed-budget))
    return snapshot


class Ledger:
    def __init__(self, fixture, event_validator, snapshot_validator):
        self.ev = event_validator
        self.sv = snapshot_validator
        self.snapshot_id = fixture["initial_snapshot_id"]
        self.s = copy.deepcopy(fixture["initial_snapshot"])
        require(not schema_error(self.sv, self.s), "initial snapshot schema invalid")
        equal(derive(copy.deepcopy(self.s)), self.s, "initial snapshot derived balances")
        require(self.s["revision"] == 0 and not self.s["allocations"],
                "shared fixture must start at revision zero without allocations")
        self.ctrl = copy.deepcopy(fixture["controller_inputs"])
        require(self.ctrl["operating_mode"] in ACTIVE_MODES, "invalid initial active mode")
        equal(self.ctrl["safety_epoch"], self.s["safety_epoch"], "initial safety epoch")
        for k in ("emergency_latched", "safety_telemetry_valid", "power_safe", "thermal_safe"):
            require(type(self.ctrl[k]) is bool, f"invalid safety input: {k}")
        self.tasks = {}
        for t in self.ctrl["task_inputs"]:
            tid = t["task_id"]
            require(tid not in self.tasks, f"duplicate task {tid}")
            require(t["initial_state"] == "PENDING", "new task must be PENDING")
            require(type(t["authorization_valid"]) is bool, "invalid authorization input")
            for k in ("max_energy_mj", "max_attempts", "max_elapsed_ms"):
                integer(t[k], k, 1)
            require(t["initial_energy_consumed_mj"] == 0 and t["initial_attempts_used"] == 0,
                    "new fixture task has nonzero counters")
            plans = {}
            for p in t["plans"]:
                pid = p["execution_plan_ref"]
                require(pid not in plans, f"duplicate plan {pid}")
                total = integer(p["total_energy_mj"], "plan total", 1)
                reasoning = integer(p["reasoning_energy_mj"], "reasoning cost")
                verification = integer(p["mandatory_verification_energy_mj"], "verification cost", 1)
                require(reasoning + verification == total <= t["max_energy_mj"], "invalid plan cost")
                require(p["compatible_modes"] and set(p["compatible_modes"]) <= ACTIVE_MODES,
                        "invalid compatible modes")
                plans[pid] = p
            self.tasks[tid] = dict(input=t, plans=plans, state="PENDING",
                                   used=0, attempts=0, elapsed=0, permission=False,
                                   revalidation_required=False, revalidation_ref=None)
        self.history = {}
        self.dispatches = set()
        self.commits = 0
        self.safety_consumed_mj = 0
        self.charged_mj = 0
        self.uncertain_observation_ref = None
        self.safety_operations = set()
        self.evidence_ids = set()
        self.last_reconciliation_ref = None

    def fingerprint(self):
        return canonical(dict(snapshot=self.s, tasks=self.tasks, history=self.history,
                              controller=self.ctrl, dispatches=sorted(self.dispatches), commits=self.commits,
                              safety_consumed_mj=self.safety_consumed_mj, charged_mj=self.charged_mj,
                              uncertain_observation_ref=self.uncertain_observation_ref,
                              safety_operations=sorted(self.safety_operations),
                              evidence_ids=sorted(self.evidence_ids),
                              last_reconciliation_ref=self.last_reconciliation_ref))

    def task_map(self, name):
        return {tid: t[name] for tid,t in self.tasks.items()}

    def check_controller(self, expected):
        values = {
            "task_states": self.task_map("state"),
            "ordinary_permission": self.task_map("permission"),
            "task_cumulative_consumption_mj": self.task_map("used"),
            "system_halt_required": self.halt_required(),
            "revalidation_required": any(t["revalidation_required"] for t in self.tasks.values()),
        }
        for key, value in expected.items():
            require(key in values, f"unknown controller assertion {key}")
            equal(values[key], value, key)

    def halt_required(self):
        return (self.ctrl["emergency_latched"] or
                not all(self.ctrl[k] for k in ("safety_telemetry_valid", "power_safe", "thermal_safe")) or
                self.s["battery_energy_mj"] <= self.s["safety_reserve_mj"])

    def block_if_needed(self):
        if self.halt_required() or self.s["deficit_mj"] or self.s["accounting_status"] != "RECONCILED":
            for t in self.tasks.values():
                if t["state"] == "EXECUTING":
                    t["permission"] = False
                    t["revalidation_required"] = True
                    t["revalidation_ref"] = None

    def task_plan(self, q):
        tid = q.get("task_id")
        guard(tid in self.tasks, "INVALID_TASK_AUTHORIZATION", "unknown task")
        t = self.tasks[tid]
        i = t["input"]
        guard(q.get("attempt_id") == i["attempt_id"], "INVALID_TASK_BINDING", "wrong attempt")
        pid = q.get("execution_plan_ref")
        guard(pid in t["plans"], "INVALID_TASK_BINDING", "unknown execution plan")
        guard(i["authorization_valid"] is True and q.get("authorization_ref") == i["authorization_ref"],
              "INVALID_TASK_AUTHORIZATION", "invalid authorization")
        return t, t["plans"][pid]

    def bound_allocation(self, q):
        a = next((a for a in self.s["allocations"] if a["allocation_id"] == q.get("allocation_id")), None)
        guard(a is not None and a["status"] == "ACTIVE", "INVALID_ALLOCATION", "missing or closed allocation")
        guard(all(a[k] == q.get(k) for k in ALLOCATION_KEYS), "INVALID_TASK_BINDING", "allocation identity mismatch")
        return a

    def current_guards(self, t, plan):
        guard(not self.halt_required() and self.ctrl["operating_mode"] in ACTIVE_MODES,
              "MANDATORY_HALT", "safety or active-mode guard failed")
        guard(self.s["accounting_status"] == "RECONCILED", "UNCERTAIN_ACCOUNTING", "accounting unresolved")
        guard(self.s["deficit_mj"] == 0, "COMMITMENT_DEFICIT", "positive commitment deficit")
        guard(self.ctrl["operating_mode"] in plan["compatible_modes"], "MODE_INCOMPATIBLE", "plan mode mismatch")
        guard(t["elapsed"] < t["input"]["max_elapsed_ms"], "TASK_LIMIT_EXCEEDED", "elapsed limit")

    def reservation_guard(self, q, amount):
        t, plan = self.task_plan(q)
        self.current_guards(t, plan)
        guard(t["state"] == "PENDING", "INVALID_LIFECYCLE", "initial grant requires PENDING")
        guard(t["attempts"] < t["input"]["max_attempts"], "TASK_LIMIT_EXCEEDED", "attempt limit")
        guard(amount == plan["total_energy_mj"] and t["used"] + amount <= t["input"]["max_energy_mj"],
              "INVALID_PLAN_BUDGET", "grant does not match plan or cumulative cap")
        guard(amount <= self.s["available_mj"], "INSUFFICIENT_AVAILABLE_ENERGY", "shared available energy exceeded")
        return t

    def dispatch_guard(self, q, amount, bound=None):
        a = self.bound_allocation(q)
        t, plan = self.task_plan(q)
        failures = []
        if self.s["battery_energy_mj"] - amount < self.s["safety_reserve_mj"]:
            failures.append("PROTECTED_RESERVE_BREACH")
        if amount > a["unspent_mj"]:
            failures.append("ALLOCATION_OVERCONSUMPTION")
        if self.s["deficit_mj"]:
            failures.append("COMMITMENT_DEFICIT")
        if self.s["accounting_status"] != "RECONCILED":
            failures.append("UNCERTAIN_ACCOUNTING")
        if not t["permission"]:
            failures.append("ORDINARY_PERMISSION_REVOKED")
        if failures:
            raise Denied(failures[0], "ordinary dispatch guard failed", failures)
        self.current_guards(t, plan)
        guard(t["state"] == "EXECUTING", "INVALID_LIFECYCLE", "task is not executing")
        bound = amount if bound is None else bound
        guard(type(bound) is int and amount <= bound <= a["unspent_mj"], "INVALID_STEP_BOUND", "step bound invalid")
        guard(t["used"] + bound <= t["input"]["max_energy_mj"], "TASK_LIMIT_EXCEEDED", "cumulative energy cap")
        guard(bound + plan["mandatory_verification_energy_mj"] <= a["unspent_mj"],
              "VERIFICATION_BUDGET_MISSING", "mandatory verification reserve not preserved")
        return t,a

    def check_common_proposal(self, q):
        guard(q.get("ledger_id") == self.s["ledger_id"], "LEDGER_ID_MISMATCH", "ledger ID")
        guard(q.get("previous_revision") == self.s["revision"], "STALE_LEDGER_REVISION", "stale revision")
        guard(q.get("safety_epoch") == self.s["safety_epoch"], "STALE_SAFETY_EPOCH", "stale safety epoch")

    def propose_uncommitted(self, q, evidence=None):
        self.check_common_proposal(q)
        if q["operation"] == "RESERVE":
            amount = integer(q["requested_energy_mj"], "requested_energy_mj", 1)
            guard(q.get("preflight_valid") is True, "PREFLIGHT_INVALID", "preflight missing")
            self.reservation_guard(q, amount)
        elif q["operation"] == "DISPATCH":
            amount = integer(q["authorized_step_bound_mj"], "authorized step", 1)
            self.dispatch_guard(q, amount)
        elif q["operation"] == "ESCALATE_MODE":
            guard(not self.halt_required(), "MANDATORY_HALT", "safety guard failed")
            guard(self.s["accounting_status"] == "RECONCILED", "UNCERTAIN_ACCOUNTING", "escalation requires trusted accounting")
            guard(self.s["deficit_mj"] == 0, "COMMITMENT_DEFICIT", "escalation requires no deficit")
            raise ValidationFailure("positive mode transitions require a dedicated mode validator")
        elif q["operation"] == "RECONCILIATION_CONFIRMED":
            guard(type(q.get("amount_mj")) is int and q["amount_mj"] == 0,
                  "INVALID_RECONCILIATION_AMOUNT", "reconciliation must not manufacture energy")
            self.reconciliation_guard(q, evidence)
        else:
            raise ValidationFailure("unsupported uncommitted proposal type")
        return "PERMIT"

    def require_evidence(self, e, evidence, kind):
        guard(isinstance(evidence, dict) and evidence.get("evidence_type") == kind,
              "EVIDENCE_INVALID", "missing/wrong simulated evidence")
        guard(e["evidence_refs"] == [evidence.get("evidence_id")],
              "EVIDENCE_INVALID", "event evidence reference mismatch")
        return evidence

    def match_evidence(self, e, evidence, keys):
        guard(all(e.get(k) == evidence.get(k) for k in keys),
              "EVIDENCE_INVALID", "evidence identity mismatch")

    def apply(self, e, evidence):
        error = schema_error(self.ev, e)
        guard(error is None, "SCHEMA_INVALID", error or "")
        eid = e["event_id"]
        if eid in self.history:
            guard(canonical(e) == canonical(self.history[eid]), "CONFLICTING_EVENT_ID", "duplicate event has different content")
            return "RETURN_ORIGINAL_DECISION"
        self.check_common_proposal(e)
        for k in ("accounting_boundary_id", "accounting_mode"):
            guard(e[k] == self.s[k], "ACCOUNTING_BOUNDARY_MISMATCH", k)
        guard(e["controller_id"] == self.ctrl["controller_id"], "INVALID_CONTROLLER", "wrong controller")
        guard(e["previous_event_ref"] == next(reversed(self.history), None),
              "BROKEN_CAUSAL_PREDECESSOR", "previous event mismatch")
        guard(e["sequence"] == self.commits+1 and e["resulting_revision"] == self.s["revision"]+1,
              "NONCONTIGUOUS_LEDGER_ORDER", "sequence or revision not contiguous")
        if not self.history:
            guard(e["initial_snapshot_ref"] == self.snapshot_id, "INITIAL_SNAPSHOT_MISMATCH", "initial reference")
        guard("resulting_snapshot" in e, "UNSUPPORTED_SNAPSHOT_REFERENCE", "inline snapshot required by current validator")
        guard(not any(ref in self.evidence_ids for ref in e["evidence_refs"]),
              "DUPLICATE_EVIDENCE", "evidence already applied to a different event")
        # Run the proposal on an isolated copy. No partial changes on denial.
        trial = copy.deepcopy(self)
        trial.apply_delta(e, evidence)
        trial.s["revision"] += 1
        derive(trial.s)
        require(not schema_error(trial.sv, trial.s), "derived snapshot outside schema range")
        guard(canonical(trial.s) == canonical(e["resulting_snapshot"]),
              "SNAPSHOT_MISMATCH", "claimed snapshot differs from independent replay")
        trial.block_if_needed()
        trial.history[eid] = copy.deepcopy(e)
        trial.evidence_ids.update(e["evidence_refs"])
        trial.commits += 1
        self.__dict__.update(trial.__dict__)
        return "COMMIT"

    def apply_delta(self, e, evidence):
        op, q = e["operation"], e["amount_mj"]
        if op == "RESERVE":
            t = self.reservation_guard(e, q)
            proof = self.require_evidence(e, evidence, "ADMISSION_INPUT")
            self.match_evidence(e, proof, ("task_id", "attempt_id", "execution_plan_ref",
                                           "authorization_ref", "admission_commit_id"))
            guard(proof.get("preflight_valid") is True and proof.get("expected_revision") == self.s["revision"]
                  and proof.get("requested_energy_mj") == q and proof.get("preflight_record_ref") == proof["evidence_id"],
                  "PREFLIGHT_INVALID", "preflight does not cover current grant")
            guard(not any(a["allocation_id"] == e["allocation_id"] or
                          (a["task_id"],a["attempt_id"]) == (e["task_id"],e["attempt_id"])
                          or a["admission_commit_id"] == e["admission_commit_id"]
                          for a in self.s["allocations"]), "DUPLICATE_ALLOCATION", "allocation/attempt already used")
            self.s["allocations"].append(dict(
                **{k:e[k] for k in ALLOCATION_KEYS}, status="ACTIVE", granted_mj=q,
                consumed_mj=0, released_mj=0, unspent_mj=q))
            t.update(state="EXECUTING", permission=True, attempts=t["attempts"]+1)
        elif op == "CONSUME":
            t,a = self.dispatch_guard(e, q)
            guard(e["dispatch_safety_epoch"] == self.s["safety_epoch"],
                  "STALE_SAFETY_EPOCH", "dispatch epoch mismatch")
            guard(e["consumption_context"] == "CURRENT_DISPATCH",
                  "UNSUPPORTED_DELAYED_ACCOUNTING", "pre-cutoff reconciliations need separate fixtures")
            proof = self.require_evidence(e, evidence, "DISPATCH_AND_CONSUMPTION_INPUT")
            self.match_evidence(e, proof, ALLOCATION_KEYS + ("authorization_ref","dispatch_safety_epoch"))
            guard(e["dispatch_ref"] == proof["evidence_id"] and e["dispatch_ref"] not in self.dispatches
                  and proof.get("dispatch_revision") == self.s["revision"] and proof.get("actual_consumption_mj") == q,
                  "EVIDENCE_INVALID", "dispatch does not cover this consumption")
            guard(type(proof.get("authorized_step_bound_mj")) is int, "INVALID_STEP_BOUND", "missing integer step bound")
            self.dispatch_guard(e, q, proof["authorized_step_bound_mj"])
            guard(t["revalidation_ref"] is None or proof.get("revalidation_ref") == t["revalidation_ref"],
                  "EVIDENCE_INVALID", "missing current revalidation link")
            elapsed = integer(proof["elapsed_ms"], "dispatch elapsed")
            guard(t["elapsed"] <= elapsed <= t["input"]["max_elapsed_ms"],
                  "TASK_LIMIT_EXCEEDED", "elapsed bound exceeded or reset")
            self.s["battery_energy_mj"] -= q
            a["consumed_mj"] += q
            a["unspent_mj"] -= q
            t["used"] += q
            t["elapsed"] = elapsed
            self.dispatches.add(e["dispatch_ref"])
        elif op == "RELEASE":
            a = self.bound_allocation(e)
            guard(q <= a["unspent_mj"], "ALLOCATION_OVERRELEASE", "release exceeds allocation")
            guard(self.s["accounting_status"] == "RECONCILED", "RECONCILIATION_REQUIRED", "unresolved accounting")
            proof = self.require_evidence(e, evidence, "LIFECYCLE_DISPOSITION_INPUT")
            t = self.tasks[e["task_id"]]
            guard(proof.get("task_id") == e["task_id"] and proof.get("attempt_id") == e["attempt_id"]
                  and proof.get("authorization_ref") == t["input"]["authorization_ref"]
                  and t["input"]["authorization_valid"] is True
                  and e.get("lifecycle_transition_ref") == proof["evidence_id"],
                  "EVIDENCE_INVALID", "disposition identity or authorization mismatch")
            guard(proof.get("task_state_before") == t["state"] == "EXECUTING"
                  and proof.get("task_state_after") == "HOLD",
                  "INVALID_LIFECYCLE", "current fixture supports EXECUTING to HOLD release")
            guard(proof.get("unresolved_consumption") is False
                  and proof.get("known_consumption_mj") == t["used"] == a["consumed_mj"]
                  and proof.get("requested_release_mj") == q == a["unspent_mj"],
                  "RECONCILIATION_REQUIRED", "full unused allocation must be reconciled")
            t.update(state="HOLD", permission=False, revalidation_required=False, revalidation_ref=None)
            a["released_mj"] += q
            a["unspent_mj"] -= q
            a["status"] = "CLOSED"
        elif op == "EXTERNAL_LOSS":
            proof = self.require_evidence(e, evidence, "EXTERNAL_LOSS_OBSERVATION")
            guard(proof.get("observed_loss_mj") == q and proof.get("accounting_revision") == self.s["revision"],
                  "EVIDENCE_INVALID", "loss observation mismatch")
            guard(q <= self.s["battery_energy_mj"], "RECONCILIATION_REQUIRED", "loss outside simulated battery")
            self.s["battery_energy_mj"] -= q
        elif op == "SAFETY_CONSUME":
            guard(q <= self.s["safety_reserve_mj"] and q <= self.s["battery_energy_mj"],
                  "SAFETY_RESERVE_EXCEEDED", "safety debit exceeds protected reserve or battery")
            proof = self.require_evidence(e, evidence, "SAFETY_OPERATION_INPUT")
            policy = self.ctrl.get("safety_operation", {})
            guard(policy.get("authorization_valid") is True
                  and policy.get("mandatory") is True
                  and e["authorization_ref"] == policy.get("authorization_ref")
                  and e["safety_operation_ref"] == policy.get("safety_operation_ref"),
                  "INVALID_SAFETY_AUTHORIZATION", "mandatory safety authority missing")
            self.match_evidence(e, proof, ("authorization_ref", "safety_operation_ref"))
            cap = integer(policy["max_consumption_mj"], "safety operation cap", 1)
            guard(e["safety_operation_ref"] not in self.safety_operations and q <= cap,
                  "SAFETY_OPERATION_LIMIT", "safety operation already applied or exceeds authorization")
            guard(proof.get("mandatory") is True
                  and proof.get("accounting_revision") == self.s["revision"]
                  and type(proof.get("reported_consumption_mj")) is int
                  and proof["reported_consumption_mj"] == q,
                  "EVIDENCE_INVALID", "safety consumption observation mismatch")
            self.s["battery_energy_mj"] -= q
            self.s["safety_reserve_mj"] -= q
            self.safety_consumed_mj += q
            integer(self.safety_consumed_mj, "total safety consumption")
            self.safety_operations.add(e["safety_operation_ref"])
        elif op == "CHARGE":
            proof = self.require_evidence(e, evidence, "CHARGE_OBSERVATION")
            guard(type(proof.get("observed_charge_mj")) is int
                  and proof["observed_charge_mj"] == q
                  and proof.get("accounting_revision") == self.s["revision"],
                  "EVIDENCE_INVALID", "charge observation mismatch")
            guard(self.s["battery_energy_mj"] + q <= MAX_INT,
                  "ENERGY_OVERFLOW", "charging exceeds configured finite range")
            self.s["battery_energy_mj"] += q
            self.charged_mj += q
            integer(self.charged_mj, "total charged")
        elif op in {"RESERVE_INCREASE", "RESERVE_DECREASE"}:
            proof = self.require_evidence(e, evidence, "SAFETY_RESERVE_POLICY_INPUT")
            policy = self.ctrl.get("safety_policy", {})
            guard(policy.get("authorization_valid") is True
                  and e["authorization_ref"] == policy.get("authorization_ref")
                  and e["safety_policy_ref"] == policy.get("safety_policy_ref")
                  and op in policy.get("authorized_adjustments", []),
                  "INVALID_SAFETY_POLICY", "reserve adjustment lacks current safety policy")
            self.match_evidence(e, proof, ("authorization_ref", "safety_policy_ref", "operation", "amount_mj"))
            guard(proof.get("accounting_revision") == self.s["revision"]
                  and proof.get("independent_of_ordinary_budget") is True,
                  "INVALID_SAFETY_POLICY", "reserve adjustment must be independent of ordinary affordability")
            required = integer(proof["min_required_after_mj"], "required safety reserve")
            floor = integer(policy["minimum_remaining_reserve_mj"], "policy reserve floor")
            after = self.s["safety_reserve_mj"] + (q if op == "RESERVE_INCREASE" else -q)
            guard(floor <= required <= after <= MAX_INT,
                  "RESERVE_POLICY_VIOLATION", "reserve adjustment violates safety minimum or finite range")
            self.s["safety_reserve_mj"] = after
        elif op == "MARK_UNCERTAIN":
            proof = self.require_evidence(e, evidence, "ACCOUNTING_UNCERTAINTY_INPUT")
            observation = proof.get("unresolved_observation_ref")
            guard(self.s["accounting_status"] == "RECONCILED"
                  and self.uncertain_observation_ref is None
                  and isinstance(observation, str) and bool(observation.strip())
                  and proof.get("accounting_revision") == self.s["revision"],
                  "EVIDENCE_INVALID", "uncertainty observation missing, stale or already unresolved")
            self.uncertain_observation_ref = observation
            self.s["accounting_status"] = "UNCERTAIN"
        elif op == "RECONCILIATION_CONFIRMED":
            proof = self.require_evidence(e, evidence, "RECONCILIATION_INPUT")
            self.reconciliation_guard(e, proof)
            self.s["accounting_status"] = "RECONCILED"
            self.last_reconciliation_ref = e["reconciliation_ref"]
            self.uncertain_observation_ref = None
            # Intentionally do not grant permission or clear a safety latch.
        else:
            raise ValidationFailure(f"operation {op} not implemented in this scoped validator")

    def reconciliation_guard(self, q, proof):
        auth = self.ctrl.get("reconciliation_authority", {})
        guard(auth.get("authorization_valid") is True
              and q.get("authorization_ref") == auth.get("authorization_ref")
              and auth.get("accounting_boundary_id") == self.s["accounting_boundary_id"],
              "INVALID_RECONCILIATION_AUTHORIZATION", "current reconciliation authority missing")
        guard(self.s["accounting_status"] == "UNCERTAIN" and bool(self.uncertain_observation_ref),
              "RECONCILIATION_STATE_INVALID", "no recorded unresolved observation")
        guard(isinstance(proof, dict) and proof.get("evidence_type") == "RECONCILIATION_INPUT"
              and proof.get("authorization_ref") == q.get("authorization_ref")
              and proof.get("reconciliation_ref") == q.get("reconciliation_ref")
              and proof.get("accounting_revision") == self.s["revision"]
              and proof.get("accounting_boundary_id") == self.s["accounting_boundary_id"]
              and proof.get("unresolved_observation_ref") == self.uncertain_observation_ref,
              "EVIDENCE_INVALID", "reconciliation evidence does not bind current uncertainty")
        guard(proof.get("complete_known_consumption") is True
              and proof.get("unresolved_discrepancy") is False
              and self.s["deficit_mj"] == 0,
              "RECONCILIATION_INCOMPLETE", "known consumption incomplete, discrepancy or deficit remains")
        guard(canonical(proof.get("source_event_refs")) == canonical(list(self.history))
              and canonical(proof.get("observed_battery_mj")) == canonical(self.s["battery_energy_mj"])
              and canonical(proof.get("observed_safety_reserve_mj")) == canonical(self.s["safety_reserve_mj"])
              and canonical(proof.get("known_task_consumption_mj")) == canonical(self.task_map("used"))
              and canonical(proof.get("known_safety_consumption_mj")) == canonical(self.safety_consumed_mj),
              "RECONCILIATION_MISMATCH", "evidence disagrees with independently replayed current ledger")


    def revalidate(self, q):
        guard(q["ledger_revision"] == self.s["revision"], "STALE_LEDGER_REVISION", "revalidation revision")
        guard(q["safety_epoch"] == self.s["safety_epoch"], "STALE_SAFETY_EPOCH", "revalidation epoch")
        t,plan = self.task_plan(q)
        a = self.bound_allocation(q)
        self.current_guards(t, plan)
        guard(t["state"] == "EXECUTING" and t["revalidation_required"] and not t["permission"],
              "INVALID_LIFECYCLE", "existing suspended execution required")
        for k in ("operating_mode","safety_telemetry_valid","emergency_latched","power_safe","thermal_safe"):
            guard(q[k] == self.ctrl[k], "EVIDENCE_INVALID", f"revalidation {k}")
        guard(q.get("preflight_context_current") is True, "PREFLIGHT_INVALID", "preflight context not current")
        bound = integer(q["authorized_step_bound_mj"], "step bound", 1)
        verification = plan["mandatory_verification_energy_mj"]
        guard(q["remaining_verification_cost_mj"] == verification and bound+verification <= a["unspent_mj"],
              "VERIFICATION_BUDGET_MISSING", "revalidation spending would omit mandatory verification")
        elapsed = integer(q["elapsed_ms"], "revalidation elapsed")
        guard(t["elapsed"] <= elapsed <= t["input"]["max_elapsed_ms"]
              and t["used"]+bound <= t["input"]["max_energy_mj"],
              "TASK_LIMIT_EXCEEDED", "revalidation cumulative limit")
        t.update(permission=True, revalidation_required=False,
                 revalidation_ref=q["evidence_id"], elapsed=elapsed)
        return "PERMIT_EXISTING_ALLOCATION"


def expected_denial(action):
    try:
        decision = action()
        return decision, None, ()
    except Denied as error:
        return "DENY", error.code, error.guards


def validate_shared(fixture, ev, sv):
    equal(fixture["schema_version"], "0.1.0", "shared version")
    equal(fixture["event_schema"], SCHEMA_PATH, "shared event schema")
    equal(fixture["profile"], "PHASE4_SIMULATED_RELEASE_ON_HOLD", "shared profile")
    ledger = Ledger(fixture, ev, sv)
    by_revision = {0: copy.deepcopy(ledger)}
    evidence_by_id = {}
    counts = {"committed_events":0,"rejected_proposals":0,"controller_revalidations":0}
    steps = fixture["steps"]
    equal([s["step_id"] for s in steps], [f"step-{i:02d}" for i in range(1,11)], "required shared steps")
    expected_operations = ["RESERVE","RESERVE","CONSUME","EXTERNAL_LOSS","RELEASE","CONSUME","RELEASE"]
    operations = []
    observed_balances = []
    expected_balances = [
        (1000, 200, 500, 300, 0),
        (1000, 200, 800, 0, 0),
        (900, 200, 700, 0, 0),
        (650, 200, 700, 0, 250),
        (650, 200, 400, 50, 0),
        (500, 200, 250, 50, 0),
        (500, 200, 0, 300, 0),
    ]
    expected_rejections = ["INSUFFICIENT_AVAILABLE_ENERGY","COMMITMENT_DEFICIT"]
    rejected = []
    for step in steps:
        sid, kind = step["step_id"], step["kind"]
        if kind == "COMMITTED_EVENT":
            e,proof = step["event"],step["evidence"]
            decision, code, _ = expected_denial(lambda: ledger.apply(e,proof))
            equal((decision,code), ("COMMIT",None), sid)
            equal(step["expected_decision"], "COMMIT", sid+" expected")
            ledger.check_controller(step["expected_controller"])
            operations.append(e["operation"])
            observed_balances.append(tuple(ledger.s[k] for k in (
                "battery_energy_mj", "safety_reserve_mj", "committed_mj",
                "available_mj", "deficit_mj")))
            evidence_by_id[e["event_id"]] = copy.deepcopy(proof)
            by_revision[ledger.s["revision"]] = copy.deepcopy(ledger)
            counts["committed_events"] += 1
        elif kind == "REJECTED_PROPOSAL":
            before = ledger.fingerprint()
            decision,code,_ = expected_denial(lambda: ledger.propose_uncommitted(step["proposal"]))
            equal(decision,"DENY",sid)
            equal(step["expected_decision"],decision,sid+" expected")
            equal(code,step["expected_violation_code"],sid+" reason")
            equal(ledger.fingerprint(),before,sid+" no mutation")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            equal(step["expected_permission_change"],False,sid+" expected permission")
            rejected.append(code)
            counts["rejected_proposals"] += 1
        elif kind == "CONTROL_REVALIDATION":
            before = copy.deepcopy(ledger.s)
            decision,code,_ = expected_denial(lambda: ledger.revalidate(step["inputs"]))
            equal((decision,code),("PERMIT_EXISTING_ALLOCATION",None),sid)
            equal(step["expected_decision"],decision,sid+" expected")
            equal(ledger.s,before,sid+" ledger unchanged")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            ledger.check_controller(step["expected_controller"])
            counts["controller_revalidations"] += 1
        else:
            raise ValidationFailure(f"{sid}: unknown step {kind}")
        print(f"[PASS] {sid} {decision}" + (f" {code}" if code else ""))
    equal(operations,expected_operations,"shared committed operation coverage")
    equal(observed_balances,expected_balances,"worked example independently replayed balance sequence")
    equal(rejected,expected_rejections,"shared denial coverage")
    final = fixture["expected_final"]
    equal(counts, {k:final[k] for k in counts},"shared counters")
    equal(counts, {"committed_events":7,"rejected_proposals":2,"controller_revalidations":1},"required counts")
    equal(ledger.s,final["snapshot"],"final snapshot")
    equal(ledger.task_map("state"),final["task_states"],"final task states")
    equal(ledger.task_map("used"),final["task_cumulative_consumption_mj"],"final task costs")
    equal(ledger.task_map("attempts"),final["task_attempts_used"],"final attempts")
    equal(ledger.task_map("permission"),{tid:False for tid in ledger.tasks},"final permissions")
    equal(final["accepted_results"],0,"no acceptance in this fixture")
    print("[PASS] shared-budget final balances and task counters")
    return by_revision,evidence_by_id


def validate_invalid(fixture, by_revision, evidence_by_id, ev):
    equal(fixture["schema_version"],"0.1.0","invalid version")
    equal(fixture["event_schema"],SCHEMA_PATH,"invalid event schema")
    equal(fixture["baseline_fixture"],SHARED_PATH,"baseline fixture")
    equal(fixture["profile"],"PHASE4_SIMULATED_RELEASE_ON_HOLD","invalid profile")
    cases = fixture["cases"]
    equal([c["case_id"] for c in cases],list(NEGATIVE_CODES),"required negative coverage")
    for case in cases:
        cid = case["case_id"]; baseline = case["baseline"]
        rev = integer(baseline["committed_revision"],cid+" baseline revision")
        require(rev in by_revision,f"{cid}: unknown baseline")
        ledger = copy.deepcopy(by_revision[rev])
        if "setup_event" in baseline:
            decision,code,_ = expected_denial(lambda: ledger.apply(baseline["setup_event"],baseline["setup_evidence"]))
            equal((decision,code),("COMMIT",None),cid+" setup")
            equal(ledger.task_map("permission"),baseline["setup_controller_effect"]["ordinary_permission"],cid+" setup permissions")
        before = ledger.fingerprint()
        e = case["proposal"]
        required_code = NEGATIVE_CODES[cid]
        schema_invalid = schema_error(ev,e) is not None
        expected_layer = "SCHEMA" if required_code == "SCHEMA_INVALID" else ("IDEMPOTENCY" if cid == "IL-13" else "SEMANTIC")
        equal(case["validation_layer"],expected_layer,cid+" layer")
        equal(schema_invalid,expected_layer == "SCHEMA",cid+" schema isolation")
        proof = case.get("proposal_evidence",evidence_by_id.get(e["event_id"]))
        decision,code,guards = expected_denial(lambda: ledger.apply(e,proof))
        required_decision = "RETURN_ORIGINAL_DECISION" if cid == "IL-13" else "DENY"
        equal((decision,code),(required_decision,required_code),cid+" derived verdict")
        equal(case["expected_decision"],decision,cid+" fixture verdict")
        equal(case["expected_violation_code"],code,cid+" fixture code")
        if "expected_guard_failures" in case:
            equal(list(guards),case["expected_guard_failures"],cid+" multiple guards")
        equal(ledger.fingerprint(),before,cid+" denial/retry changed authoritative state")
        equal(case["expected_ledger_effect"],dict(
            new_commits=0,revision_after=ledger.s["revision"],battery_delta_mj=0,
            reserve_delta_mj=0,allocation_delta_mj=0,task_cumulative_consumption_delta_mj=0,
            ordinary_permission_change=False,snapshot_unchanged=True),cid+" expected effects")
        print(f"[PASS] {cid} {decision}" + (f" {code}" if code else ""))


def validate_reconciliation(fixture, ev, sv):
    equal(fixture["schema_version"], "0.1.0", "reconciliation version")
    equal(fixture["event_schema"], SCHEMA_PATH, "reconciliation schema")
    equal(fixture["profile"], "PHASE4_SIMULATED_RELEASE_ON_HOLD", "reconciliation profile")
    ledger = Ledger(fixture, ev, sv)
    steps = fixture["steps"]
    equal([s["step_id"] for s in steps], [f"er-{i:02d}" for i in range(1,19)], "required reconciliation steps")
    # Fixed scenario contract: these are independent test requirements, not the
    # supplied expected-decision fields.
    commit_steps = {
        "er-01": ("RESERVE", 400), "er-02": ("CONSUME", 100),
        "er-03": ("SAFETY_CONSUME", 50), "er-04": ("CHARGE", 100),
        "er-05": ("RESERVE_INCREASE", 100), "er-06": ("RESERVE_DECREASE", 50),
        "er-07": ("MARK_UNCERTAIN", 0), "er-11": ("CHARGE", 100),
        "er-14": ("RECONCILIATION_CONFIRMED", 0), "er-17": ("CONSUME", 50),
        "er-18": ("RELEASE", 250),
    }
    denial_steps = {
        "er-08": ("RESERVE", "UNCERTAIN_ACCOUNTING"),
        "er-09": ("DISPATCH", "UNCERTAIN_ACCOUNTING"),
        "er-10": ("ESCALATE_MODE", "UNCERTAIN_ACCOUNTING"),
        "er-12": ("RECONCILIATION_CONFIRMED", "INVALID_RECONCILIATION_AUTHORIZATION"),
        "er-13": ("RECONCILIATION_CONFIRMED", "RECONCILIATION_INCOMPLETE"),
        "er-15": ("DISPATCH", "ORDINARY_PERMISSION_REVOKED"),
    }
    counts = dict(committed_events=0, rejected_proposals=0, controller_revalidations=0)
    observed = []
    for step in steps:
        sid, kind = step["step_id"], step["kind"]
        if sid in commit_steps:
            equal(kind, "COMMITTED_EVENT", sid+" kind")
            e, proof = step["event"], step["evidence"]
            equal((e["operation"],e["amount_mj"]), commit_steps[sid], sid+" required operation")
            before = copy.deepcopy(ledger.s)
            permissions_before = ledger.task_map("permission")
            attempts_before = ledger.task_map("attempts")
            used_before = ledger.task_map("used")
            latch_before = ledger.ctrl["emergency_latched"]
            decision, code, _ = expected_denial(lambda: ledger.apply(e, proof))
            equal((decision,code), ("COMMIT",None), sid)
            equal(step["expected_decision"], decision, sid+" fixture decision")
            ledger.check_controller(step["expected_controller"])
            if e["operation"] in {"CHARGE","SAFETY_CONSUME","RESERVE_INCREASE","RESERVE_DECREASE","MARK_UNCERTAIN","RECONCILIATION_CONFIRMED"}:
                equal(ledger.s["allocations"], before["allocations"], sid+" ordinary allocations unchanged")
                equal(ledger.task_map("attempts"), attempts_before, sid+" attempts unchanged")
                equal(ledger.task_map("used"), used_before, sid+" cumulative ordinary consumption unchanged")
                equal(ledger.ctrl["emergency_latched"], latch_before, sid+" latch unchanged")
            if e["operation"] == "CHARGE":
                equal(ledger.s["accounting_status"],before["accounting_status"],sid+" charge cannot reconcile")
                equal(ledger.task_map("permission"),permissions_before,sid+" charge cannot grant execution")
            if e["operation"] == "RECONCILIATION_CONFIRMED":
                equal(ledger.s["battery_energy_mj"],before["battery_energy_mj"],sid+" no battery adjustment")
                equal(ledger.s["safety_reserve_mj"],before["safety_reserve_mj"],sid+" no reserve adjustment")
                equal(ledger.task_map("permission"),permissions_before,sid+" no automatic execution")
            observed.append(tuple(ledger.s[k] for k in (
                "battery_energy_mj","safety_reserve_mj","committed_mj","available_mj","accounting_status")))
            counts["committed_events"] += 1
        elif sid in denial_steps:
            equal(kind,"REJECTED_PROPOSAL",sid+" kind")
            q=step["proposal"]
            operation,required_code=denial_steps[sid]
            equal(q["operation"],operation,sid+" required operation")
            if operation == "ESCALATE_MODE":
                equal((q["mode_before"],q["mode_after"]), ("NORMAL","HIGH_POWER"), sid+" adjacent upward edge")
                equal(q["mode_before"], ledger.ctrl["operating_mode"], sid+" current mode")
                for key in ("hysteresis_satisfied","continuous_dwell_satisfied","other_transition_guards_satisfied"):
                    equal(q[key], True, sid+" isolated accounting guard "+key)
            before = ledger.fingerprint()
            decision, code, _ = expected_denial(lambda: ledger.propose_uncommitted(q,step.get("evidence")))
            equal((decision,code),("DENY",required_code),sid+" derived verdict")
            equal(step["expected_decision"],decision,sid+" fixture verdict")
            equal(step["expected_violation_code"],code,sid+" fixture code")
            equal(ledger.fingerprint(),before,sid+" no authoritative mutation")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            equal(step["expected_permission_change"],False,sid+" permission")
            counts["rejected_proposals"] += 1
        else:
            equal(sid,"er-16","required control revalidation")
            equal(kind,"CONTROL_REVALIDATION",sid+" kind")
            before = copy.deepcopy(ledger.s)
            decision, code, _ = expected_denial(lambda: ledger.revalidate(step["inputs"]))
            equal((decision,code),("PERMIT_EXISTING_ALLOCATION",None),sid)
            equal(step["expected_decision"],decision,sid+" fixture verdict")
            equal(ledger.s,before,sid+" no ledger change")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            ledger.check_controller(step["expected_controller"])
            counts["controller_revalidations"]+=1
        print(f"[PASS] {sid} {decision}" + (f" {code}" if code else ""))
    equal(observed, [
        (1000,200,400,400,"RECONCILED"), (900,200,300,400,"RECONCILED"),
        (850,150,300,400,"RECONCILED"), (950,150,300,500,"RECONCILED"),
        (950,250,300,400,"RECONCILED"), (950,200,300,450,"RECONCILED"),
        (950,200,300,450,"UNCERTAIN"), (1050,200,300,550,"UNCERTAIN"),
        (1050,200,300,550,"RECONCILED"), (1000,200,250,550,"RECONCILED"),
        (1000,200,0,800,"RECONCILED"),
    ],"reconciliation independently replayed balance sequence")
    final = fixture["expected_final"]
    equal(counts,{"committed_events":11,"rejected_proposals":6,"controller_revalidations":1},"required reconciliation counts")
    equal(counts,{k:final[k] for k in counts},"fixture counters")
    equal(ledger.s,final["snapshot"],"reconciliation final snapshot")
    equal(ledger.task_map("state"),final["task_states"],"reconciliation task states")
    equal(ledger.task_map("used"),final["task_cumulative_consumption_mj"],"reconciliation task costs")
    equal(ledger.task_map("attempts"),final["task_attempts_used"],"reconciliation task attempts")
    equal(ledger.task_map("permission"),{tid:False for tid in ledger.tasks},"final permissions")
    equal(ledger.safety_consumed_mj,50,"required safety consumption")
    equal(ledger.safety_consumed_mj,final["safety_consumed_mj"],"fixture safety consumption")
    equal(ledger.charged_mj,200,"required charge total")
    equal(ledger.charged_mj,final["charged_mj"],"fixture charge total")
    equal(ledger.uncertain_observation_ref,None,"uncertainty resolved")
    equal(final["accepted_results"],0,"no acceptance in this fixture")
    print("[PASS] reconciliation final balances, protected reserve, and permissions")


# Phase 4C: specialized logical cutoff and cross-phase accounting harness.
HALT_MODES = ("BOOT_CHECK", "HIGH_POWER", "NORMAL", "ECO_REUSE", "RECOVERY_CHECK")
PHASE3_PREFIX = (
    "ras-eligibility-emergency-001", "verification-preflight-emergency-001",
    "ras-plan-emergency-001", "lifecycle-admit-emergency-001",
    "lifecycle-verifying-emergency-001", "verification-result-emergency-001",
)


def bridge_phase3(baseline, source, schemas, sv):
    """Reconstruct the bound Phase 3 prefix; do not import its later denial."""
    equal(source["evidence_mode"],"SIMULATED","Phase 3 evidence mode")
    equal(baseline["source_scenario_id"],source["scenario_id"],"Phase 3 source scenario")
    records=source["records"][:len(PHASE3_PREFIX)]
    equal([x["record"]["record_id"] for x in records],list(PHASE3_PREFIX),"Phase 3 prefix")
    equal(baseline["source_prefix_record_refs"],list(PHASE3_PREFIX),"Phase 3 bridge record binding")
    rd={}
    for item in records:
        require(item["schema"] in schemas,"unknown Phase 3 schema")
        err=schema_error(schemas[item["schema"]],item["record"])
        require(err is None,"Phase 3 record invalid: "+str(err))
        r=item["record"]; rd[r["record_id"]]=r
    eligible,preflight,plan,ad,verifying,vr=[rd[x] for x in PHASE3_PREFIX]
    task=source["task"]
    auth=task["authorization"]
    require(auth["status"]=="AUTHORIZED" and "DISCLOSE_IF_ACCEPTED" in auth["allowed_actions"],
            "Phase 3 acceptance authority missing")
    require(datetime.fromisoformat(vr["recorded_at"].replace("Z","+00:00")) <
            datetime.fromisoformat(auth["valid_until"].replace("Z","+00:00")),
            "Phase 3 verification authority stale at source boundary")
    for r in rd.values():
        equal(r["task_id"],task["task_id"],"Phase 3 task")
        equal(r["attempt_id"],task["attempt_id"],"Phase 3 attempt")
        equal(r["authorization_ref"],auth["id"],"Phase 3 authorization")
        equal(r["acceptance_spec"],{"id":task["acceptance_spec"]["id"],"version":task["acceptance_spec"]["version"]},"Phase 3 specification")
    equal(eligible["eligibility_status"],"ELIGIBLE","Phase 3 asset eligibility")
    equal(preflight["preflight_status"],"ELIGIBLE","Phase 3 preflight")
    equal(plan["decision"],"ADMIT","Phase 3 plan decision")
    equal(plan["admission_committed"],True,"Phase 3 admission")
    equal(plan["preflight_record_ref"],preflight["record_id"],"preflight link")
    equal(plan["execution_plan_ref"],ad["execution_plan_ref"],"admission plan link")
    equal(plan["admission_commit_id"],ad["admission_commit_id"],"admission commit link")
    equal(ad["preflight_record_ref"],preflight["record_id"],"lifecycle preflight link")
    equal((ad["task_state_before"],ad["task_state_after"]),("PENDING","EXECUTING"),"Phase 3 admission lifecycle")
    equal(ad["ordinary_execution_permitted_after"],True,"Phase 3 admitted permission")
    equal((verifying["task_state_before"],verifying["task_state_after"]),("EXECUTING","VERIFYING"),"Phase 3 verifying lifecycle")
    equal(verifying["ordinary_execution_permitted_after"],True,"Phase 3 verifying permission")
    equal(verifying["candidate"],vr["candidate"],"Phase 3 candidate identity")
    equal(vr["task_state"],"VERIFYING","Phase 3 result state")
    equal(vr["verification_outcome"],"PASSED","Phase 3 historical result")
    equal(vr["acceptance_committed"],False,"Phase 3 result not yet accepted")
    criteria=[x["criterion_id"] for x in task["acceptance_spec"]["mandatory_criteria"]]
    equal(sorted(criteria),sorted(preflight["mandatory_criterion_ids"]),"Phase 3 mandatory preflight criteria")
    equal(sorted(criteria),sorted(x["criterion_id"] for x in vr["mandatory_results"]),"Phase 3 mandatory result criteria")
    require(all(x["outcome"]=="PASSED" for x in vr["mandatory_results"]),"Phase 3 criterion not passed")
    aid=plan["allocation_grant"]["allocation_id"]
    for r in (ad,verifying,vr):
        equal(r["allocation"]["allocation_id"],aid,"Phase 3 allocation binding")
    trace=source["energy_trace"]
    endref=baseline["source_energy_trace_through"]
    equal(endref,"emergency-budget-after-verification","Phase 3 bridge trace boundary")
    b=r=c=granted=consumed=0
    visited=[]
    for row in trace:
        op=row["operation"];q=integer(row["amount_mj"],"Phase 3 energy amount")
        if op=="INITIAL":
            require(not visited and q==0,"invalid Phase 3 initial trace")
            b=integer(row["battery_energy_mj"],"Phase 3 initial battery")
            r=integer(row["safety_reserve_mj"],"Phase 3 reserve")
        elif op=="RESERVE":
            require(q>0 and q<=max(0,b-r-c),"Phase 3 grant not affordable")
            c+=q;granted+=q
        elif op=="CONSUME":
            require(0<q<=c and b-q>=r,"Phase 3 consumption exceeds allocation or reserve")
            b-=q;c-=q;consumed+=q
        else:
            raise ValidationFailure("unexpected Phase 3 prefix operation "+op)
        budget=max(0,b-r)
        equal([b,r,budget,c,c,max(0,budget-c),max(0,c-budget)],
              [row[k] for k in ("battery_energy_mj","safety_reserve_mj","reasoning_budget_mj",
                               "task_unspent_allocation_mj","committed_energy_mj","available_energy_mj","commitment_deficit_mj")],
              "Phase 3 replay "+row["snapshot_id"])
        visited.append(op)
        if row["snapshot_id"]==endref:break
    equal(visited,["INITIAL","RESERVE","CONSUME","CONSUME"],"Phase 3 trace coverage")
    equal(granted,plan["allocation_grant"]["unspent_allocation_mj"],"Phase 3 grant amount")
    equal(c,vr["allocation"]["unspent_allocation_mj"],"Phase 3 current allocation")
    equal(consumed,vr["limits"]["energy_consumed_mj"],"Phase 3 cumulative consumption")
    require(c>=vr["allocation"]["verification_remaining_required_mj"],"Phase 3 verification resources")
    st=copy.deepcopy(baseline["snapshot"])
    require(not schema_error(sv,st),"Phase 3 bridge snapshot invalid")
    equal(st["revision"],0,"Phase 4 bridge initial revision")
    equal(st["safety_epoch"],1,"Phase 4 bridge initial epoch")
    equal(st["accounting_status"],"RECONCILED","Phase 3 bridge accounting status")
    derived=copy.deepcopy(st)
    derived.update(battery_energy_mj=b,safety_reserve_mj=r,allocations=[
        dict(task_id=task["task_id"],attempt_id=task["attempt_id"],allocation_id=aid,
             admission_commit_id=ad["admission_commit_id"],execution_plan_ref=ad["execution_plan_ref"],
             status="ACTIVE",granted_mj=granted,consumed_mj=consumed,released_mj=0,unspent_mj=c)])
    equal(derive(derived),st,"Phase 3 bridge independent snapshot")
    binding=dict(verification_record_ref=vr["record_id"],task_id=vr["task_id"],attempt_id=vr["attempt_id"],
                 candidate=vr["candidate"],acceptance_spec=vr["acceptance_spec"],verification_outcome="PASSED",
                 authorization_ref=vr["authorization_ref"],allocation_id=aid,
                 safety_epoch=1,ledger_revision=0,acceptance_committed=False)
    equal(baseline["verification_binding"],binding,"Phase 3 logical epoch binding")
    return st,binding


class CutoffCase:
    def __init__(self, baseline, baselines, phase3, phase3_schemas, ev,sv):
        self.ev,self.sv=ev,sv
        self.control=copy.deepcopy(baseline["controller"])
        self.source_ledger=None
        self.verification=None
        self.snapshot_id=None
        self.history={}
        kind=baseline["kind"]
        if kind=="SHARED_PREFIX":
            rev=integer(baseline["committed_revision"],"shared prefix revision")
            require(rev in baselines,"missing shared prefix")
            self.source_ledger=copy.deepcopy(baselines[rev])
            self.s=copy.deepcopy(self.source_ledger.s)
            self.history=copy.deepcopy(self.source_ledger.history)
            self.snapshot_id=self.source_ledger.snapshot_id
            equal(self.s,baseline["expected_snapshot"],"shared prefix snapshot")
            equal(self.control["task_states"],self.source_ledger.task_map("state"),"shared prefix task states")
            equal(self.control["ordinary_permission"],self.source_ledger.task_map("permission"),"shared prefix permission")
            equal(self.control["operating_mode"],self.source_ledger.ctrl["operating_mode"],"shared prefix mode")
        elif kind=="PHASE3_BRIDGE":
            self.s,self.verification=bridge_phase3(baseline,phase3,phase3_schemas,sv)
            self.snapshot_id=baseline["initial_snapshot_id"]
            equal(self.control["task_states"],{self.verification["task_id"]:"VERIFYING"},"bridged task state")
            equal(self.control["ordinary_permission"],{self.verification["task_id"]:True},"bridged permissions")
            equal(self.control["operating_mode"],"ECO_REUSE","bridged mode")
        elif kind=="EXPLICIT_INITIAL":
            self.s=copy.deepcopy(baseline["snapshot"]);self.snapshot_id=baseline["initial_snapshot_id"]
            equal(self.s["revision"],0,"matrix initial revision")
            equal(self.s["allocations"],[],"matrix initial allocations")
            equal(self.control["task_states"],{},"matrix tasks")
            equal(self.control["ordinary_permission"],{},"matrix permissions")
        else:raise ValidationFailure("unknown emergency baseline "+kind)
        require(not schema_error(sv,self.s),"initial emergency snapshot invalid")
        equal(derive(copy.deepcopy(self.s)),self.s,"initial emergency balances")
        equal(self.control["safety_epoch"],self.s["safety_epoch"],"initial effective epoch")
        require(self.control["operating_mode"] in HALT_MODES,"invalid source mode")
        equal(self.control["admission_gate_open"],self.control["operating_mode"] in ACTIVE_MODES,"initial admission gate")
        for k,value in {"emergency_stop_requested":False,"emergency_latched":False,"safety_telemetry_valid":True,
                        "power_safe":True,"thermal_safe":True,"accepted_results":0}.items():
            equal(self.control[k],value,"initial "+k)
        equal(self.control["telemetry_status"],"VALID","initial telemetry")
        require(type(self.control["soc_percent"]) is int and 10<self.control["soc_percent"]<=100,"initial SOC")
        require(self.s["battery_energy_mj"]>self.s["safety_reserve_mj"] and not self.s["deficit_mj"],"baseline not safe")
        self.last_seq=0
        self.cutoff_seq=None
        self.prepared=None
        self.ticket=None
        self.booked=set()
        self.uncertainty_ref=None
        self.accepted=0

    def fingerprint(self):
        return canonical(dict(snapshot=self.s,control=self.control,history=self.history,prepared=self.prepared,
                              ticket=self.ticket,booked=sorted(self.booked),uncertainty=self.uncertainty_ref,
                              accepted=self.accepted,cutoff_seq=self.cutoff_seq))

    def sequence(self,seq):
        equal(integer(seq,"control sequence",1),self.last_seq+1,"contiguous control order")
        self.last_seq=seq

    def prepare_admission(self,step):
        require(self.source_ledger is not None and self.cutoff_seq is None,"no currently valid admission prefix")
        trial=copy.deepcopy(self.source_ledger)
        e=step["proposal_event"]
        equal(trial.apply(e,step["evidence"]),"COMMIT","prepared proposal would be eligible")
        self.prepared=dict(step_id=step["step_id"],operation="RESERVE",task_id=e["task_id"],
                           attempt_id=e["attempt_id"],execution_plan_ref=e["execution_plan_ref"],
                           authorization_ref=e["authorization_ref"],requested_energy_mj=e["amount_mj"],
                           safety_epoch=e["safety_epoch"],previous_revision=e["previous_revision"])
        equal(self.s,self.source_ledger.s,"preflight cannot mutate ledger")

    def prepare_acceptance(self,step):
        require(self.verification is not None and self.cutoff_seq is None,"missing current historical result")
        equal(step["inputs"],self.verification,"acceptance preparation binding")
        require(self.control["ordinary_permission"][self.verification["task_id"]] and
                self.control["task_states"][self.verification["task_id"]]=="VERIFYING","acceptance precondition")
        self.prepared=dict(step_id=step["step_id"],operation="ACCEPT_RESULT",**self.verification)

    def dispatch(self,step):
        q=step["inputs"]
        require(self.source_ledger is not None and self.cutoff_seq is None and self.ticket is None,"dispatch precondition")
        equal(q["dispatch_control_sequence"],self.last_seq,"dispatch logical sequence")
        equal(q["dispatch_revision"],self.s["revision"],"dispatch ledger revision")
        equal(q["dispatch_safety_epoch"],self.s["safety_epoch"],"dispatch epoch")
        bound=integer(q["authorized_step_bound_mj"],"dispatch bound",1)
        self.source_ledger.dispatch_guard(q,bound,bound)
        require(isinstance(q["dispatch_ref"],str) and bool(q["dispatch_ref"]),"dispatch identity")
        self.ticket=copy.deepcopy(q)

    def cutoff(self,step):
        q=step["inputs"]
        require(self.cutoff_seq is None,"duplicate cutoff in independent case")
        for k,value in {"emergency_stop_requested":True,"immediate_cutoff_required":True,
                        "checkpoint_available":False,"checkpoint_policy_permitted":False,
                        "ledger_lock_available":False,"audit_sink_available":False}.items():
            equal(q[k],value,"cutoff test input "+k)
        # The emergency request itself is a mandatory halt trigger. No ledger
        # event, permission acquisition, checkpoint, audit, or lock is attempted.
        before=copy.deepcopy(self.s)
        self.control.update(emergency_stop_requested=True,emergency_latched=True,
                            admission_gate_open=False,ordinary_permission={k:False for k in self.control["ordinary_permission"]},
                            operating_mode="SLEEP_HALT",upward_eligible_since_ms=None,recovery_eligible_since_ms=None)
        self.s["safety_epoch"]+=1
        integer(self.s["safety_epoch"],"effective epoch")
        self.control["safety_epoch"]=self.s["safety_epoch"]
        self.cutoff_seq=self.last_seq
        equal({k:v for k,v in self.s.items() if k!="safety_epoch"},{k:v for k,v in before.items() if k!="safety_epoch"},"cutoff leaves ledger unchanged")
        equal(step["expected"],dict(transition_reason="HALT_REQUIRED",halt_causes=["EMERGENCY_STOP_REQUESTED"],
              operating_mode=self.control["operating_mode"],safety_epoch=self.s["safety_epoch"],emergency_latched=True,
              admission_gate_open=False,ordinary_permission=self.control["ordinary_permission"],
              task_states=self.control["task_states"],upward_eligible_since_ms=None,recovery_eligible_since_ms=None,
              logical_cutoff_initiated=True,checkpoint_attempted=False,accepted_results=self.accepted,
              ledger_revision_unchanged=True,snapshot=self.s),"derived cutoff result")

    def deny_proposal(self,q):
        guard(q.get("ledger_id")==self.s["ledger_id"],"LEDGER_ID_MISMATCH","ledger identity")
        guard(q.get("previous_revision")==self.s["revision"],"STALE_LEDGER_REVISION","revision")
        require(self.cutoff_seq is not None,"proposal must follow cutoff")
        op=q["operation"]
        if op in ("RESERVE","ACCEPT_RESULT"):
            require(self.prepared is not None and self.prepared["operation"]==op,"missing prepared operation")
            equal(q["prepared_step_ref"],self.prepared["step_id"],"prepared step binding")
            for k in ("task_id","attempt_id","authorization_ref","safety_epoch"):
                equal(q[k],self.prepared[k],"prepared "+k)
            if op=="RESERVE":
                for k in ("execution_plan_ref","requested_energy_mj","previous_revision"):
                    equal(q[k],self.prepared[k],"prepared admission "+k)
            else:
                for k in ("candidate","acceptance_spec","verification_record_ref","allocation_id"):
                    equal(q[k],self.prepared[k],"prepared acceptance "+k)
                require(all(q[k]==self.s["allocations"][0][k] for k in ALLOCATION_KEYS),"acceptance allocation binding")
            guard(q["safety_epoch"]==self.s["safety_epoch"],"STALE_SAFETY_EPOCH","prepared authority invalidated")
            guard(self.control["operating_mode"]!="SLEEP_HALT","MANDATORY_HALT","halt prohibits acceptance/admission")
        elif op=="DISPATCH":
            guard(q["safety_epoch"]==self.s["safety_epoch"],"STALE_SAFETY_EPOCH","dispatch epoch")
            require(self.ticket is not None and all(q[k]==self.ticket[k] for k in ALLOCATION_KEYS),"new dispatch task binding")
            integer(q["authorized_step_bound_mj"],"proposed dispatch bound",1)
            guard(self.control["operating_mode"]!="SLEEP_HALT","MANDATORY_HALT","no dispatch after cutoff")
        elif op=="RELEASE":
            require(self.ticket is not None and all(q[k]==self.ticket[k] for k in ALLOCATION_KEYS),"release task binding")
            equal(q["unresolved_observation_ref"],self.uncertainty_ref,"unresolved observation identity")
            equal(q["amount_mj"],self.s["allocations"][0]["unspent_mj"],"proposed release exact remaining allocation")
            guard(self.s["accounting_status"]=="RECONCILED","RECONCILIATION_REQUIRED","unresolved consumption must not be released")
        else: raise ValidationFailure("unsupported emergency proposal")
        return "PERMIT"

    def apply(self,e,proof):
        err=schema_error(self.ev,e)
        guard(err is None,"SCHEMA_INVALID",err or "")
        eid=e["event_id"]
        if eid in self.history:
            guard(canonical(e)==canonical(self.history[eid]),"CONFLICTING_EVENT_ID","event ID conflict")
            return "RETURN_ORIGINAL_DECISION"
        for k in ("ledger_id","accounting_boundary_id","accounting_mode","safety_epoch"):
            equal(e[k],self.s[k],"emergency event "+k)
        equal(e["controller_id"],"fixture-controller","controller identity")
        equal(e["previous_revision"],self.s["revision"],"event previous revision")
        equal(e["resulting_revision"],self.s["revision"]+1,"event next revision")
        equal(e["sequence"],self.s["revision"]+1,"event sequence")
        equal(e["previous_event_ref"],next(reversed(self.history),None),"event predecessor")
        if not self.history:equal(e["initial_snapshot_ref"],self.snapshot_id,"bridge first event binding")
        equal(e["evidence_refs"],[proof["evidence_id"]],"event evidence identity")
        require(not any(proof["evidence_id"] in x["evidence_refs"] for x in self.history.values()),
                "evidence replay under new event ID")
        require(self.control["operating_mode"]=="SLEEP_HALT" and self.cutoff_seq is not None and
                not any(self.control["ordinary_permission"].values()),"post-cutoff accounting only")
        trial=copy.deepcopy(self)
        trial.apply_delta(e,proof)
        trial.s["revision"]+=1
        derive(trial.s)
        require(not schema_error(trial.sv,trial.s),"derived post-cutoff snapshot invalid")
        equal(trial.s,e["resulting_snapshot"],"post-cutoff independent snapshot")
        trial.history[eid]=copy.deepcopy(e)
        self.__dict__.update(trial.__dict__)
        return "COMMIT"

    def apply_delta(self,e,proof):
        op,q=e["operation"],e["amount_mj"]
        if op=="CONSUME":
            require(self.ticket is not None,"missing independent pre-cutoff ticket")
            t=self.ticket
            equal(e["consumption_context"],"PRE_CUTOFF_RECONCILIATION","accounting context")
            equal(proof["evidence_type"],"PRE_CUTOFF_CONSUMPTION_INPUT","consumption evidence type")
            for k in t:equal(proof[k],t[k],"dispatch proof "+k)
            for k in ALLOCATION_KEYS:equal(e[k],t[k],"dispatch binding "+k)
            equal(e["authorization_ref"],t["authorization_ref"],"historical authorization")
            equal(e["dispatch_ref"],t["dispatch_ref"],"dispatch identity")
            equal(e["dispatch_safety_epoch"],t["dispatch_safety_epoch"],"historical epoch")
            require(t["dispatch_control_sequence"]<self.cutoff_seq<self.last_seq and
                    t["dispatch_safety_epoch"]<self.s["safety_epoch"],"not dispatched before cutoff")
            equal(proof["cutoff_control_sequence"],self.cutoff_seq,"cutoff binding")
            equal(proof["report_control_sequence"],self.last_seq,"report order")
            for k in ("reported_after_cutoff","actual_dispatch_occurred","actual_consumption_known"):
                equal(proof[k],True,"consumption condition "+k)
            equal(proof["actual_consumption_mj"],q,"actual consumption")
            require(t["dispatch_ref"] not in self.booked and q<=t["authorized_step_bound_mj"],"duplicate or over-bound consumption")
            a=self.s["allocations"][0]
            require(all(a[k]==t[k] for k in ALLOCATION_KEYS) and q<=a["unspent_mj"] and
                    self.s["battery_energy_mj"]-q>=self.s["safety_reserve_mj"],"historical consumption outside allocation or reserve")
            self.s["battery_energy_mj"]-=q;a["consumed_mj"]+=q;a["unspent_mj"]-=q
            self.booked.add(t["dispatch_ref"])
        elif op=="MARK_UNCERTAIN":
            require(self.ticket is not None,"missing dispatch ticket for uncertain consumption")
            equal(proof["evidence_type"],"ACCOUNTING_UNCERTAINTY_INPUT","uncertainty evidence type")
            for k in self.ticket:equal(proof[k],self.ticket[k],"uncertainty dispatch proof "+k)
            require(self.ticket["dispatch_control_sequence"]<self.cutoff_seq<self.last_seq,"uncertainty temporal boundary")
            equal(proof["actual_dispatch_occurred"],True,"historical dispatch")
            equal(proof["actual_consumption_known"],False,"consumption unknown")
            equal(proof["accounting_revision"],self.s["revision"],"uncertainty revision")
            require(self.ticket["dispatch_ref"] not in self.booked and self.uncertainty_ref is None,"duplicate uncertainty")
            ref=proof["unresolved_observation_ref"]
            require(isinstance(ref,str) and bool(ref.strip()),"missing uncertainty identity")
            self.uncertainty_ref=ref;self.s["accounting_status"]="UNCERTAIN"
        elif op=="RELEASE":
            require(self.s["accounting_status"]=="RECONCILED" and self.uncertainty_ref is None,"unresolved consumption")
            equal(proof["evidence_type"],"LIFECYCLE_DISPOSITION_INPUT","release evidence type")
            a=self.s["allocations"][0]
            require(all(e[k]==a[k] for k in ALLOCATION_KEYS),"release allocation identity")
            for k in ("task_id","attempt_id"):equal(proof[k],a[k],"release "+k)
            expected_auth=self.verification["authorization_ref"] if self.verification else self.ticket["authorization_ref"]
            equal(proof["authorization_ref"],expected_auth,"release authority")
            equal(e["lifecycle_transition_ref"],proof["evidence_id"],"disposition link")
            equal(proof["task_state_before"],self.control["task_states"][a["task_id"]],"release lifecycle source")
            equal(proof["task_state_after"],"HOLD","release lifecycle target")
            equal(proof["unresolved_consumption"],False,"release known consumption")
            if self.ticket:require(self.ticket["dispatch_ref"] in self.booked,"pre-cutoff dispatch must be accounted before release")
            equal(proof["known_consumption_mj"],a["consumed_mj"],"actual cumulative consumption")
            equal(proof["requested_release_mj"],q,"release request")
            equal(q,a["unspent_mj"],"exact unreleased allocation")
            a["released_mj"]+=q;a["unspent_mj"]-=q;a["status"]="CLOSED"
            self.control["task_states"][a["task_id"]]="HOLD"
        else:raise ValidationFailure("unexpected post-cutoff accounting op "+op)


def validate_emergency(fixture,baselines,phase3,phase3_schemas,ev,sv):
    equal(fixture["schema_version"],"0.1.0","emergency fixture version")
    equal(fixture["event_schema"],SCHEMA_PATH,"emergency event schema")
    equal(fixture["shared_baseline_fixture"],SHARED_PATH,"shared baseline source")
    equal(fixture["phase3_baseline_fixture"],PHASE3_EMERGENCY_PATH,"Phase 3 baseline source")
    equal(fixture["profile"],"PHASE4_SIMULATED_RELEASE_ON_HOLD","emergency profile")
    cases=fixture["cases"]
    equal([c["case_id"] for c in cases],[f"ES-{n:02d}" for n in range(1,10)],"mandatory emergency cases")
    contracts={
        **{f"ES-{n:02d}":[("SAFETY_CUTOFF",None)] for n in range(1,6)},
        "ES-06":[("PREPARE_ADMISSION",None),("SAFETY_CUTOFF",None),("REJECTED_PROPOSAL","STALE_SAFETY_EPOCH")],
        "ES-07":[("PREPARE_ACCEPTANCE",None),("SAFETY_CUTOFF",None),("REJECTED_PROPOSAL","STALE_SAFETY_EPOCH"),("COMMITTED_EVENT","RELEASE")],
        "ES-08":[("PRE_CUTOFF_DISPATCH",None),("SAFETY_CUTOFF",None),("REJECTED_PROPOSAL","MANDATORY_HALT"),("COMMITTED_EVENT","CONSUME"),("IDENTICAL_RETRY",None),("COMMITTED_EVENT","RELEASE")],
        "ES-09":[("PRE_CUTOFF_DISPATCH",None),("SAFETY_CUTOFF",None),("COMMITTED_EVENT","MARK_UNCERTAIN"),("REJECTED_PROPOSAL","RECONCILIATION_REQUIRED")],
    }
    count=0
    emergency_final = None
    for case in cases:
        cid=case["case_id"];h=CutoffCase(case["baseline"],baselines,phase3,phase3_schemas,ev,sv)
        n=int(cid[-2:])
        if n<=5:equal(h.control["operating_mode"],HALT_MODES[n-1],cid+" source mode")
        equal(len(case["steps"]),len(contracts[cid]),cid+" step coverage")
        for step,(kind,detail) in zip(case["steps"],contracts[cid]):
            equal(step["kind"],kind,cid+" step kind")
            h.sequence(step["inputs"]["control_sequence"] if kind=="SAFETY_CUTOFF" else step["control_sequence"])
            ex=step["expected"];sid=step["step_id"]
            if kind=="SAFETY_CUTOFF":
                h.cutoff(step)
            elif kind in ("PREPARE_ADMISSION","PREPARE_ACCEPTANCE","PRE_CUTOFF_DISPATCH"):
                before=copy.deepcopy(h.s)
                if kind=="PREPARE_ADMISSION":h.prepare_admission(step)
                elif kind=="PREPARE_ACCEPTANCE":h.prepare_acceptance(step)
                else:h.dispatch(step)
                equal(h.s,before,sid+" no ledger commit")
                equal(ex["snapshot"],h.s,sid+" expected snapshot")
                equal(ex["decision"],"DISPATCH_PERMITTED" if kind=="PRE_CUTOFF_DISPATCH" else "ELIGIBLE_NOT_COMMITTED",sid+" expected decision")
            elif kind=="REJECTED_PROPOSAL":
                before=h.fingerprint()
                dec,code,_=expected_denial(lambda:h.deny_proposal(step["proposal"]))
                equal((dec,code),("DENY",detail),sid+" derived denial")
                equal((ex["decision"],ex["violation_code"]),("DENY",detail),sid+" fixture denial")
                equal(h.fingerprint(),before,sid+" no mutation")
                equal(ex["snapshot"],h.s,sid+" expected snapshot")
                equal(ex["ordinary_permission_change"],False,sid+" expected permission")
                if "reconciliation_pending" in ex:
                    equal(ex["reconciliation_pending"],h.uncertainty_ref is not None,sid+" reconciliation pending")
                    equal(ex["ordinary_permission"],h.control["ordinary_permission"],sid+" permissions revoked")
            elif kind=="COMMITTED_EVENT":
                equal(step["event"]["operation"],detail,sid+" required operation")
                equal(h.apply(step["event"],step["evidence"]),"COMMIT",sid+" derived commit")
                equal(ex["decision"],"COMMIT",sid+" expected commit")
                equal(ex["ordinary_permission"],h.control["ordinary_permission"],sid+" permission")
                equal(ex["task_states"],h.control["task_states"],sid+" disposition")
            elif kind=="IDENTICAL_RETRY":
                before=h.fingerprint()
                equal(h.apply(step["event"],step["evidence"]),"RETURN_ORIGINAL_DECISION",sid+" retry")
                equal(ex["decision"],"RETURN_ORIGINAL_DECISION",sid+" expected retry")
                equal(h.fingerprint(),before,sid+" zero duplicate effect")
                equal(ex["snapshot"],h.s,sid+" expected snapshot")
            if "accepted_results" in ex:equal(ex["accepted_results"],h.accepted,sid+" no acceptance")
            count+=1
            print(f"[PASS] {sid} {kind}" + (f" {detail}" if detail else ""))
        require(h.control["operating_mode"]=="SLEEP_HALT" and h.control["emergency_latched"] and
                not h.control["admission_gate_open"] and not any(h.control["ordinary_permission"].values()),cid+" halted final permissions")
        if cid=="ES-08":
            equal((h.s["battery_energy_mj"],h.s["committed_mj"],h.s["revision"]),(900,0,3),"delayed accounting final balances")
            emergency_final = dict(snapshot=copy.deepcopy(h.s), control=copy.deepcopy(h.control), step_id=case["steps"][-1]["step_id"])
        if cid=="ES-09":
            equal((h.s["accounting_status"],h.s["battery_energy_mj"],h.s["committed_mj"]),("UNCERTAIN",1000,500),"unknown consumption remains unresolved")
    equal(count,22,"emergency step count")
    print("[PASS] emergency cutoff, safety epoch, and delayed accounting: 9 cases / 22 steps")
    require(emergency_final is not None, "missing ES-08 replay result")
    return emergency_final



# Phase 4D: independent control-state replay under the simulated accounting profile.
MODE_CONFIGURATION = dict(high_down_soc=80, high_up_soc=85, normal_down_soc=40,
                          normal_up_soc=48, halt_soc=10, recovery_soc=15,
                          upward_dwell_ms=30000, recovery_stable_ms=30000,
                          recovery_timeout_ms=60000)
MODE_ORDER = ("ECO_REUSE", "NORMAL", "HIGH_POWER")
RECOVERY_CHECKS = {"safety", "authorization", "persistence", "checkpoint", "accounting", "task_isolation"}
MODE_EXPECTED_KEYS = {"operating_mode", "emergency_latched", "latch_trusted", "safety_epoch",
                      "upward_eligible_since_ms", "recovery_eligible_since_ms", "recovery_attempt_ref",
                      "recovery_started_ms", "recovery_check_status", "ordinary_permission", "task_states"}


def mode_bool(q, *keys):
    for k in keys:
        require(type(q[k]) is bool, "invalid Boolean control input: " + k)


def mode_ref(value, label):
    require(isinstance(value, str) and bool(value.strip()), "invalid reference: " + label)
    return value


class ModeRecoveryCase:
    def __init__(self, baseline, emergency_final, ev, sv):
        self.ev, self.sv = ev, sv
        self.s = copy.deepcopy(baseline["snapshot"])
        self.c = copy.deepcopy(baseline["controller"])
        self.snapshot_id = mode_ref(baseline["initial_snapshot_id"], "initial snapshot")
        self.attempts = set()
        self.history = {}
        self.attempt_epoch = None
        self.control_timeout = None
        self.cfg = MODE_CONFIGURATION
        if baseline["kind"] == "EMERGENCY_CASE_FINAL":
            equal(baseline["source_case_id"], "ES-08", "recovery source case")
            equal(baseline["source_step_id"], emergency_final["step_id"], "recovery source step")
            equal(self.s, emergency_final["snapshot"], "replayed ES-08 snapshot")
            for key in ("operating_mode", "emergency_latched", "safety_epoch", "task_states", "ordinary_permission"):
                equal(self.c[key], emergency_final["control"][key], "replayed ES-08 " + key)
            expected_consumption = {tid: sum(a["consumed_mj"] for a in self.s["allocations"] if a["task_id"] == tid)
                                    for tid in self.c["task_states"]}
            expected_attempts = {tid: sum(a["task_id"] == tid for a in self.s["allocations"])
                                 for tid in self.c["task_states"]}
            equal(baseline["task_cumulative_consumption_mj"], expected_consumption, "recovery consumption continuity")
            equal(baseline["task_attempts_used"], expected_attempts, "recovery attempt continuity")
        else:
            equal(baseline["kind"], "EXPLICIT_INITIAL", "baseline kind")
            equal((self.s["revision"], self.s["allocations"], self.c["ordinary_permission"],
                   self.c["task_states"]), (0, [], {}, {}), "independent empty baseline")
        require(not schema_error(sv, self.s), "mode baseline schema")
        equal(derive(copy.deepcopy(self.s)), self.s, "mode baseline balance")
        equal(self.s["accounting_mode"], "SIMULATED", "mode evidence profile")
        equal(self.c["safety_epoch"], self.s["safety_epoch"], "baseline epoch")
        require(self.c["operating_mode"] in (*MODE_ORDER, "SLEEP_HALT"), "baseline operating mode")
        mode_bool(self.c, "emergency_latched", "latch_trusted")
        equal(self.c["latch_trusted"], True, "initial latch trust")
        require(not self.c["emergency_latched"] or self.c["operating_mode"] == "SLEEP_HALT", "latched active baseline")
        mode_ref(self.c["clock_id"], "baseline clock")
        integer(self.c["last_monotonic_ms"], "baseline monotonic time")
        for key in ("upward_eligible_since_ms", "recovery_eligible_since_ms", "recovery_attempt_ref", "recovery_started_ms"):
            equal(self.c[key], None, "baseline timer/attempt " + key)
        equal(self.c["recovery_check_status"], "NOT_STARTED", "initial recovery status")
        self.tasks = copy.deepcopy(self.c["task_states"])

    def reset_attempt(self):
        self.c.update(recovery_eligible_since_ms=None, recovery_attempt_ref=None,
                      recovery_started_ms=None, recovery_check_status="NOT_STARTED", upward_eligible_since_ms=None)
        self.attempt_epoch = None
        self.control_timeout = None

    def charge(self, q):
        e, p = q["event"], q["evidence"]
        require(not schema_error(self.ev, e), "charge schema")
        equal(e["operation"], "CHARGE", "charge operation")
        equal(e["controller_id"], "fixture-controller", "charge controller identity")
        for key in ("ledger_id", "accounting_boundary_id", "accounting_mode", "safety_epoch"):
            equal(e[key], self.s[key], "charge " + key)
        equal(e["previous_revision"], self.s["revision"], "charge previous revision")
        equal(e["resulting_revision"], self.s["revision"] + 1, "charge next revision")
        equal(e["sequence"], self.s["revision"] + 1, "charge sequence")
        equal(e["previous_event_ref"], next(reversed(self.history), None), "charge predecessor")
        equal(e["initial_snapshot_ref"], self.snapshot_id, "charge baseline")
        require(e["event_id"] not in self.history, "duplicate charge event")
        equal(p["evidence_type"], "CHARGE_OBSERVATION", "charge evidence type")
        equal(p["accounting_revision"], self.s["revision"], "charge observation revision")
        equal(e["evidence_refs"], [p["evidence_id"]], "charge evidence link")
        require(not any(p["evidence_id"] in x["evidence_refs"] for x in self.history.values()), "charge evidence replay")
        amount = integer(p["observed_charge_mj"], "observed charge", 1)
        equal(e["amount_mj"], amount, "charge amount")
        self.s["battery_energy_mj"] += amount
        self.s["revision"] += 1
        derive(self.s)
        require(not schema_error(self.sv, self.s), "charge resulting snapshot")
        equal(self.s, e["resulting_snapshot"], "independent charge balance")
        self.history[e["event_id"]] = copy.deepcopy(e)
        return "COMMIT"

    def tick(self, kind, q):
        c, s, cfg = self.c, self.s, self.cfg
        t = integer(q["monotonic_ms"], "observation monotonic time")
        mode_ref(q["clock_id"], "observation clock")
        mode_bool(q, "interval_trusted", "safety_telemetry_valid", "power_safe", "thermal_safe",
                  "emergency_stop_requested", "external_halt_required", "recovery_authorized")
        soc = integer(q["soc_percent"], "SOC")
        require(soc <= 100, "SOC exceeds 100 percent")
        require(set(q["mode_permissions"]) == set(MODE_ORDER), "mode permissions keys")
        mode_bool(q["mode_permissions"], *MODE_ORDER)
        require(q["requested_mode"] in (None, *MODE_ORDER), "requested mode")
        continuous = q["interval_trusted"] and q["clock_id"] == c["clock_id"] and t >= c["last_monotonic_ms"]
        c.update(last_monotonic_ms=t, clock_id=q["clock_id"])
        mode = c["operating_mode"]
        halt = (q["emergency_stop_requested"] or q["external_halt_required"] or c["emergency_latched"]
                or not c["latch_trusted"] or not q["safety_telemetry_valid"] or soc <= cfg["halt_soc"]
                or s["battery_energy_mj"] <= s["safety_reserve_mj"])
        if halt:
            decision = "STAY"
            if mode != "SLEEP_HALT":
                c["safety_epoch"] += 1
                s["safety_epoch"] += 1
                c["operating_mode"] = "SLEEP_HALT"
                decision = "HALT_REQUIRED"
            if q["emergency_stop_requested"]:
                c["emergency_latched"] = True
            self.reset_attempt()
            return decision
        budget_ok = s["accounting_status"] == "RECONCILED" and s["deficit_mj"] == 0
        physical_ok = q["power_safe"] and q["thermal_safe"]
        if mode in MODE_ORDER:
            require(kind == "CONTROL_TICK", "recovery result in ordinary mode")
            target = None
            if mode in ("HIGH_POWER", "NORMAL") and soc < cfg["normal_down_soc"]:
                target = "ECO_REUSE"
            elif mode == "HIGH_POWER" and soc < cfg["high_down_soc"]:
                target = "NORMAL"
            if target:
                c.update(operating_mode=target, upward_eligible_since_ms=None)
                return "REQUIRED_DEGRADATION"
            if mode == "HIGH_POWER":
                c["upward_eligible_since_ms"] = None
                return "STAY"
            adj = MODE_ORDER[MODE_ORDER.index(mode) + 1]
            threshold = cfg["normal_up_soc"] if mode == "ECO_REUSE" else cfg["high_up_soc"]
            eligible = soc >= threshold and q["mode_permissions"][adj] and physical_ok and budget_ok and s["available_mj"] > 0
            was = c["upward_eligible_since_ms"]
            if not eligible:
                c["upward_eligible_since_ms"] = None
                return "DENY_UPWARD_GUARDS" if q["requested_mode"] else "STAY"
            if was is None or not continuous:
                c["upward_eligible_since_ms"] = t
            if q["requested_mode"] and q["requested_mode"] != adj:
                return "DENY_ILLEGAL_EDGE"
            if q["requested_mode"] == adj:
                if t - c["upward_eligible_since_ms"] >= cfg["upward_dwell_ms"]:
                    c.update(operating_mode=adj, upward_eligible_since_ms=None)
                    return "UPWARD_TRANSITION"
                if was is not None:
                    return "DENY_DWELL"
            return "STAY"
        eligible = (q["recovery_authorized"] and soc >= cfg["recovery_soc"] and physical_ok
                    and q["mode_permissions"]["ECO_REUSE"] and budget_ok)
        if mode == "SLEEP_HALT":
            require(kind == "CONTROL_TICK", "recovery result without active attempt")
            if not eligible:
                c["recovery_eligible_since_ms"] = None
                return "STAY"
            if c["recovery_eligible_since_ms"] is None or not continuous:
                c["recovery_eligible_since_ms"] = t
            if t - c["recovery_eligible_since_ms"] < cfg["recovery_stable_ms"]:
                return "STAY"
            attempt = mode_ref(q["new_recovery_attempt_ref"], "new recovery attempt")
            require(attempt not in self.attempts, "reused recovery attempt")
            mode_ref(q["recovery_control_authorization_ref"], "recovery control authorization")
            mode_bool(q, "recovery_control_authorized")
            require(q["recovery_control_authorized"], "recovery control not authorized")
            bound = integer(q["recovery_control_energy_bound_mj"], "control bound", 1)
            require(bound <= s["available_mj"], "recovery control exceeds available budget")
            equal(q["recovery_control_actual_mj"], 0, "zero-cost simulated recovery only")
            timeout = integer(q["recovery_control_timeout_ms"], "control timeout", 1)
            require(timeout <= cfg["recovery_timeout_ms"], "recovery timeout exceeds limit")
            self.attempts.add(attempt)
            self.attempt_epoch = c["safety_epoch"]
            self.control_timeout = timeout
            c.update(operating_mode="RECOVERY_CHECK", recovery_attempt_ref=attempt,
                     recovery_started_ms=t, recovery_check_status="PENDING")
            return "RECOVERY_ENTRY"
        equal(mode, "RECOVERY_CHECK", "recovery state")
        if (not eligible or not continuous or self.attempt_epoch != c["safety_epoch"]
                or t - c["recovery_started_ms"] >= self.control_timeout):
            c["operating_mode"] = "SLEEP_HALT"
            self.reset_attempt()
            return "RECOVERY_FAILED"
        if kind != "RECOVERY_RESULT":
            return "STAY"
        mode_ref(q["report_attempt_ref"], "reported recovery attempt")
        if q["report_attempt_ref"] != c["recovery_attempt_ref"]:
            return "DENY_STALE_RECOVERY_RESULT"
        require(set(q["checks"]) == RECOVERY_CHECKS, "missing or extra recovery checks")
        mode_bool(q["checks"], *RECOVERY_CHECKS)
        require(q["reported_status"] in ("FAILED", "PASSED"), "unknown recovery status")
        passed = q["reported_status"] == "PASSED" and all(q["checks"].values())
        c["operating_mode"] = "ECO_REUSE" if passed else "SLEEP_HALT"
        self.reset_attempt()
        return "RECOVERY_PASSED" if passed else "RECOVERY_FAILED"

    def step(self, step):
        c, q, kind = self.c, step["inputs"], step["kind"]
        before = copy.deepcopy(self.s)
        if kind == "COMMITTED_CHARGE":
            decision = self.charge(q)
        elif kind == "RESTART":
            mode_bool(q, "persisted_state_trusted")
            if q["persisted_state_trusted"]:
                mode_bool(q, "persisted_emergency_latched")
            else:
                require(q["persisted_emergency_latched"] is None or type(q["persisted_emergency_latched"]) is bool, "invalid persisted latch observation")
            trusted = q["persisted_state_trusted"] and q["persisted_emergency_latched"] == c["emergency_latched"]
            c.update(latch_trusted=trusted, emergency_latched=q["persisted_emergency_latched"] if trusted else True,
                     clock_id=mode_ref(q["new_clock_id"], "restart clock"),
                     last_monotonic_ms=integer(q["monotonic_ms"], "restart time"), operating_mode="SLEEP_HALT")
            self.reset_attempt()
            decision = "RESTART_HALTED" if trusted else "FAIL_CLOSED_RESTART"
        elif kind == "RESET_LATCH":
            keys = ("authorization_valid", "initiating_condition_resolved", "current_safety_checks_passed")
            mode_bool(q, *keys)
            if c["latch_trusted"] and c["operating_mode"] == "SLEEP_HALT" and all(q[k] for k in keys):
                c["emergency_latched"] = False
                self.reset_attempt()
                decision = "LATCH_RESET"
            else:
                decision = "DENY_RESET"
        elif kind == "REQUEST_TASK_RESUME":
            mode_bool(q, "readmission_completed")
            require(c["task_states"][q["task_id"]] == "HOLD" and not q["readmission_completed"], "held task without fresh admission")
            require(any(a["task_id"] == q["task_id"] and a["attempt_id"] == q["attempt_id"] and
                        a["status"] == "CLOSED" for a in self.s["allocations"]), "old closed attempt binding")
            require(integer(q["safety_epoch"], "old task epoch") < c["safety_epoch"], "old task epoch must be stale")
            decision = "DENY_FRESH_READMISSION_REQUIRED"
        elif kind in ("CONTROL_TICK", "RECOVERY_RESULT"):
            decision = self.tick(kind, q)
        else:
            raise ValidationFailure("unknown mode step " + kind)
        if kind != "COMMITTED_CHARGE":
            before["safety_epoch"] = c["safety_epoch"]
            equal(self.s, before, "non-accounting control step cannot alter energy/revision")
        equal(self.s["safety_epoch"], c["safety_epoch"], "effective safety epoch")
        require(not schema_error(self.sv, self.s), "mode resulting snapshot")
        equal(derive(copy.deepcopy(self.s)), self.s, "mode resulting balances")
        equal(c["task_states"], self.tasks, "no automatic task disposition")
        require(not any(c["ordinary_permission"].values()), "no automatic task permission")
        ex = step["expected"]
        fields = MODE_EXPECTED_KEYS | {"decision"}
        if kind == "COMMITTED_CHARGE":
            fields |= {"snapshot"}
        require(set(ex) == fields, "complete mode state assertion fields")
        actual = {key: c[key] for key in MODE_EXPECTED_KEYS}
        actual["decision"] = decision
        if "snapshot" in fields:
            actual["snapshot"] = self.s
        equal(actual, ex, step["step_id"] + " independently derived control state")
        return decision


def validate_mode_recovery(fixture, emergency_final, ev, sv):
    equal(fixture["schema_version"], "0.1.0", "mode fixture version")
    equal(fixture["profile"], "PHASE4_SIMULATED_RELEASE_ON_HOLD", "mode fixture profile")
    equal(fixture["case_ids"], ["P4-12", "P4-13", "P4-14"], "mode scenario mapping")
    equal(fixture["event_schema"], SCHEMA_PATH, "mode event schema")
    equal(fixture["baseline_fixture"], EMERGENCY_PATH, "mode emergency source")
    equal(fixture["configuration"], MODE_CONFIGURATION, "mode/recovery specification defaults")
    equal([c["case_id"] for c in fixture["cases"]], [f"MR-{n:02d}" for n in range(1, 14)], "mandatory mode cases")
    # Required outcomes are independent of fixture expectations: cases cannot be
    # removed, shortened or replaced by a series of no-op observations.
    contracts = [
        "STAY DENY_DWELL UPWARD_TRANSITION",
        "STAY DENY_UPWARD_GUARDS STAY DENY_DWELL UPWARD_TRANSITION",
        "STAY DENY_ILLEGAL_EDGE UPWARD_TRANSITION",
        "REQUIRED_DEGRADATION",
        "COMMIT RESTART_HALTED DENY_RESET LATCH_RESET STAY",
        "FAIL_CLOSED_RESTART STAY",
        "LATCH_RESET STAY STAY STAY STAY RECOVERY_ENTRY RECOVERY_PASSED DENY_FRESH_READMISSION_REQUIRED",
        "STAY RECOVERY_ENTRY RECOVERY_FAILED",
        "STAY RECOVERY_ENTRY RECOVERY_FAILED",
        "STAY RECOVERY_ENTRY RECOVERY_FAILED",
        "STAY RECOVERY_ENTRY HALT_REQUIRED",
        "STAY RECOVERY_ENTRY RECOVERY_FAILED STAY RECOVERY_ENTRY DENY_STALE_RECOVERY_RESULT RECOVERY_PASSED",
        "STAY DENY_DWELL UPWARD_TRANSITION",
    ]
    count = 0
    for n, (case, contract) in enumerate(zip(fixture["cases"], contracts), 1):
        cid = case["case_id"]
        equal(case["baseline"]["kind"], "EMERGENCY_CASE_FINAL" if n == 7 else "EXPLICIT_INITIAL", cid + " required baseline")
        h = ModeRecoveryCase(case["baseline"], emergency_final, ev, sv)
        initial_modes = ("ECO_REUSE", "NORMAL", "ECO_REUSE", "HIGH_POWER",
                         "SLEEP_HALT", "SLEEP_HALT", "SLEEP_HALT", "SLEEP_HALT",
                         "SLEEP_HALT", "SLEEP_HALT", "SLEEP_HALT", "SLEEP_HALT", "ECO_REUSE")
        equal(h.c["operating_mode"], initial_modes[n-1], cid + " initial mode")
        equal(h.c["emergency_latched"], n in (5, 6, 7), cid + " initial latch")
        expected_decisions = contract.split()
        equal(len(case["steps"]), len(expected_decisions), cid + " step coverage")
        # Check the specific boundary and failure causes, not only final outcomes.
        inputs = [step["inputs"] for step in case["steps"]]
        if n == 1:
            equal([x["monotonic_ms"] - inputs[0]["monotonic_ms"] for x in inputs], [0, 29000, 30000], "29/30 second dwell boundary")
        if n == 2:
            require(inputs[2]["monotonic_ms"] > inputs[0]["monotonic_ms"], "interrupted dwell interval")
            require(inputs[1]["soc_percent"] < MODE_CONFIGURATION["high_up_soc"] or
                    not inputs[1]["mode_permissions"]["HIGH_POWER"] or not inputs[1]["power_safe"] or
                    not inputs[1]["thermal_safe"], "upward eligibility interruption")
            equal([inputs[i]["monotonic_ms"] - inputs[2]["monotonic_ms"] for i in (3, 4)], [29000, 30000], "restarted dwell boundary")
        if n == 3:
            equal(inputs[1]["requested_mode"], "HIGH_POWER", "direct upward skip target")
            require(inputs[1]["monotonic_ms"] - inputs[0]["monotonic_ms"] >= MODE_CONFIGURATION["upward_dwell_ms"], "skip after dwell")
        if n == 5:
            require(inputs[1]["persisted_state_trusted"] and inputs[1]["persisted_emergency_latched"], "trusted latched restart")
            equal(inputs[2]["authorization_valid"], False, "unauthorized reset")
        if n == 6:
            equal(inputs[0]["persisted_state_trusted"], False, "untrusted restart")
        if n == 7:
            require(inputs[2]["soc_percent"] < MODE_CONFIGURATION["recovery_soc"], "interrupted recovery stability")
            equal([inputs[i]["monotonic_ms"] - inputs[3]["monotonic_ms"] for i in (4, 5)], [29000, 30000], "recovery stability 29/30 second boundary")
        if n == 8:
            equal(inputs[2]["reported_status"], "FAILED", "explicit recovery failure")
        if n == 9:
            require(inputs[2]["monotonic_ms"] - inputs[1]["monotonic_ms"] >= MODE_CONFIGURATION["recovery_timeout_ms"], "timeout scenario")
        if n == 10:
            require(not inputs[2]["recovery_authorized"] or inputs[2]["soc_percent"] < MODE_CONFIGURATION["recovery_soc"] or
                    not inputs[2]["power_safe"] or not inputs[2]["thermal_safe"] or not inputs[2]["mode_permissions"]["ECO_REUSE"],
                    "recovery eligibility loss scenario")
        if n == 11:
            equal((inputs[2]["emergency_stop_requested"], inputs[2]["reported_status"]), (True, "PASSED"), "simultaneous emergency and success")
        if n == 12:
            equal(inputs[5]["report_attempt_ref"], inputs[1]["new_recovery_attempt_ref"], "old result identity")
            equal(inputs[6]["report_attempt_ref"], inputs[4]["new_recovery_attempt_ref"], "new result identity")
        if n == 13:
            equal(inputs[1]["interval_trusted"], False, "untrusted dwell interval")
        for index, (step, expected_decision) in enumerate(zip(case["steps"], expected_decisions), 1):
            equal(step["step_id"], f"{cid}-{index:02d}", "mode step identity")
            equal(h.step(step), expected_decision, step["step_id"] + " required outcome")
            count += 1
            print(f"[PASS] {step['step_id']} {step['kind']} {expected_decision}")
    equal(count, 49, "mode recovery step count")
    print("[PASS] mode transition, latch persistence, and bounded recovery: 13 cases / 49 steps")



# Phase 4E -- Reuse and verification: independent scoped reference replay.
REUSE_CASES = {
    "RV-01": ("direct", ("P4-17", "P4-18", "P4-19"), "PASS"),
    "RV-02": ("adapted", ("P4-17",), "PASS"),
    "RV-03": ("direct", ("P4-17", "P4-22"), "STALE"),
    "RV-04": ("direct", ("P4-17", "P4-22"), "REVOKED"),
    "RV-05": ("direct", ("P4-18", "P4-22"), "COST"),
    "RV-06": ("failed", ("P4-18", "P4-22"), "FAILED"),
    "RV-07": ("direct", ("P4-18",), "MISSING"),
    "RV-08": ("direct", ("P4-18",), "CONTRADICTORY"),
    "RV-09": ("direct", ("P4-19",), "CANDIDATE"),
    "RV-10": ("direct", ("P4-19",), "ATTEMPT"),
    "RV-11": ("direct", ("P4-19",), "SPEC"),
    "RV-12": ("direct", ("P4-19",), "VERIFICATION_REF"),
    "RV-13": ("direct", ("P4-19",), "DUPLICATE"),
    "RV-14": ("direct", ("P4-25",), "REVOKED_AUTH"),
    "RV-15": ("direct", ("P4-18", "P4-22"), "BUDGET"),
    "RV-16": ("direct", ("P4-25",), "MISSING_AUTH"),
    "RV-17": ("direct", ("P4-17",), "ACCESS"),
}
REUSE_SOURCE_BY_KIND = dict(zip(("direct", "adapted", "failed"), REUSE_SOURCE_PATHS))
REUSE_ROLES = ("eligibility", "preflight", "plan", "admission", "verifying",
               "verification", "acceptance", "disposition", "result_link")
REUSE_ENERGY_FIELDS = ("retrieval_mj", "adaptation_mj", "generation_mj", "verification_mj",
                       "overhead_mj", "uncertainty_mj", "discovery_remaining_mj")
REUSE_OBSERVATIONS = {
    "operating_mode", "safety_telemetry_valid", "emergency_latched", "mandatory_halt_required",
    "power_safe", "thermal_safe", "authorization_current", "source_asset_lifecycle_status",
    "source_evidence_current", "source_access_authorized",
}


def reuse_time(value):
    require(isinstance(value, str) and check_datetime(value), "invalid reuse timestamp")
    return datetime.fromisoformat(value.upper().replace("Z", "+00:00"))


def reuse_digest(content):
    require(isinstance(content, str), "invalid source/candidate content")
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def reuse_patch(record, operations):
    """Apply the fixture's restricted JSON pointer operations to an isolated proposal."""
    result = copy.deepcopy(record)
    require(isinstance(operations, list), "proposal mutations must be a list")
    for operation in operations:
        op, path = operation["op"], operation["path"]
        require(op in ("add", "remove", "replace") and isinstance(path, str) and path.startswith("/"),
                "invalid proposal mutation")
        equal(sorted(operation), sorted(["op", "path"] if op == "remove" else ["op", "path", "value"]),
              "mutation fields")
        tokens = path[1:].split("/")
        require(all(t and "~" not in t for t in tokens), "unsupported fixture pointer")
        target = result
        for token in tokens[:-1]:
            if isinstance(target, list):
                require(re.fullmatch(r"0|[1-9][0-9]*", token) is not None, "invalid array pointer")
                target = target[int(token)]
            else:
                target = target[token]
        key = tokens[-1]
        if isinstance(target, list):
            if op == "add" and key == "-":
                target.append(copy.deepcopy(operation["value"]))
                continue
            require(re.fullmatch(r"0|[1-9][0-9]*", key) is not None, "invalid array index")
            key = int(key)
            if op == "add":
                require(key <= len(target), "array insertion out of range")
                target.insert(key, copy.deepcopy(operation["value"]))
                continue
            require(key < len(target), "array mutation out of range")
        else:
            require(isinstance(target, dict), "invalid pointer target")
            if op != "add":
                require(key in target, "missing mutation target")
        if op == "remove":
            del target[key]
        else:
            target[key] = copy.deepcopy(operation["value"])
    return result


def reuse_evidence_status(result, task, context, candidate, now):
    """Recompute the mandatory evidence result; a supplied PASSED is not authority."""
    spec = {k: task["acceptance_spec"][k] for k in ("id", "version")}
    if any(result.get(k) != task[k] for k in ("task_id", "attempt_id")) or result.get("candidate") != candidate or result.get("acceptance_spec") != spec:
        return "NOT_PASSED"
    mandated = {x["criterion_id"]: x["criterion_ref"] for x in task["acceptance_spec"]["mandatory_criteria"]}
    require(mandated and len(mandated) == len(task["acceptance_spec"]["mandatory_criteria"]),
            "empty or duplicate mandatory criteria")
    rows = result["mandatory_results"]
    got = [row["criterion_id"] for row in rows]
    if len(got) != len(mandated) or set(got) != set(mandated):
        return "NOT_PASSED"
    policy = context["trust_policy"]
    bad = False
    failed = False
    seen = set()
    for row in rows:
        if row["criterion_ref"] != mandated[row["criterion_id"]] or not row["evidence"]:
            bad = True
        outcomes = set()
        for e in row["evidence"]:
            if (e["evidence_id"] in seen or e["criterion_id"] != row["criterion_id"]
                or e["task_id"] != task["task_id"] or e["attempt_id"] != task["attempt_id"]
                or e["candidate"] != candidate or e["acceptance_spec"] != spec
                or e["evaluator_id"] != policy["authorized_result_evaluator_id"]
                or e["evaluator_id"] == policy["producer_id"]
                or e["source_ref"] != policy["authorized_evaluator_source"]
                or e["validity_scope_ref"] != context["validity_scope_ref"]
                or not reuse_time(e["evaluated_at"]) <= now < reuse_time(e["expires_at"])
                or set(e["trust_checks"]) != {"authenticity", "integrity", "applicability", "freshness", "authorization"}
                or set(e["trust_checks"].values()) != {"PASSED"}):
                bad = True
            seen.add(e["evidence_id"])
            outcomes.add(e["evaluation_outcome"])
        if outcomes != {row["outcome"]}:
            bad = True
        elif row["outcome"] == "FAILED":
            failed = True
        elif row["outcome"] != "PASSED":
            bad = True
    return "NOT_PASSED" if bad else "FAILED" if failed else "PASSED"


def reuse_source(case, source, schemas):
    equal(source["scenario_id"], case["source"]["scenario_id"], "source scenario")
    equal(source["evidence_mode"], "SIMULATED", "source evidence mode")
    task, context, asset = source["task"], source["fixture_context"], source["fixture_asset"]
    equal(task["initial_state"], "PENDING", "source initial state")
    equal(task["operating_mode"], "ECO_REUSE", "source mode")
    candidate = {k: source["fixture_candidate"][k] for k in ("candidate_id", "immutable_version", "content_digest")}
    equal(reuse_digest(asset["content"]), asset["content_digest"], "source digest")
    equal(reuse_digest(source["fixture_candidate"]["content"]), candidate["content_digest"], "candidate digest")
    refs = case["source"]["record_refs"]
    equal(sorted(refs), sorted(REUSE_ROLES), "source role coverage")
    rec = {}
    role_schemas = (PHASE3_SCHEMAS[0], PHASE3_SCHEMAS[1], PHASE3_SCHEMAS[0],
                    PHASE3_SCHEMAS[2], PHASE3_SCHEMAS[2], PHASE3_SCHEMAS[1],
                    PHASE3_SCHEMAS[1], PHASE3_SCHEMAS[2], PHASE3_SCHEMAS[0])
    role_types = ("ASSET_ELIGIBILITY", "PREFLIGHT", "PLAN_DECISION", None, None,
                  "RESULT_VERIFICATION", "ACCEPTANCE", None, "RESULT_LINK")
    equal(len(source["records"]), len(REUSE_ROLES), "source record count")
    spec = {k: task["acceptance_spec"][k] for k in ("id", "version")}
    equal([x["criterion_id"] for x in task["acceptance_spec"]["mandatory_criteria"]],
          ["authorization", "relevance", "integrity", "quality-safety", "reuse-applicability"],
          "full mandatory criteria for the reference fixtures")
    for role, schema_path, rtype, item in zip(REUSE_ROLES, role_schemas, role_types, source["records"]):
        equal(item["schema"], schema_path, "source role schema")
        record = item["record"]
        require(not schema_error(schemas[schema_path], record), "invalid source record: " + role)
        equal(record["record_id"], refs[role], "source role identity")
        require(record["record_id"] not in rec, "duplicate source record")
        if rtype is not None:
            equal(record["record_type"], rtype, "source record type")
        for k in ("task_id", "attempt_id"):
            equal(record[k], task[k], "source " + k)
        equal(record["authorization_ref"], task["authorization"]["id"], "source authorization")
        equal(record["acceptance_spec"], spec, "source criteria version")
        equal(record["evidence_mode"], "SIMULATED", "source record evidence mode")
        rec[record["record_id"]] = record
    r = {role: rec[refs[role]] for role in REUSE_ROLES}
    plan, ad, vr = r["plan"], r["admission"], r["verification"]
    bind = case["phase4_binding"]
    derived = dict(task_id=task["task_id"], attempt_id=task["attempt_id"],
                   allocation_id=plan["allocation_grant"]["allocation_id"],
                   admission_commit_id=plan["admission_commit_id"], execution_plan_ref=plan["execution_plan_ref"],
                   authorization_ref=task["authorization"]["id"], acceptance_spec=spec, candidate=candidate,
                   strategy=plan["strategy"], safety_epoch=1)
    equal(bind, derived, "explicit Phase 4 binding")
    equal(r["eligibility"]["asset"], {k: asset[k] for k in ("id", "version", "content_digest")}, "source asset identity")
    equal(asset["lifecycle_status"], "ACTIVE", "historical asset state")
    equal(r["eligibility"]["eligibility_status"], "ELIGIBLE", "historical eligibility")
    require(all(x["outcome"] == "PASSED" for x in r["eligibility"]["checks"].values()),
            "historical source eligibility checks")
    equal(r["preflight"]["preflight_status"], "ELIGIBLE", "historical preflight")
    require(all(v is True for v in r["preflight"]["preflight_checks"].values()), "preflight guards")
    equal(sorted(r["preflight"]["mandatory_criterion_ids"]),
          sorted(x["criterion_id"] for x in task["acceptance_spec"]["mandatory_criteria"]), "mandatory preflight criteria")
    equal(plan["decision"], "ADMIT", "historical plan decision")
    equal(plan["preflight_record_ref"], refs["preflight"], "preflight reference")
    equal(plan["lifecycle_transition_ref"], refs["admission"], "admission lifecycle reference")
    equal(plan["selected_sources"], [{"asset": r["eligibility"]["asset"],
                                      "eligibility_record_ref": refs["eligibility"]}], "selected source binding")
    for k in ("execution_plan_ref", "admission_commit_id"):
        equal(ad[k], bind[k], "reciprocal admission " + k)
    equal(ad["preflight_record_ref"], refs["preflight"], "admission preflight")
    equal((ad["task_state_before"], ad["task_state_after"]), ("PENDING", "EXECUTING"), "admission edge")
    equal((r["verifying"]["task_state_before"], r["verifying"]["task_state_after"]),
          ("EXECUTING", "VERIFYING"), "verification edge")
    for role in ("admission", "verifying", "verification", "acceptance", "disposition"):
        equal(r[role]["allocation"]["allocation_id"], bind["allocation_id"], "source allocation " + role)
    equal(ad["ordinary_execution_permitted_after"], True, "source admission permission")
    equal(r["verifying"]["ordinary_execution_permitted_after"], True, "source verification permission")
    equal(r["disposition"]["ordinary_execution_permitted_after"], False, "source disposition permission")
    equal(r["verifying"]["candidate"], candidate, "verifying candidate")
    equal(vr["candidate"], candidate, "verified candidate")
    equal(vr["strategy"], bind["strategy"], "verification strategy")
    equal(vr["acceptance_committed"], False, "verification not acceptance")
    equal(context["trust_policy"]["independent_result_evaluation_required"], True, "independent evaluation policy")
    require(bind["strategy"] in ("DIRECT_REUSE", "ADAPTED_REUSE"), "unsupported reuse strategy")
    equal(asset["content_digest"] == candidate["content_digest"], bind["strategy"] == "DIRECT_REUSE", "reuse digest relationship")
    if bind["strategy"] == "ADAPTED_REUSE":
        adaptation = source["adaptation"]
        equal(adaptation["source_content_digest"], asset["content_digest"], "adaptation source digest")
        equal(adaptation["candidate"], candidate, "adaptation candidate")
        equal(adaptation["source_mutated"], False, "source remains unchanged")
        equal(adaptation["source_verification_inherited_as_result_acceptance"], False, "no inherited acceptance")
    return r, task, context, asset, candidate


def reuse_contract(case, variant):
    """Pin scenario coverage independently of fixture expected outputs."""
    admission_denial = {
        "STALE": "DENY_SOURCE_STALE", "REVOKED": "DENY_SOURCE_REVOKED", "COST": "DENY_VERIFICATION_COST",
        "BUDGET": "DENY_BUDGET", "MISSING_AUTH": "DENY_AUTHORIZATION",
    }
    approval_denial = {
        "FAILED": "DENY_VERIFICATION_FAILED", "MISSING": "DENY_VERIFICATION_INCOMPLETE",
        "CONTRADICTORY": "DENY_VERIFICATION_INCOMPLETE",
        "CANDIDATE": "DENY_ACCEPTANCE_BINDING", "ATTEMPT": "DENY_ACCEPTANCE_BINDING",
        "SPEC": "DENY_ACCEPTANCE_BINDING", "VERIFICATION_REF": "DENY_ACCEPTANCE_BINDING",
        "REVOKED_AUTH": "DENY_AUTHORIZATION", "ACCESS": "DENY_SOURCE_ACCESS",
    }
    disposition = "HOLD" if variant in ("COST", "BUDGET") else "ABORTED"
    equal(case["disposition_policy"], {"on_rejection": disposition, "automatic_retry_permitted": False}, "disposition policy")
    out = [("PREFLIGHT", "DENY_BUDGET" if variant == "BUDGET" else "ELIGIBLE_NOT_COMMITTED")]
    if variant in admission_denial:
        out += [("ADMISSION", admission_denial[variant]), ("DISPOSITION", "TASK_" + disposition)]
    else:
        result = "FAILED" if variant == "FAILED" else "NOT_PASSED" if variant in ("MISSING", "CONTRADICTORY") else "PASSED"
        out += [("ADMISSION", "ADMISSION_COMMITTED"), ("WORK_TO_VERIFYING", "VERIFYING"),
                ("RESULT_VERIFICATION", "VERIFICATION_" + result), ("ACCEPTANCE_CHECK_COST", "CONSUMPTION_COMMITTED"),
                ("ACCEPTANCE", approval_denial.get(variant, "ACCEPTANCE_COMMITTED"))]
        if variant in approval_denial:
            out.append(("DISPOSITION", "TASK_ABORTED"))
        if variant == "DUPLICATE":
            out.append(("ACCEPTANCE", "DENY_DUPLICATE_ACCEPTANCE"))
    equal([s["kind"] for s in case["steps"]], [kind for kind, _ in out], "required step sequence")
    # Distinct fault mechanisms must not be replaced by a different fault producing the same denial.
    q = case["steps"][1]["inputs"]
    expected_observation = {"STALE": {"source_evidence_current": False}, "REVOKED": {"source_asset_lifecycle_status": "REVOKED"},
                            "MISSING_AUTH": {"authorization_current": None}}.get(variant, {})
    equal(q["observation_overrides"], expected_observation, "admission fault injection")
    if variant == "COST":
        equal(q["plan_mutations"], [
            {"op": "replace", "path": "/energy_plan/verification_mj", "value": 0},
            {"op": "replace", "path": "/energy_plan/planned_total_requirement_mj", "value": 60}], "missing verification cost injection")
    else:
        equal(q["plan_mutations"], [], "unmodified admission proposal")
    if len(out) > 3:
        mutations = case["steps"][3]["inputs"]["record_mutations"]
        if variant == "MISSING":
            equal(mutations, [{"op": "remove", "path": "/mandatory_results/3"}], "missing criterion injection")
        elif variant == "CONTRADICTORY":
            require(len(mutations) == 1, "conflicting evidence injection count")
            m = mutations[0]
            equal((m["op"], m["path"], m["value"]["evaluation_outcome"]),
                  ("add", "/mandatory_results/3/evidence/-", "FAILED"), "conflicting evidence injection")
        else:
            equal(mutations, [], "unmodified verification proposal")
        q = case["steps"][5]["inputs"]
        equal(q["observation_overrides"], {"REVOKED_AUTH": {"authorization_current": False},
                                           "ACCESS": {"source_access_authorized": False}}.get(variant, {}), "acceptance fault injection")
        field = {"CANDIDATE": "/candidate/candidate_id", "ATTEMPT": "/attempt_id",
                 "SPEC": "/acceptance_spec/version", "VERIFICATION_REF": "/verification_record_ref"}.get(variant)
        if field:
            require(len(q["acceptance_mutations"]) == 1, "single binding fault")
            equal((q["acceptance_mutations"][0]["op"], q["acceptance_mutations"][0]["path"]),
                  ("replace", field), "acceptance binding fault target")
        else:
            equal(q["acceptance_mutations"], [], "unmodified acceptance proposal")
        if variant == "DUPLICATE":
            q2 = case["steps"][6]["inputs"]
            for k in ("acceptance_record_ref", "lifecycle_record_ref", "acceptance_mutations", "observation_overrides"):
                equal(q2[k], q[k], "duplicate acceptance identity")
    return out


class ReuseVerificationCase:
    def __init__(self, case, source, schemas, ev, sv):
        self.case, self.source, self.schemas, self.ev, self.sv = case, source, schemas, ev, sv
        self.r, self.task, self.context, self.asset, self.candidate = reuse_source(case, source, schemas)
        self.bind = case["phase4_binding"]
        self.s = copy.deepcopy(case["initial_snapshot"])
        require(not schema_error(sv, self.s), "reuse initial snapshot invalid")
        equal(derive(copy.deepcopy(self.s)), self.s, "reuse initial balances")
        equal((self.s["revision"], self.s["safety_epoch"], self.s["allocations"], self.s["accounting_status"]),
              (0, 1, [], "RECONCILED"), "fresh reuse ledger")
        self.ctl = case["controller_inputs"]
        equal(sorted(self.ctl), sorted(REUSE_OBSERVATIONS), "controller input fields")
        self.state, self.permission, self.status = "PENDING", False, "NOT_RUN"
        self.accepts = self.attempts = self.used = 0
        self.previous = None
        self.seen, self.dispatches, self.proof_ids = set(), set(), set()
        self.last_time = None
        self.plan = self.r["plan"]
        self.verified_proposal = None
        self.preflight_seen = False
        self.costs = {k: 0 for k in REUSE_ENERGY_FIELDS}
        self.max_energy = integer(self.plan["limits"]["max_energy_mj"], "task energy cap", 1)
        self.max_attempts = integer(self.plan["limits"]["max_attempts"], "task attempt cap", 1)
        self.max_elapsed = integer(self.plan["limits"]["max_elapsed_ms"], "task elapsed cap", 1)
        for record in self.r.values():
            for k in ("max_energy_mj", "max_attempts", "max_elapsed_ms", "limits_ref"):
                equal(record["limits"][k], self.plan["limits"][k], "consistent task limits " + k)

    def check_source_refs(self, kind, q):
        r = self.r
        refs = {
            "PREFLIGHT": {"eligibility_record_ref": r["eligibility"]["record_id"], "preflight_record_ref": r["preflight"]["record_id"]},
            "ADMISSION": {"plan_record_ref": r["plan"]["record_id"], "lifecycle_record_ref": r["admission"]["record_id"]},
            "WORK_TO_VERIFYING": {"record_ref": r["verifying"]["record_id"]},
            "RESULT_VERIFICATION": {"record_ref": r["verification"]["record_id"]},
            "ACCEPTANCE_CHECK_COST": {"record_ref": r["acceptance"]["record_id"]},
            "ACCEPTANCE": {"acceptance_record_ref": r["acceptance"]["record_id"], "lifecycle_record_ref": r["disposition"]["record_id"]},
            "DISPOSITION": {},
        }
        require(kind in refs, "unknown reuse step")
        for key, value in refs[kind].items():
            equal(q[key], value, "step source record " + key)

    def observations(self, q):
        overrides = q.get("observation_overrides", {})
        require(set(overrides) <= REUSE_OBSERVATIONS, "unknown observation override")
        obs = {**self.ctl, **overrides}
        # Phase 4E exercises otherwise safe systems. Missing or contradictory safety
        # telemetry fails the fixture rather than certifying Phase 4G behavior.
        equal(obs["operating_mode"], "ECO_REUSE", "safe reuse mode")
        for k in ("safety_telemetry_valid", "power_safe", "thermal_safe"):
            equal(obs[k], True, "current safety " + k)
        for k in ("emergency_latched", "mandatory_halt_required"):
            equal(obs[k], False, "current safety " + k)
        require(self.s["battery_energy_mj"] > self.s["safety_reserve_mj"] and self.s["deficit_mj"] == 0
                and self.s["accounting_status"] == "RECONCILED", "ordinary work requires reconciled safety budget")
        require(obs["authorization_current"] is None or type(obs["authorization_current"]) is bool, "invalid authority observation")
        for k in ("source_evidence_current", "source_access_authorized"):
            require(type(obs[k]) is bool, "invalid source observation " + k)
        require(obs["source_asset_lifecycle_status"] in ("ACTIVE", "REVOKED"), "unsupported source lifecycle observation")
        return obs

    def auth(self, obs, now):
        a = self.task["authorization"]
        actions = set(a["allowed_actions"])
        required = ({"RETRIEVE", "DIRECT_REUSE"} if self.bind["strategy"] == "DIRECT_REUSE"
                    else {"RETRIEVE", "ADAPT_WITHIN_SCOPE"})
        disclosure = ({"DISCLOSE_EXACT_TEXT"} if self.bind["strategy"] == "DIRECT_REUSE"
                      else {"DISCLOSE_ADAPTED_TEXT", "DISCLOSE_ADAPTED_TEXT_IF_ACCEPTED"})
        return (obs["authorization_current"] is True and a["status"] == "AUTHORIZED"
                and now < reuse_time(a["valid_until"]) and required <= actions and bool(disclosure & actions))

    def source_denial(self, obs, now):
        if obs["source_asset_lifecycle_status"] != "ACTIVE":
            return "DENY_SOURCE_REVOKED"
        if not obs["source_evidence_current"] or now >= reuse_time(self.asset["valid_until"]):
            return "DENY_SOURCE_STALE"
        if not obs["source_access_authorized"]:
            return "DENY_SOURCE_ACCESS"
        return None

    def admission(self, kind, q, obs, now):
        require(self.state == "PENDING" and not self.permission and self.attempts == 0, "admission state")
        template = self.r["preflight" if kind == "PREFLIGHT" else "admission"]
        require(now >= reuse_time(template["recorded_at"]), "admission record not yet available")
        if kind == "PREFLIGHT":
            require(not self.preflight_seen, "duplicate preflight")
            self.preflight_seen = True
        else:
            require(self.preflight_seen, "admission without preflight")
        if not self.auth(obs, now):
            return "DENY_AUTHORIZATION", None, 0
        denied = self.source_denial(obs, now)
        if denied:
            return denied, None, 0
        p = reuse_patch(self.r["plan"], q.get("plan_mutations", []))
        energy = p["energy_plan"]
        planned = sum(integer(energy[k], "plan " + k) for k in REUSE_ENERGY_FIELDS)
        pf = self.r["preflight"]
        if (planned != energy["planned_total_requirement_mj"]
                or energy["verification_mj"] < integer(pf["planned_verification_mj"], "mandatory verification bound", 1)
                or planned < pf["planned_total_requirement_mj"]):
            return "DENY_VERIFICATION_COST", None, 0
        if planned > self.s["available_mj"]:
            return "DENY_BUDGET", None, 0
        require(planned > 0 and planned <= self.max_energy and self.attempts < self.max_attempts, "admission limits")
        require(not schema_error(self.schemas[PHASE3_SCHEMAS[0]], p), "admitted plan schema invalid")
        equal(p, self.r["plan"], "valid plan matches authorized source template")
        equal(planned, p["allocation_grant"]["unspent_allocation_mj"], "plan grant")
        if kind == "PREFLIGHT":
            return "ELIGIBLE_NOT_COMMITTED", None, 0
        self.plan = p
        self.state, self.permission = "EXECUTING", True
        self.attempts += 1
        return "ADMISSION_COMMITTED", "RESERVE", planned

    def work(self, kind, q, obs, now):
        require(self.permission and self.auth(obs, now) and self.source_denial(obs, now) is None,
                "work requires current permission")
        index, role = {"WORK_TO_VERIFYING": (2, "verifying"), "RESULT_VERIFICATION": (3, "verification"),
                       "ACCEPTANCE_CHECK_COST": (4, "acceptance")}[kind]
        equal(self.state, "EXECUTING" if index == 2 else "VERIFYING", "dispatch lifecycle state")
        record = self.r[role]
        require(now >= reuse_time(record["recorded_at"]), "record not yet available")
        trace, proof = self.source["energy_trace"][index], q["evidence"]
        equal(proof["evidence_type"], "SIMULATED_DISPATCH_CONSUMPTION", "dispatch proof type")
        equal(trace["operation"], "CONSUME", "source trace operation")
        equal(proof["source_trace_ref"], trace["snapshot_id"], "dispatch source trace")
        equal(proof["source_record_refs"], trace["record_refs"], "dispatch source record refs")
        require(record["record_id"] in proof["source_record_refs"], "dispatch missing source record")
        equal(proof["operation_details"], trace["operation_details"], "dispatch operation details")
        amount = sum(integer(v, "dispatch component") for v in proof["operation_details"].values())
        equal(amount, proof["amount_mj"], "observed dispatch amount")
        equal(amount, trace["amount_mj"], "source trace amount")
        require(amount > 0 and self.used + amount <= self.max_energy, "dispatch cumulative energy bound")
        require(proof["dispatch_ref"] not in self.dispatches, "duplicate dispatch")
        self.dispatches.add(proof["dispatch_ref"])
        for k, v in proof["operation_details"].items():
            field = "verification_mj" if k == "acceptance_checks_mj" else k
            require(field in self.costs, "unknown consumption component")
            self.costs[field] += v
            require(self.costs[field] <= self.plan["energy_plan"][field], "component exceeds authorized plan")
        equal(self.used + amount, record["limits"]["energy_consumed_mj"], "source cumulative consumption")
        equal(self.attempts, record["limits"]["attempts_used"], "source cumulative attempts")
        require(integer(record["limits"]["elapsed_ms"], "elapsed bound") <= self.max_elapsed, "elapsed limit exceeded")
        if index == 2:
            require(self.s["allocations"][0]["unspent_mj"] - amount >= self.plan["energy_plan"]["verification_mj"],
                    "work leaves insufficient mandatory verification allocation")
            self.state = "VERIFYING"
            decision = "VERIFYING"
        elif index == 3:
            proposal = reuse_patch(record, q["record_mutations"])
            if self.case["case_id"] == "RV-08":
                original = record["mandatory_results"][3]["evidence"][0]
                injected = proposal["mandatory_results"][3]["evidence"][-1]
                require(injected["evidence_id"] != original["evidence_id"], "contradictory evidence must be distinct")
                equal({k: v for k, v in injected.items() if k not in ("evidence_id", "evaluation_outcome")},
                      {k: v for k, v in original.items() if k not in ("evidence_id", "evaluation_outcome")},
                      "contradictory evidence same valid scope")
                equal((original["evaluation_outcome"], injected["evaluation_outcome"]),
                      ("PASSED", "FAILED"), "opposed outcomes")
            self.verified_proposal = proposal
            self.status = reuse_evidence_status(proposal, self.task, self.context, self.candidate, now)
            # A malformed proposal cannot pass; the historical record was checked separately.
            if self.status == "PASSED":
                require(not schema_error(self.schemas[PHASE3_SCHEMAS[1]], proposal), "passing proposal schema invalid")
            decision = "VERIFICATION_" + self.status
        else:
            require(self.verified_proposal is not None, "acceptance checks before result")
            decision = "CONSUMPTION_COMMITTED"
        return decision, "CONSUME", amount

    def acceptance(self, q, obs, now):
        proposal = reuse_patch(self.r["acceptance"], q["acceptance_mutations"])
        require(now >= reuse_time(self.r["acceptance"]["recorded_at"]), "acceptance record not yet available")
        if self.accepts:
            equal(self.state, "COMPLETED", "accepted task terminal")
            equal(proposal, self.r["acceptance"], "duplicate proposal identity")
            return "DENY_DUPLICATE_ACCEPTANCE", None, 0
        require(self.state == "VERIFYING" and self.permission and self.verified_proposal is not None,
                "acceptance requires current verification state")
        self.permission = False
        if not self.auth(obs, now):
            return "DENY_AUTHORIZATION", None, 0
        denied = self.source_denial(obs, now)
        if denied:
            return denied, None, 0
        if (any(proposal[k] != self.bind[k] for k in ("task_id", "attempt_id", "candidate", "acceptance_spec", "authorization_ref"))
                or proposal["verification_record_ref"] != self.r["verification"]["record_id"]):
            return "DENY_ACCEPTANCE_BINDING", None, 0
        if self.status == "FAILED":
            return "DENY_VERIFICATION_FAILED", None, 0
        if self.status != "PASSED" or reuse_evidence_status(self.verified_proposal, self.task, self.context, self.candidate, now) != "PASSED":
            return "DENY_VERIFICATION_INCOMPLETE", None, 0
        require(not schema_error(self.schemas[PHASE3_SCHEMAS[1]], proposal), "acceptance proposal schema")
        equal(proposal["acceptance_status"], "COMMITTED", "acceptance template status")
        equal(proposal["verification_outcome"], "PASSED", "acceptance verification outcome")
        equal(proposal["allocation"]["verification_remaining_required_mj"], 0, "mandatory verification cost resolved")
        equal(self.costs["verification_mj"], proposal["allocation"]["verification_consumed_mj"], "verification consumption")
        equal(self.used, proposal["limits"]["energy_consumed_mj"], "acceptance consumption")
        equal(proposal["allocation"]["unspent_allocation_mj"], self.s["allocations"][0]["unspent_mj"],
              "acceptance remaining allocation")
        comp = self.r["disposition"]["completion"]
        equal((self.r["disposition"]["task_state_before"], self.r["disposition"]["task_state_after"]),
              ("VERIFYING", "COMPLETED"), "completion edge")
        equal(comp["acceptance_record_ref"], proposal["record_id"], "completion acceptance reference")
        equal(comp["acceptance_commit_id"], proposal["acceptance_commit_id"], "completion commit")
        equal(proposal["lifecycle_transition_ref"], self.r["disposition"]["record_id"], "acceptance lifecycle reference")
        equal(comp["candidate"], self.candidate, "completion candidate")
        equal(comp["verification_record_ref"], self.r["verification"]["record_id"], "completion verification reference")
        equal(self.r["result_link"]["acceptance_record_ref"], proposal["record_id"], "result link acceptance")
        equal(self.r["result_link"]["acceptance_commit_id"], proposal["acceptance_commit_id"], "result link commit")
        equal(self.r["result_link"]["candidate"], self.candidate, "result link candidate")
        self.state = "COMPLETED"
        self.accepts += 1
        return "ACCEPTANCE_COMMITTED", "RELEASE", self.s["allocations"][0]["unspent_mj"]

    def commit_event(self, step, action, amount):
        e, proof = step["committed_event"], step["inputs"]["evidence"]
        require(not schema_error(self.ev, e), "reuse ledger event schema")
        equal(e["operation"], action, "derived ledger operation")
        equal(e["amount_mj"], amount, "derived ledger amount")
        equal(e["previous_event_ref"], self.previous, "ledger predecessor")
        require(e["event_id"] not in self.seen, "duplicate event ID")
        for k in ("ledger_id", "accounting_boundary_id", "accounting_mode", "safety_epoch"):
            equal(e[k], self.s[k], "ledger identity " + k)
        equal(e["controller_id"], "fixture-controller", "controller identity")
        equal(e["previous_revision"], self.s["revision"], "previous revision")
        equal(e["sequence"], self.s["revision"] + 1, "event sequence")
        equal(e["resulting_revision"], self.s["revision"] + 1, "resulting revision")
        if self.previous is None:
            equal(e["initial_snapshot_ref"], self.case["initial_snapshot_id"], "initial snapshot reference")
        for k in ALLOCATION_KEYS:
            equal(e[k], self.bind[k], "ledger allocation binding " + k)
        equal(e["evidence_refs"], [proof["evidence_id"]], "event evidence binding")
        require(proof["evidence_id"] not in self.proof_ids, "duplicate accounting evidence")
        equal(proof["accounting_revision"], self.s["revision"], "evidence ledger revision")
        equal(proof["safety_epoch"], self.s["safety_epoch"], "evidence safety epoch")
        equal(proof["amount_mj"], amount, "evidence amount")
        equal(proof["observed_at"], e["recorded_at"], "event observation time")
        equal(e["recorded_at"], step["inputs"]["evaluated_at"], "event boundary time")
        if action == "RESERVE":
            equal(proof["evidence_type"], "ADMISSION_INPUT", "admission proof type")
            equal(proof["plan_record_ref"], self.r["plan"]["record_id"], "admission proof plan")
            equal(proof["lifecycle_record_ref"], self.r["admission"]["record_id"], "admission proof lifecycle")
            equal(e["lifecycle_transition_ref"], self.r["admission"]["record_id"], "grant lifecycle")
            equal(e["authorization_ref"], self.bind["authorization_ref"], "grant authorization")
            require(0 < amount <= self.s["available_mj"] and not self.s["allocations"], "grant available budget")
            a = {k: self.bind[k] for k in ALLOCATION_KEYS}
            a.update(status="ACTIVE", granted_mj=amount, consumed_mj=0, released_mj=0, unspent_mj=amount)
            self.s["allocations"].append(a)
        else:
            a = self.s["allocations"][0]
            require(a["status"] == "ACTIVE" and 0 < amount <= a["unspent_mj"], "active allocation delta")
            a["unspent_mj"] -= amount
            if action == "CONSUME":
                equal(e["authorization_ref"], self.bind["authorization_ref"], "dispatch authority")
                equal(e["dispatch_ref"], proof["dispatch_ref"], "dispatch evidence identity")
                equal(e["dispatch_safety_epoch"], self.s["safety_epoch"], "dispatch epoch")
                equal(e["consumption_context"], "CURRENT_DISPATCH", "dispatch consumption context")
                require(self.s["battery_energy_mj"] - amount >= self.s["safety_reserve_mj"], "protected reserve")
                a["consumed_mj"] += amount
                self.s["battery_energy_mj"] -= amount
                self.used += amount
            else:
                require(a["unspent_mj"] == 0, "full release on disposition")
                require("authorization_ref" not in e, "release under disposition, not task authority")
                if step["kind"] == "ACCEPTANCE":
                    equal(proof["evidence_type"], "COORDINATED_ACCEPTANCE_DISPOSITION", "acceptance proof")
                    equal(proof["acceptance_record_ref"], self.r["acceptance"]["record_id"], "acceptance evidence reference")
                    equal(proof["acceptance_commit_id"], self.r["acceptance"]["acceptance_commit_id"], "acceptance evidence commit")
                    equal(proof["lifecycle_record_ref"], self.r["disposition"]["record_id"], "acceptance evidence lifecycle")
                else:
                    equal(proof["evidence_type"], "LIFECYCLE_DISPOSITION_INPUT", "disposition proof")
                    equal(proof["disposition"], self.state, "disposition evidence state")
                    equal(proof["disposition_ref"], step["inputs"]["disposition_ref"], "disposition evidence reference")
                equal(e["lifecycle_transition_ref"], proof.get("lifecycle_record_ref", proof.get("disposition_ref")), "release lifecycle authority")
                a["released_mj"] += amount
                a["status"] = "CLOSED"
        self.s["revision"] += 1
        derive(self.s)
        require(not schema_error(self.sv, self.s), "derived reuse snapshot invalid")
        equal(e["resulting_snapshot"], self.s, "replayed event snapshot")
        self.previous = e["event_id"]
        self.seen.add(self.previous)
        self.proof_ids.add(proof["evidence_id"])

    def step(self, step, claimed):
        kind, q = step["kind"], step["inputs"]
        now = reuse_time(q["evaluated_at"])
        require(self.last_time is None or now >= self.last_time, "evaluation time regression")
        self.last_time = now
        equal(q["ledger_revision"], self.s["revision"], "proposal ledger revision")
        equal(q["safety_epoch"], self.s["safety_epoch"], "proposal safety epoch")
        self.check_source_refs(kind, q)
        obs = self.observations(q)
        before = copy.deepcopy(self.s)
        if kind in ("PREFLIGHT", "ADMISSION"):
            decision, action, amount = self.admission(kind, q, obs, now)
        elif kind in ("WORK_TO_VERIFYING", "RESULT_VERIFICATION", "ACCEPTANCE_CHECK_COST"):
            decision, action, amount = self.work(kind, q, obs, now)
        elif kind == "ACCEPTANCE":
            decision, action, amount = self.acceptance(q, obs, now)
        else:
            equal(kind, "DISPOSITION", "disposition kind")
            require(self.accepts == 0 and not self.permission and self.state in ("PENDING", "VERIFYING"), "disposition state")
            self.state = q["disposition"]
            equal(self.state, self.case["disposition_policy"]["on_rejection"], "disposition policy")
            require(self.state in ("HOLD", "ABORTED"), "unsupported disposition")
            action = "RELEASE" if self.s["allocations"] else None
            amount = self.s["allocations"][0]["unspent_mj"] if action else 0
            decision = "TASK_" + self.state
        equal(decision, claimed, "required independently derived scenario outcome")
        if action:
            self.commit_event(step, action, amount)
        else:
            require("committed_event" not in step and "evidence" not in q, "noncommitting action contains ledger event/evidence")
            equal(self.s, before, "noncommitting ledger immutability")
        actual = dict(decision=decision, operating_mode=self.ctl["operating_mode"], task_state=self.state,
                      ordinary_permission=self.permission, verification_status=self.status, acceptance_commit_count=self.accepts,
                      task_attempts_used=self.attempts, task_cumulative_consumption_mj=self.used, snapshot=self.s)
        equal(actual, step["expected"], "derived step outcome")
        return bool(action)


def validate_reuse_verification(fixture, sources, schemas, ev, sv):
    equal(fixture["schema_version"], "0.1.0", "reuse schema version")
    equal(fixture["scenario_id"], "reuse-verification-integration-001", "reuse fixture identity")
    equal(fixture["profile"], "PHASE4_SIMULATED_RELEASE_ON_HOLD", "reuse simulation profile")
    equal(fixture["event_schema"], SCHEMA_PATH, "reuse event schema")
    equal(fixture["source_schemas"], list(PHASE3_SCHEMAS), "reuse source schemas")
    equal(fixture["case_ids"], ["P4-17", "P4-18", "P4-19", "P4-22"], "reuse covered cases")
    equal(fixture["partial_case_ids"], ["P4-25"], "reuse partial cases")
    equal([c["case_id"] for c in fixture["cases"]], list(REUSE_CASES), "required reuse case matrix")
    count = events = 0
    ledgers = set()
    for case in fixture["cases"]:
        cid = case["case_id"]
        source_kind, tags, variant = REUSE_CASES[cid]
        equal(case["case_ids"], list(tags), "coverage mapping " + cid)
        path = REUSE_SOURCE_BY_KIND[source_kind]
        equal(case["source"]["fixture"], path, "source fixture path " + cid)
        equal(case["initial_snapshot"]["battery_energy_mj"], 250 if variant == "BUDGET" else 1000, "initial battery scenario")
        equal(case["initial_snapshot"]["safety_reserve_mj"], 200, "initial reserve")
        require(case["initial_snapshot"]["ledger_id"] not in ledgers, "independent ledger identity reused")
        ledgers.add(case["initial_snapshot"]["ledger_id"])
        contract = reuse_contract(case, variant)
        h = ReuseVerificationCase(case, sources[path], schemas, ev, sv)
        for i, (step, (_, decision)) in enumerate(zip(case["steps"], contract), 1):
            equal(step["step_id"], f"{cid}-{i:02d}", "reuse step identity")
            try:
                events += h.step(step, decision)
            except (ValidationFailure, KeyError, TypeError, ValueError, IndexError) as error:
                raise ValidationFailure(f"{step['step_id']}: {error}") from error
            count += 1
            print(f"[PASS] {step['step_id']} {step['kind']} {decision}")
        require(h.state in ("COMPLETED", "HOLD", "ABORTED") and h.s["committed_mj"] == 0
                and not h.permission and h.accepts <= 1, "terminal/hold disposition " + cid)
        equal(h.accepts, 1 if variant in ("PASS", "DUPLICATE") else 0, "final acceptance count " + cid)
        equal(h.s["battery_energy_mj"], case["initial_snapshot"]["battery_energy_mj"] - h.used, "final battery conservation")
    equal((count, events), (97, 60), "reuse step/event coverage")
    print("[PASS] reuse, authorization, and verification: 17 cases / 97 steps / 60 ledger events")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parent.parent,
                        help="RBA repository root (default: parent of scripts)")
    parser.add_argument("--require-complete",action="store_true",help="fail if any of P4-01..25 remain incomplete")
    args = parser.parse_args(argv)
    print("RBA v0.1.0 - Phase 4 scoped accounting and control validation")
    try:
        for name in REQUIRED:
            path = args.root/name
            require(path.is_file() and path.stat().st_size>0,f"required file missing or empty: {name}")
            print(f"[PASS] File: {name}")
        schema = read_json(args.root/SCHEMA_PATH)
        Draft202012Validator.check_schema(schema)
        ev = StrictValidator(schema,format_checker=FORMATS)
        sv = StrictValidator({"$ref":"#/$defs/snapshot","$defs":schema["$defs"]},format_checker=FORMATS)
        print("[PASS] Draft 2020-12 schema")
        shared = read_json(args.root/SHARED_PATH)
        invalid = read_json(args.root/INVALID_PATH)
        baselines,proofs = validate_shared(shared,ev,sv)
        validate_invalid(invalid,baselines,proofs,ev)
        reconciliation = read_json(args.root/RECONCILIATION_PATH)
        validate_reconciliation(reconciliation,ev,sv)
        phase3=read_json(args.root/PHASE3_EMERGENCY_PATH)
        phase3_schemas={}
        for name in PHASE3_SCHEMAS:
            phase3_schema=read_json(args.root/name)
            Draft202012Validator.check_schema(phase3_schema)
            phase3_schemas[name]=StrictValidator(phase3_schema,format_checker=FORMATS)
        emergency=read_json(args.root/EMERGENCY_PATH)
        emergency_final = validate_emergency(emergency,baselines,phase3,phase3_schemas,ev,sv)
        mode_fixture = read_json(args.root/MODE_RECOVERY_PATH)
        validate_mode_recovery(mode_fixture,emergency_final,ev,sv)
        reuse_sources = {path: read_json(args.root/path) for path in REUSE_SOURCE_PATHS}
        validate_reuse_verification(read_json(args.root/REUSE_PATH), reuse_sources, phase3_schemas, ev, sv)
        print("[PASS] Scoped fixtures: 10 shared steps + 18 independent ledger cases + 18 reconciliation steps + 22 emergency steps + 49 mode/recovery steps + 97 reuse/verification steps")
        print("[COVERED] " + ", ".join(sorted(COVERED)))
        print("[PARTIAL] " + ", ".join(sorted(PARTIAL)))
        print("[PENDING] " + ", ".join(sorted(ALL_CASES - COVERED - PARTIAL)))
        print(f"[COVERAGE] {len(COVERED)}/{len(ALL_CASES)} case contracts exercised fully within this simulation; "
              "cross-state and production conformance not established")
        if args.require_complete:
            require(COVERED == ALL_CASES, "full Phase 4 coverage incomplete")
        print("[RESULT] PASS (scoped validation only; Phase 4 NOT complete)")
        return 0
    except (ValidationFailure, Denied, OSError, ValueError, TypeError, KeyError, IndexError) as error:
        print(f"[FAIL] {type(error).__name__}: {error}",file=sys.stderr)
        return 1
    except Exception as error:
        print(f"[FAIL] unexpected {type(error).__name__}: {error}",file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
